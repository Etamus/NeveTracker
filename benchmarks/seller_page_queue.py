"""Paired end-to-end SQLite trials with controlled storefront I/O (no live traffic)."""
import argparse
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch


def run(args, folder):
    os.environ['DATABASE_URL'] = 'sqlite:///' + (Path(folder) / 'trial.db').as_posix()
    sys.path.insert(0, str(args.backend.resolve()))
    from database import Base, SessionLocal, engine
    from models.product import CrawlerControl, KnownSku, OfferObservation, ScrapeCursor
    from routes.products import process_extraction_queue_item
    from services import scrape_pagination as pages, precise_extraction as precise, extraction_queue as queue
    from services import crawler_control
    from services.product_resolver import resolve_candidate
    Base.metadata.create_all(engine)
    sku = args.sku
    def offer(asin):
        return dict(name='Sensor '+sku, sku=sku, model=sku, brand='Brastemp', seller='Vendedor '+asin,
                    store='Vendedor '+asin, source='Amazon Brasil', price=25+int(asin[1:]),
                    image_url=None, category='Sensor',
                    url='https://www.amazon.com.br/dp/'+asin)
    with SessionLocal.begin() as db:
        settings = CrawlerControl(id=1)
        if args.parallel:
            settings.precise_parallel_pages = True
        db.add_all([settings, KnownSku(sku=sku, description='Sensor '+sku, brand='Brastemp')])
        for i in range(args.pages):
            asin = f'B{i:09}'
            url = f'https://www.amazon.com.br/gp/offer-listing/{asin}'
            db.add(ScrapeCursor(sku=sku, store='amazon', kind='seller_offers', key=asin,
                                initial_url=url, next_url=url, completed=False, updated_at=datetime.min))
    calls = []
    def sellers(asin, url, identity, timeout, **kwargs):
        delay = args.latency
        if args.mixed_latency:
            delay *= 4 if int(asin[1:]) % 4 == 0 else .25
        sleep(delay)
        calls.append(url)
        return [offer(asin)], None, True
    def products(sources, identity, *args):
        result = {}
        for source in sources:
            item = offer(source.url.rsplit('/', 1)[-1])
            result[source.id] = dict(status='OK', items=[item], match=resolve_candidate(identity, item))
        return result
    with ExitStack() as stack:
        target = stack.enter_context
        target(patch.dict(crawler_control.FIXED_SETTINGS, external_discovery_fallback=False,
                          playwright_product_fallback=False, playwright_shipping_fallback=False))
        target(patch.object(pages, 'fetch_search_page', return_value=([], None, True)))
        target(patch.object(pages, 'fetch_amazon_offer_page', side_effect=sellers))
        target(patch.object(precise, 'collect_sources_with_scrapy', side_effect=products))
        target(patch.object(precise, '_direct_candidates', return_value=[]))
        target(patch('services.scraper_service._run_store_scrapers', return_value=[]))
        target(patch('services.same_day_refresh.unchanged_catalog_stores', return_value=({}, {})))
        target(patch('services.offer_enrichment.enrich_offers', side_effect=lambda items, *a, **kw: items))
        target(patch.object(precise, 'enrich_offers', side_effect=lambda items, *a, **kw: items))
        target(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network call')))
        queue.configure_extraction_processor(process_extraction_queue_item)
        started = perf_counter()
        job = queue.enqueue_extraction_job([sku], mode='precise', stores=['amazon'], force_refresh=True)
        for _ in range(args.pages * 2 + 10):
            assert queue._next_job_id() == job['id']
            status = queue._process_job_batch(job['id'])
            if status != 'queued':
                break
        seconds = perf_counter() - started
        if status != 'completed':
            details = queue.get_extraction_job(job['id'], include_items=True)['items'][0]['message']
            engine.dispose()
            raise AssertionError((status, details))
    with SessionLocal() as db:
        data = sorted((r.sku, r.url, r.seller, r.price, r.postal_code) for r in db.query(OfferObservation))
    count = len(data)
    engine.dispose()
    assert len(calls) == len(set(calls)) == count == args.pages, (len(calls), count)
    report = dict(seconds=seconds, requests=len(calls), observations=count,
                  rounds=queue.get_extraction_job(job['id'])['started_rounds'],
                  digest=hashlib.sha256(json.dumps(data).encode()).hexdigest())
    engine.dispose()
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--parallel', action='store_true')
    parser.add_argument('--sku', default='W10531315')
    parser.add_argument('--pages', type=int, default=48)
    parser.add_argument('--latency', type=float, default=.04)
    parser.add_argument('--mixed-latency', action='store_true', help='Exercise the queue with slow and fast seller pages')
    args = parser.parse_args()
    with TemporaryDirectory(prefix='neve-sellers-') as temp, open(os.devnull, 'w') as log:
        with redirect_stdout(log):
            result = run(args, temp)
    print(json.dumps(result))
