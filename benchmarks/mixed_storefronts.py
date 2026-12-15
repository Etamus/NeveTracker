"""Live mixed-domain benchmark with real discovery, in an empty temporary database.

Domains already refusing this test are reported separately. Browser and external
search fallbacks are disabled in this public-HTTP experiment. Authenticated
marketplaces are measured separately with the user's specific listing.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

import psutil
import extraction_trace as trace


def run(args, folder):
    database = Path(folder) / "mixed.db"
    os.environ["DATABASE_URL"] = "sqlite:///" + database.as_posix()
    sys.path.insert(0, str(args.backend.resolve()))
    from database import Base, SessionLocal, engine
    from models.product import KnownSku, ProductSource, CrawlerControl
    from services import (
        crawler_control,
        precise_extraction,
        quick_extraction,
        http_client,
        scrape_pagination,
    )
    from services.store_registry import TARGET_STORES

    if Path(engine.url.database).resolve() != database.resolve():
        raise ValueError("Banco de teste não isolado")
    Base.metadata.create_all(engine)
    crawler_control.FIXED_SETTINGS.update(
        external_discovery_fallback=False,
        playwright_product_fallback=False,
        playwright_shipping_fallback=False,
    )
    # This panel measures public HTTP. Keep access refusals as observed, even
    # when an archived version would try another transport or open a browser.
    original_recovery = http_client.recover_public_html
    for module in list(sys.modules.values()):
        if module and vars(module).get("recover_public_html") is original_recovery:
            module.recover_public_html = lambda response, *a, **kw: response
    scrape_pagination.browser_available = lambda url: False
    materials = json.loads((args.corpus / "materials.json").read_text(encoding="utf8"))
    omitted = dict(
        mercado_livre="HTTP 403 no anúncio",
        shopee="sessão e CEPs medidos separadamente",
    )
    stores = []
    for store in TARGET_STORES:
        key = store["key"]
        if args.stores and key not in args.stores:
            continue
        ledger = args.corpus / f"pdp-{key}.json"
        if ledger.exists():
            for hit in json.loads(ledger.read_text(encoding="utf8")).values():
                if hit.get("status") in (401, 403, 429, 503):
                    omitted[key] = f"HTTP {hit['status']} na captura desta rodada"
                    break
        if key not in omitted:
            stores.append(key)
    if not stores:
        raise ValueError("Nenhuma loja disponível no painel solicitado")
    with SessionLocal.begin() as db:
        if args.parallel_pages:
            db.add(CrawlerControl(id=1, precise_parallel_pages=True))
        db.add_all(KnownSku(**r) for r in materials if r["sku"] in args.skus)
        if args.known:
            for store in stores:
                file = args.corpus / f"urls-{store}.json"
                if file.is_file():
                    sources = json.loads(file.read_text(encoding="utf8"))
                    for sku in args.skus:
                        if sku in sources:
                            db.add(ProductSource(**sources[sku], active=True))
    trace.install(engine)

    def measure(sku):
        token = trace.current.set(sku)
        trace.start[sku] = perf_counter()
        since = datetime.utcnow()
        rounds = 0
        try:
            while True:
                with SessionLocal() as db:
                    rounds += 1
                    if args.mode == "precise":
                        result = precise_extraction.run_precise_extraction(
                            sku,
                            db,
                            stores=stores,
                            postal_code=args.cep,
                            collection_after=since,
                            resume=rounds > 1,
                        )
                    else:
                        result = quick_extraction.run_quick_extraction(
                            sku, db, stores=stores, postal_code=args.cep
                        )
                if not result.get("more_work") or rounds >= args.rounds:
                    break
            fields = (
                "source",
                "store",
                "url",
                "current_price",
                "availability",
                "destination_zip",
                "shipping_cost",
                "delivery_max_days",
            )
            return dict(
                sku=sku,
                seconds=perf_counter() - trace.start[sku],
                rounds=rounds,
                more_work=result.get("more_work"),
                offers=[
                    [r.get(k) for k in fields]
                    for r in result.get("results", [])
                    if not r.get("is_cached")
                ],
                coverage=result.get("coverage_by_store"),
                limitations=result.get("limitations"),
                first=trace.first[sku],
                stages=trace.stages[sku],
                counts=trace.counts[sku],
            )
        except Exception as exc:
            return dict(
                sku=sku,
                seconds=perf_counter() - trace.start[sku],
                rounds=rounds,
                error=repr(exc),
                offers=[],
            )
        finally:
            trace.current.reset(token)

    t = perf_counter()
    cpu = process_time()
    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(measure, args.skus))
    data = dict(
        stores=stores,
        omitted=omitted,
        known=args.known,
        mode=args.mode,
        rows=rows,
        wall=perf_counter() - t,
        cpu=process_time() - cpu,
        rss=psutil.Process().memory_info().rss,
    )
    args.out.write_text(
        json.dumps(data, ensure_ascii=False, default=str), encoding="utf8"
    )
    engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backend", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--mode", choices=["quick", "precise"], required=True)
    p.add_argument("--known", action="store_true")
    p.add_argument("--parallel-pages", action="store_true")
    p.add_argument("--stores", nargs="+")
    p.add_argument("--rounds", type=int, default=12)
    p.add_argument("--cep", default="01001000")
    p.add_argument(
        "--skus", nargs="+", default=["W11199342", "W10531315", "W11647660", "BWF18AB"]
    )
    args = p.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    with TemporaryDirectory(prefix="neve-mixed-") as folder:
        run(args, folder)
