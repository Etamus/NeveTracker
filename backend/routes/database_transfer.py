from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
import tempfile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from cachetools import TTLCache
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from database import engine, BACKEND_DIR
from services.auth_service import require_developer
from services.database_transfer import restore, temporary_snapshot

database_transfer_router = APIRouter()
_tickets = TTLCache(maxsize=64, ttl=60)
_ticket_lock = Lock()


@database_transfer_router.get('/backup')
def download_database(_admin=Depends(require_developer)):
    return _backup_response()


@database_transfer_router.post('/backup/ticket')
def create_backup_ticket(_admin=Depends(require_developer)):
    token = token_urlsafe(32)
    with _ticket_lock:
        _tickets[token] = True
    return {'ticket': token}


@database_transfer_router.get('/backup/download/{ticket}')
def download_with_ticket(ticket: str):
    with _ticket_lock:
        if not _tickets.pop(ticket, False):
            raise HTTPException(404, 'Link de download inválido ou expirado.')
    return _backup_response()


def _backup_response():
    filename = temporary_snapshot(engine)
    return FileResponse(filename, media_type='application/vnd.sqlite3',
                        filename='nevetracker-banco-completo.db',
                        headers={'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer'},
                        background=BackgroundTask(Path(filename).unlink, missing_ok=True))


@database_transfer_router.post('/restore')
def import_database(file: UploadFile = File(...), _admin=Depends(require_developer)):
    with tempfile.TemporaryDirectory(prefix='nevetracker-import-') as folder:
        filename = Path(folder) / 'import.db'
        size = 0
        with filename.open('wb') as output:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > 2 * 1024**3:
                    raise HTTPException(413, 'O banco excede 2 GB.')
                output.write(chunk)
        return restore(engine, filename, BACKEND_DIR.parent / '.logs' / 'database-backups')
