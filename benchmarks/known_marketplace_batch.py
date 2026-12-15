"""Measure collection and persistence of a fixed sample using the project's authorized sessions."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep


def run(args, folder):
    root = Path(__file__).resolve().parents[1] / 'backend'
    path = Path(folder) / 'trial.db'
    os.environ['DATABASE_URL'] = 'sqlite:///' + path.as_posix()
    sys.path.insert(0, str(root))
    from database import Base, SessionLocal, engine
    from models.product import CrawlerControl, KnownSku, OfferObservation, ProductSource, ScrapeCursor
    from services.crawler_control import get_control
    from services.marketplace_intervention import enabled, suspension
    from services.precise_extraction import _collect_sources, _identity
    from services.observation_writer import persist_observations
    from services.scraper_service import _save_result
    if Path(engine.url.database).resolve() != path.resolve():
        raise RuntimeError('Banco de teste não isolado')
    stores = tuple(args.stores)
    if not all(enabled(store) for store in stores):
        raise RuntimeError('Ative as integrações selecionadas para este teste')
    initial_wait = {store: bool(suspension(store)) for store in stores}
    if any(initial_wait.values()) and not args.resume:
        return dict(seconds=None, queue_state='blocked_at_start', waiting=initial_wait, observations=[], status={})
    Base.metadata.create_all(engine)
    def fields(model, row):
        return {k: datetime.fromisoformat(v) if v and model.__table__.c[k].type.python_type is datetime else v
                for k,v in dict(row).items()}
    if not args.resume:
        with closing(sqlite3.connect((root / 'precos.db').as_uri() + '?mode=ro', uri=True)) as src:
            src.row_factory = sqlite3.Row
            with SessionLocal.begin() as db:
                material = src.execute('select * from known_skus where sku=?', (args.sku,)).fetchone()
                db.add(KnownSku(**fields(KnownSku,material)))
                db.add(CrawlerControl(id=1, precise_parallel_pages=args.parallel, hardware_acceleration=args.accelerate))
                for store in stores:
                    # Stable sample across A/B trials, including same-URL seller aliases.
                    rows = src.execute('select * from product_sources where sku=? and store=? and active=1 '
                                       'order by url,id limit ?', (args.sku, store, -1 if args.queue else args.sources))
                    for row in rows:
                        db.add(ProductSource(**{**fields(ProductSource,row), 'product_id': None}))
                    if args.queue:
                        for row in src.execute('select * from scrape_cursors where sku=? and store=?', (args.sku, store)):
                            db.add(ScrapeCursor(**fields(ScrapeCursor, row)))
    started = perf_counter()
    try:
        state = None
        access_wait = 0
        if args.queue:
            from routes.products import process_extraction_queue_item
            from services import extraction_queue as queue
            queue.configure_extraction_processor(process_extraction_queue_item)
            if args.resume:
                from models.product import ExtractionJob
                queue._recover_interrupted_jobs()
                with SessionLocal() as db:
                    saved = db.query(ExtractionJob).one()
                    state = saved.status
                    job = {'id': saved.id}
            else:
                job = queue.enqueue_extraction_job([args.sku], mode='precise', stores=list(stores), postal_code=args.cep)
            while state not in queue.TERMINAL_STATUSES:
                if state == 'waiting_access':
                    waiting_since = perf_counter()
                    print('Fila isolada aguardando acesso.', flush=True)
                    while perf_counter()-waiting_since + access_wait < args.wait_access and queue._next_job_id() != job['id']:
                        state = queue.get_extraction_job(job['id'], include_metrics=False)['status']
                        if state in queue.TERMINAL_STATUSES:
                            break
                        sleep(2)
                    access_wait += perf_counter()-waiting_since
                    if state in queue.TERMINAL_STATUSES or access_wait >= args.wait_access:
                        break
                elif queue._next_job_id() != job['id']:
                    raise RuntimeError('Fila isolada sem trabalho elegível.')
                state = queue._process_job_batch(job['id'])
        with SessionLocal() as db:
            sources = db.query(ProductSource).order_by(ProductSource.url, ProductSource.id).all()
            if not args.queue:
                control = get_control(db)
                identity, _ = _identity(db, args.sku)
                items, _ = _collect_sources(db, identity, sources, args.cep, control)
                db.commit()
                persist_observations(db, items, _save_result)
            observations = db.query(OfferObservation).all()
            cursors = (db.query(ScrapeCursor).order_by(ScrapeCursor.store, ScrapeCursor.kind, ScrapeCursor.key).all()
                       if args.queue else [])
            return dict(seconds=perf_counter()-started, source_count=len(sources), queue_state=state,
                        waiting_seconds=access_wait,
                        sku=args.sku, postal_code=args.cep, parallel=args.parallel, hardware_policy=args.accelerate,
                        integration_enabled=dict.fromkeys(stores, True),
                        search_cursors=[dict(store=r.store, kind=r.kind, term=r.key, completed=r.completed,
                                             status=r.last_status, next=r.next_url, reason=r.failure_reason)
                                        for r in cursors if r.kind in ('search','indexed_search')],
                        seller_cursors=dict(Counter(str(r.last_status) for r in cursors if r.kind=='seller_offers')),
                        status=dict(Counter((s.store+':'+str(s.validation_status)) for s in sources)),
                        waiting={s: bool(suspension(s)) for s in stores},
                        observations=[(r.source,r.seller,r.url,r.price,r.postal_code,json.loads(r.snapshot_json)) for r in observations])
    finally:
        engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sku', default='W10531315')
    parser.add_argument('--stores', nargs='+', choices=('mercado_livre', 'shopee'),
                        default=['mercado_livre', 'shopee'])
    parser.add_argument('--cep', default='01001000')
    parser.add_argument('--sources', type=int, default=12)
    parser.add_argument('--parallel', action='store_true')
    parser.add_argument('--accelerate', action='store_true', help='Use the hardware-aware worker policy')
    parser.add_argument('--queue', action='store_true', help='Full marketplace queue with discovery and resumption')
    parser.add_argument('--wait-access', type=int, default=0, help='Seconds to keep the isolated queue for human verification')
    parser.add_argument('--checkpoint-dir', type=Path, help='New directory to preserve this isolated queue between invocations')
    parser.add_argument('--resume', action='store_true', help='Continue the isolated queue in --checkpoint-dir; timing covers this invocation')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.resume and not args.checkpoint_dir:
        parser.error('--resume requires --checkpoint-dir')
    if args.checkpoint_dir:
        if not args.queue:
            parser.error('--checkpoint-dir requires --queue')
        folder = args.checkpoint_dir.resolve()
        manifest = folder / 'marketplace-benchmark.json'
        config = dict(sku=args.sku, stores=sorted(args.stores), cep=args.cep, parallel=args.parallel, accelerate=args.accelerate)
        if args.resume:
            if not manifest.is_file() or json.loads(manifest.read_text(encoding='utf-8')) != config:
                parser.error('Checkpoint belongs to a different benchmark configuration')
            if not (folder / 'trial.db').is_file():
                parser.error('Missing benchmark database')
        else:
            folder.mkdir(parents=True, exist_ok=False)
            manifest.write_text(json.dumps(config), encoding='utf-8')
        result = run(args, folder)
    else:
        with TemporaryDirectory() as folder:
            result = run(args, folder)
    args.out.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
