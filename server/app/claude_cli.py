"""The production model client: the same `claude -p` call the eval makes, run on the server's signed-in Claude Code.

The invocation itself (flags, lockdown, structured output) is `run_claude` in `eval/llm.py`, loaded from that file
here so the app can't drift from what the eval measures. Unlike the eval there is no on-disk cache and no call budget.

Setup on the server: install Claude Code, then sign in once as the user the service runs as (`claude`, then /login;
or `claude setup-token` and set CLAUDE_CODE_OAUTH_TOKEN for the service). Then run with LLM=claude.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import threading
import time

EVAL_LLM = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'eval', 'llm.py')


def _load_run_claude():
    spec = importlib.util.spec_from_file_location('_eval_llm', EVAL_LLM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.run_claude


class ClaudeCLI:
    def __init__(self, binary: str | None = None, timeout: int = 300, retries: int = 3):
        self.binary = binary or os.environ.get('CLAUDE_BIN') or shutil.which('claude')
        if not self.binary:
            raise RuntimeError('LLM=claude but the `claude` CLI is not on PATH (set CLAUDE_BIN)')
        self.timeout, self.retries = timeout, retries
        self.run_claude = _load_run_claude()
        # an empty working dir, so no CLAUDE.md or project settings reach the prompt
        self.scratch = tempfile.mkdtemp(prefix='decide-claude-')
        self.lock = threading.Lock()
        self.stats = {'calls': 0, 'errors': 0, 'cost_usd': 0.0}

    def call(self, system: str, user: str, schema: dict, model: str = 'sonnet') -> dict:
        err = None
        for attempt in range(self.retries):
            try:
                out, cost = self.run_claude(system, user, schema, model, self.timeout, self.scratch, self.binary)
                with self.lock:
                    self.stats['calls'] += 1
                    self.stats['cost_usd'] += cost or 0
                return out
            except Exception as e:  # noqa: BLE001 - retry on anything, report the last error
                err = e
                if attempt + 1 < self.retries:
                    time.sleep(2 * (attempt + 1))
        with self.lock:
            self.stats['errors'] += 1
        raise RuntimeError(f'claude call failed after {self.retries} tries: {err}')


def from_env():
    """LLM=claude for the real model through `claude -p`; anything else (default) is the deterministic stub."""
    if os.environ.get('LLM', 'stub') == 'claude':
        return ClaudeCLI()
    return None
