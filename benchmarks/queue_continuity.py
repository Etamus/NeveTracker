"""Restart the queue in a fresh Python process with its own SQLite database."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


def child(backend, directory, interrupted):
    dbpath = directory / "continuity.db"
    os.environ["DATABASE_URL"] = "sqlite:///" + dbpath.as_posix()
    sys.path.insert(0, str(backend.resolve()))
    from database import engine, Base, SessionLocal
    from models.product import ExtractionJob, ExtractionJobItem
    from services import extraction_queue as queue

    assert Path(engine.url.database).resolve() == dbpath.resolve()
    if not interrupted:
        Base.metadata.create_all(engine)
        job = queue.enqueue_extraction_job(
            ["W11199342", "W10531315", "W11647660"], mode="precise", stores=["consul"]
        )
        with SessionLocal.begin() as db:
            db.get(ExtractionJob, job["id"]).status = "running"
            done, working, _ = (
                db.query(ExtractionJobItem).order_by(ExtractionJobItem.position).all()
            )
            done.status = "completed"
            working.status = "running"
            working.attempts = 1
        (directory / "id").write_text(str(job["id"]))
    else:
        job_id = (directory / "id").read_text()
        t = perf_counter()
        queue._recover_interrupted_jobs()
        recovered = perf_counter() - t

        def states():
            with SessionLocal() as db:
                return [
                    (row.sku, row.status, row.attempts)
                    for row in db.query(ExtractionJobItem).order_by(
                        ExtractionJobItem.position
                    )
                ]

        before = states()
        assert [v[1] for v in before] == ["completed", "queued", "queued"] and before[
            1
        ][2] == 1
        t = perf_counter()
        queue.cancel_extraction_job(job_id, can_cancel_any=True)
        cancel = perf_counter() - t
        after = states()
        assert [v[1] for v in after] == ["completed", "cancelled", "cancelled"]
        (directory / "result.json").write_text(
            json.dumps(
                dict(
                    recovery_s=recovered,
                    cancel_s=cancel,
                    states_after_restart=before,
                    states_after_cancel=after,
                )
            )
        )
    engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backend", type=Path, required=True)
    p.add_argument("--out", type=Path)
    p.add_argument("--directory", type=Path)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    if args.directory:
        child(args.backend, args.directory, args.resume)
    else:
        if not args.out or args.out.exists():
            p.error("Informe um novo arquivo de saída.")
        records = []
        for _ in range(3):
            with TemporaryDirectory(prefix="neve-recovery-") as tmp:
                command = [
                    sys.executable,
                    __file__,
                    "--backend",
                    str(args.backend),
                    "--directory",
                    tmp,
                ]
                subprocess.run(command, check=True)
                t = perf_counter()
                subprocess.run(command + ["--resume"], check=True)
                records.append(
                    dict(
                        json.loads((Path(tmp) / "result.json").read_text()),
                        process_restart_s=perf_counter() - t,
                    )
                )
        args.out.write_text(json.dumps(records), encoding="utf8")
