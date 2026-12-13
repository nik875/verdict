"""Hand every stored token back before an install is deleted: `python -m app.live.forget` (verdict uninstall --data runs
it). For each account under VERDICT_DATA/users/, each connected Slack workspace or Google account is disconnected
exactly as the account panel's Disconnect does it: the user token and the bot token are revoked with Slack (Google's
with Google), and the stored copy is deleted. Best effort: a token that is already dead is just forgotten."""
from __future__ import annotations

import os
import sys

from pathlib import Path

from .app import Config, LiveApp


def forget_all(data_dir: str, make=LiveApp, out=print) -> int:
    root, n = os.path.join(data_dir, 'users'), 0
    for user in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        db = os.path.join(root, user, 'verdict.db')
        if not os.path.exists(db):
            continue
        try:
            a = make(db, os.path.join(root, user), None, config=Config(), background=False, jit=None, user=user)
            for acct in a.vault.list():
                if a.disconnect(acct['key']):
                    n += 1
                    out(f'{user}: disconnected {acct["label"] or acct["key"]}')
        except Exception as e:  # noqa: BLE001 - one broken account mustn't keep the others' tokens alive
            out(f'{user}: could not disconnect ({e!r})')
    return n


if __name__ == '__main__':
    n = forget_all(os.environ.get('VERDICT_DATA') or str(Path(__file__).resolve().parents[2] / 'data'))
    print(f'{n} connected account(s) handed back' if n else 'no connected accounts')
    sys.exit(0)
