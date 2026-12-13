"""A cache in front of the model, keyed by the exact call (system prompt, input, schema, model).

The simulation looks ahead (`simctl.SimControls.lookahead`): it runs the next step on a copy of the state so the step's
model calls are already answered when Chris clicks it. A call that is already running is shared, not made twice, so a
step that catches up with the look-ahead waits for the answer it is about to get. With `path`, answers are appended to
a JSONL file and loaded on start, so restarting the server doesn't pay for the same calls again.

Everything else (`stats`, ...) is the wrapped model's.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
from concurrent.futures import Future
from pathlib import Path


def key(system: str, user: str, schema: dict, model: str) -> str:
    return hashlib.sha256(json.dumps([system, user, schema, model], sort_keys=True).encode()).hexdigest()


class CachedLLM:
    def __init__(self, inner, path: str | Path | None = None):
        self.inner = inner
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self.done: dict[str, dict] = {}
        self.running: dict[str, Future] = {}
        self.hits = 0
        if self.path and self.path.exists():
            for line in self.path.read_text().splitlines():
                try:
                    r = json.loads(line)
                    self.done[r['k']] = r['out']
                except (ValueError, KeyError):
                    continue   # a torn last line from a crash

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def call(self, system: str, user: str, schema: dict, model: str = 'sonnet') -> dict:
        k = key(system, user, schema, model)
        with self.lock:
            if k in self.done:
                self.hits += 1
                return copy.deepcopy(self.done[k])
            f = self.running.get(k)
            mine = f is None
            if mine:
                f = self.running[k] = Future()
        if not mine:
            out = f.result()        # raises what the running call raised
            with self.lock:
                self.hits += 1
            return copy.deepcopy(out)
        try:
            out = self.inner.call(system, user, schema, model=model)
        except BaseException as e:
            with self.lock:
                del self.running[k]
            f.set_exception(e)
            raise
        with self.lock:
            self.done[k] = out
            del self.running[k]
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open('a') as fh:
                    fh.write(json.dumps({'k': k, 'out': out}) + '\n')
        f.set_result(out)
        return copy.deepcopy(out)
