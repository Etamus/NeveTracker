"""One existing specialist listing per registered part, with HTTP evidence and isolated writes."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

import requests

STORES = ("gold_service", "friolar", "comclick", "dufrio")


def run(args, temp):
    dbpath = Path(temp) / "test.db"
    os.environ["DATABASE_URL"] = "sqlite:///" + dbpath.as_posix()
    sys.path.insert(0, str(args.backend.resolve()))
    from database import engine, Base, SessionLocal
    from models.product import KnownSku
    from crawlers.base import parse_product_response
    from crawlers.profiles import STORE_PROFILES
    from crawlers.paged_discovery import valid_product_url
    from scrapy.http import HtmlResponse
    from services.product_resolver import ProductIdentity
    from services.scraper_service import _normalize_result, _save_result

    if Path(engine.url.database).resolve() != dbpath.resolve():
        raise RuntimeError("Banco de teste não isolado")
    Base.metadata.create_all(engine)
    folder = args.corpus / "pecas-especialistas"
    folder.mkdir(exist_ok=True)
    manifest = folder / "manifest.json"
    if args.capture:
        if manifest.exists():
            raise FileExistsError(manifest)
        with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as src:
            src.row_factory = sqlite3.Row
            materials = [
                dict(r)
                for r in src.execute(
                    "SELECT sku,description,model,brand,ean,mpn FROM known_skus WHERE cluster='PEÇAS+' ORDER BY sku"
                )
            ]
            plan = []
            groups = Counter()
            for m in materials:
                sku = m["sku"]
                candidates = [
                    dict(r)
                    for r in src.execute(
                        "SELECT store,url,seller,brand,asin,item_id,external_product_id FROM product_sources WHERE sku=? AND active=1 AND validation_status='ok' AND store IN (?,?,?,?) ORDER BY match_confidence DESC,id",
                        (sku, *STORES),
                    )
                ]
                candidates = [
                    r for r in candidates if valid_product_url(r["url"], r["store"])
                ]
                chosen = min(candidates, key=lambda r: groups[r["store"]], default=None)
                if chosen:
                    groups[chosen["store"]] += 1
                plan.append(dict(material=m, source=chosen))

        def capture(store):
            unavailable = None
            with requests.Session() as client:
                for ix, case in enumerate(plan):
                    source = case["source"]
                    if not source or source["store"] != store:
                        continue
                    if unavailable:
                        case["deferred_after"] = unavailable
                        continue
                    url = source["url"]
                    start = monotonic()
                    statuses = []
                    try:
                        for _ in range(3):
                            resp = client.get(
                                url, timeout=(4, 12), allow_redirects=False
                            )
                            statuses.append(resp.status_code)
                            if resp.status_code in (401, 403, 429, 503):
                                unavailable = resp.status_code
                            if resp.status_code not in (301, 302, 307, 308):
                                break
                            next_url = urljoin(url, resp.headers.get("location", ""))
                            if (
                                next_url == url
                                or not valid_product_url(next_url, store)
                                or urlsplit(next_url).hostname
                                != urlsplit(source["url"]).hostname
                            ):
                                break
                            url = next_url
                        case.update(status=resp.status_code, url=resp.url)
                        if resp.status_code == 200:
                            name = f"{ix}.html.gz"
                            (folder / name).write_bytes(gzip.compress(resp.content))
                            case["file"] = name
                    except requests.RequestException as exc:
                        case["error"] = type(exc).__name__
                    case.update(http=statuses, network_s=monotonic() - start)
                    sleep(0.65)

        with ThreadPoolExecutor(len(STORES)) as pool:
            list(pool.map(capture, STORES))
        manifest.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf8")
    else:
        plan = json.loads(manifest.read_text(encoding="utf8"))
    with SessionLocal.begin() as db:
        db.add_all(KnownSku(**case["material"]) for case in plan)
    rows = []
    started = monotonic()
    for case in plan:
        m = case["material"]
        s = case["source"]
        r = dict(
            sku=m["sku"],
            store=s["store"] if s else None,
            http=case.get("http", []),
            network_s=case.get("network_s"),
            status=case.get("status")
            or case.get("error")
            or ("adiado" if s else "sem URL validada"),
            offers=[],
        )
        rows.append(r)
        if not case.get("file"):
            continue
        t = monotonic()
        ident = ProductIdentity(
            m["sku"],
            m["ean"],
            m["mpn"],
            m["model"] or m["sku"],
            m["brand"],
            m["description"],
        )
        try:
            page = HtmlResponse(
                url=case["url"],
                body=gzip.decompress((folder / case["file"]).read_bytes()),
                encoding="utf8",
            )
            result = parse_product_response(
                page, SimpleNamespace(**s), ident, STORE_PROFILES[s["store"]]
            )
            r["status"] = result["status"]
            with SessionLocal.begin() as db:
                for row in result.get("items") or (
                    [result["item"]] if result.get("item") else []
                ):
                    offer = _normalize_result(row, ident.sku, identity=ident)
                    if offer:
                        _save_result(offer, db)
                        r.setdefault("commercial_fields", []).append(
                            {
                                k: offer.get(k)
                                for k in (
                                    "sku",
                                    "name",
                                    "url",
                                    "brand",
                                    "source",
                                    "store",
                                    "availability",
                                    "price",
                                    "cash_price",
                                    "installment_price",
                                    "installment_count",
                                    "installment_value",
                                    "payment_difference",
                                    "shipping_cost",
                                    "delivery_min_days",
                                    "delivery_max_days",
                                    "delivery_days_type",
                                    "destination_zip",
                                    "fulfillment_type",
                                    "fulfilled_by",
                                    "fulfillment_evidence",
                                )
                            }
                        )
                        r["offers"].append(
                            [
                                offer.get(k)
                                for k in (
                                    "source",
                                    "store",
                                    "url",
                                    "price",
                                    "availability",
                                    "installment_price",
                                )
                            ]
                        )
        except Exception as exc:
            r.update(status=type(exc).__name__, offers=[])
        r["parse_write_s"] = monotonic() - t
    args.out.write_text(
        json.dumps(
            dict(rows=rows, processing_s=monotonic() - started), ensure_ascii=False
        ),
        encoding="utf8",
    )
    engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path)
    p.add_argument("--backend", type=Path, required=True)
    p.add_argument("--corpus", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--capture", action="store_true")
    args = p.parse_args()
    if args.capture and not args.db:
        p.error("Informe o banco de origem em modo leitura.")
    if args.out.exists():
        raise FileExistsError(args.out)
    with TemporaryDirectory(prefix="neve-specialist-") as temp:
        run(args, temp)
