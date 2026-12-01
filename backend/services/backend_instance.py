"""One API owns migrations and background workers for each on-disk SQLite database."""
import errno
import hashlib
import os
from pathlib import Path

PROJECT_ID = hashlib.sha256(Path(__file__).resolve().parents[2].as_posix().lower().encode()).hexdigest()


def claim_database(engine):
    if engine.dialect.name != "sqlite" or engine.url.database in (None, "", ":memory:"):
        return None
    handle = Path(str(Path(engine.url.database).resolve()) + ".api.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        raise BlockingIOError("Outra API do NeveTracker já atende este banco. Abra a interface pelo iniciar.bat ou servidor.bat.") from exc
    return handle
