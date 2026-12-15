"""Short, retryable writer transactions shared by both extraction modes."""

from contextlib import nullcontext
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from services.extraction_resources import check_cancelled


def persist_observations(db, items, save, on_error=None):
    from services.extraction_resources import ExtractionCancelled, interruptible_sleep

    sqlite = db.get_bind().dialect.name == "sqlite"
    for attempt in range(3):
        changed = fresh = reused = 0
        try:
            check_cancelled()
            if sqlite:
                # A WAL snapshot inside a SAVEPOINT cannot always upgrade to a writer.
                # Reserve the writer before reading prices, once all network I/O is done.
                db.execute(text("BEGIN IMMEDIATE"))
            for item in items:
                check_cancelled()
                try:
                    # A singleton already has its own transaction. SAVEPOINT and
                    # RELEASE add two SQL statements for every single-seller page.
                    with db.begin_nested() if len(items) > 1 else nullcontext():
                        count = save(item, db)
                except OperationalError:
                    raise
                except Exception as exc:
                    if len(items) == 1:
                        db.rollback()
                    if on_error:
                        on_error(item, exc)
                    else:
                        print(f"[COLLECTION][PERSISTENCE] PARSER_ERROR: {exc}")
                    continue
                if count is None:
                    continue
                changed += count
                if item.get("is_cached"):
                    reused += 1
                else:
                    fresh += 1
            db.commit()
            return changed, fresh, reused
        except ExtractionCancelled:
            db.commit()  # Preserve observations already written before cancellation.
            raise
        except OperationalError as exc:
            db.rollback()
            code = getattr(exc.orig, "sqlite_errorcode", 0) or 0
            if not sqlite or code & 255 not in (5, 6) or attempt == 2:
                raise
            interruptible_sleep(0.1 * (attempt + 1))
