"""Ask the Windows launcher to recover its fixed API port."""
from pathlib import Path
from time import time


def signal_recovery(port):
    directory = Path(__file__).resolve().parents[1] / '.logs'
    heartbeat = directory / f'backend-supervisor-{int(port)}.alive'
    if not heartbeat.exists() or time() - heartbeat.stat().st_mtime > 60:
        raise OSError('Inicializador indisponível.')
    (directory / f'backend-reconnect-{int(port)}.request').touch()


if __name__ == '__main__':
    import sys
    from fastapi import HTTPException
    from database import SessionLocal
    from services.auth_service import get_auth_session, get_bearer_token, get_current_user, require_developer

    try:
        with SessionLocal() as db:
            token = get_bearer_token(sys.stdin.readline(2048).strip())
            require_developer(get_current_user(get_auth_session(token, db)))
        if sys.argv[2] == 'request':
            signal_recovery(int(sys.argv[1]))
    except HTTPException as exc:
        sys.exit(3 if exc.status_code == 403 else 2)
    except OSError:
        sys.exit(1)
