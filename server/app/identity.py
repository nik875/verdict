"""Who the app works for. The real values come from the dataset, so none are committed: they come from the
environment and from the gitignored private/ folder (the same private/roster.md the eval prompts load). Without them
the app runs on generic placeholders.
"""
from __future__ import annotations

import functools
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PRIVATE = os.environ.get('HACKATHON_PRIVATE') or os.path.join(ROOT, 'private')

CHRIS_NAME = os.environ.get('CHRIS_NAME', 'Chris')
CHRIS_EMAIL = os.environ.get('CHRIS_EMAIL', 'chris@example.com')


@functools.cache
def roster() -> dict[str, str]:
    """First name -> role, from the '- Name: role' lines of private/roster.md. Empty when the file is absent."""
    path = os.path.join(PRIVATE, 'roster.md')
    if not os.path.exists(path):
        return {}
    return {m[1]: m[2].strip() for m in re.finditer(r'^- ([A-Za-z][\w\'-]*)[^:\n]*: (.*)$', open(path).read(), re.M)}


def assistant() -> str | None:
    """Chris's executive assistant (the first roster entry whose role says so), or None without a roster."""
    return next((n for n, role in roster().items() if 'assistant' in role.lower()), None)
