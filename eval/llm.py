"""Call Claude through the `claude` CLI, so calls use the Claude plan's credits rather than an API key.

Every call is cached on disk, keyed by model, system prompt, user prompt and schema, so re-running an eval is free and
deterministic. Change the prompt and the key changes.

`run_claude` is the one place the CLI is invoked. The server (`server/app/claude_cli.py`) loads it from this file, so
production makes exactly the call the eval measures. Keep this module stdlib-only and free of import-time side effects.
"""
import hashlib, json, os, subprocess, threading, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
_lock = threading.Lock()
STATS = {'calls': 0, 'cached': 0, 'cost_usd': 0.0, 'errors': 0}
MAX_CALLS = 80  # hard cap on new model calls per process; raise deliberately with --max-calls
ALLOWED_MODELS = {'sonnet', 'haiku'}  # claude -p only; no Opus


def call(system: str, user: str, schema: dict, model: str = 'sonnet', retries: int = 3, timeout: int = 300) -> dict:
    key = hashlib.sha256(json.dumps([model, system, user, schema], sort_keys=True).encode()).hexdigest()[:32]
    path = os.path.join(CACHE, key + '.json')
    if os.path.exists(path):
        with _lock: STATS['cached'] += 1
        return json.load(open(path))['out']
    if model not in ALLOWED_MODELS:
        raise RuntimeError(f'model {model!r} not allowed (Sonnet or Haiku only)')
    with _lock:
        if STATS['calls'] + STATS['errors'] >= MAX_CALLS:
            raise RuntimeError(f'call budget of {MAX_CALLS} reached; stopping (raise --max-calls deliberately)')
        STATS['calls'] += 1  # reserve the slot before the call, so parallel workers can't overshoot
    err = None
    for attempt in range(retries):
        try:
            out, cost = run_claude(system, user, schema, model, timeout, _scratch())
            with _lock:
                STATS['cost_usd'] += cost or 0
            os.makedirs(CACHE, exist_ok=True)
            json.dump({'model': model, 'out': out, 'cost': cost}, open(path, 'w'))
            return out
        except Exception as e:  # noqa: BLE001 - retry on anything, report the last error
            err = e; time.sleep(2 * (attempt + 1))
    with _lock: STATS['errors'] += 1
    raise RuntimeError(f'claude call failed after {retries} tries: {err}')


def run_claude(system: str, user: str, schema: dict, model: str, timeout: int, cwd: str,
               binary: str = 'claude') -> tuple[dict, float | None]:
    """One `claude -p` call. Returns (structured output, reported cost in USD). Raises on any failure; no retries.

    Locked down: no built-in tools (shell, files, web), no MCP servers or connectors, no user/project settings
    (hooks, plugins), no skills. The only callable function is StructuredOutput, which returns the JSON, so each
    call is a single response. (--bare would be stricter but requires an API key; we use plan sign-in.)
    cwd should be an empty scratch dir so no project CLAUDE.md or settings leak into the prompt.
    """
    cmd = [binary, '-p', '--model', model, '--output-format', 'json', '--tools', '', '--strict-mcp-config',
           '--setting-sources', '', '--disable-slash-commands', '--no-session-persistence',
           '--system-prompt', system, '--json-schema', json.dumps(schema)]
    p = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f'claude exited {p.returncode}: {(p.stderr or p.stdout).strip()[:300]}') from None
    if d.get('is_error') or d.get('structured_output') is None:
        raise RuntimeError(str(d.get('result'))[:300])
    return d['structured_output'], d.get('total_cost_usd')


def pmap(fn, items, workers: int = 6):
    """Run fn over items in parallel. Exceptions are returned in place of results, not raised."""
    def safe(x):
        try: return fn(x)
        except Exception as e: return e  # noqa: BLE001
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(safe, items))


def _scratch():
    d = os.path.join(HERE, '.scratch'); os.makedirs(d, exist_ok=True); return d
