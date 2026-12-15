"""Measure real SQLite queue planning at scale without generating storefront traffic."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backend", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    with TemporaryDirectory(prefix="neve-dispatch-") as tmp:
        os.environ["DATABASE_URL"] = "sqlite:///" + (Path(tmp) / "queue.db").as_posix()
        sys.path.insert(0, str(args.backend.resolve()))
        from database import Base, engine, SessionLocal
        from services import extraction_queue as queue
        from models.product import ExtractionJobItem

        Base.metadata.create_all(engine)
        results = []
        for n in (16, 50, 100, 275, 2000):
            t = perf_counter()
            job = queue.enqueue_extraction_job(
                [f"LOAD-{i:05}" for i in range(n)], mode="quick", stores=["consul"]
            )
            enqueue = perf_counter() - t
            timings = []
            for _ in range(21):
                t = perf_counter()
                ids, _ = queue._job_item_ids(job["id"])
                timings.append(perf_counter() - t)
                assert ids
            q = perf_counter()
            assert queue._finish_or_requeue_job(job["id"]) == "queued"
            finish = perf_counter() - q
            results.append(dict(size=n, enqueue=enqueue, plan=timings, check=finish))
            with SessionLocal.begin() as db:
                db.query(ExtractionJobItem).filter_by(job_id=job["id"]).update(
                    {"status": "completed"}
                )
            assert queue._finish_or_requeue_job(job["id"]) == "completed"
        engine.dispose()
    args.out.write_text(json.dumps(results), encoding="utf8")
