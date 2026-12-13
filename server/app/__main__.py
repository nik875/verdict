"""Start the server:  python -m app [--dev] [--host H] [--port P]

--dev   the simulation: historical data, simulation controls, the phone frame on desktop; no sign-in, no setup
        screens. Same as DEV=1.
(none)  production: real Slack and Google, sign-in, and the setup sequence on first sign-in.
"""
from __future__ import annotations

import argparse
import os


def main() -> None:
    p = argparse.ArgumentParser(prog='python -m app', description=__doc__.split('\n')[0])
    p.add_argument('--dev', action='store_true', help='run the simulation (no sign-in, no setup)')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8787)
    p.add_argument('--reload', action='store_true')
    a = p.parse_args()
    if a.dev:
        os.environ['DEV'] = '1'
    import uvicorn
    uvicorn.run('app.api:app', host=a.host, port=a.port, reload=a.reload, proxy_headers=True)


if __name__ == '__main__':
    main()
