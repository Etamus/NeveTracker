"""Collect public reference responses once, without opening or modifying the application DB for writing."""

import argparse
import gzip
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit
import requests

ROOT = Path(__file__).resolve().parents[1]
STORES = {"consul": "www.consul.com.br", "brastemp": "www.brastemp.com.br"}
CASES = ["W11199342", "W10531315", "W11647660", "BWF18AB", "BWJ14ABBNA", "ZZZ99999999"]
BLOCKS = {401, 403, 429, 503}


def write_json(path, value):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def select_cases(path):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in db.execute(
                "SELECT sku,description,cluster,brand,model,ean,mpn FROM known_skus ORDER BY sku"
            )
        ]
        sources = [
            dict(row)
            for row in db.execute(
                "SELECT sku,store,url,seller,brand,listing_name,validation_status FROM product_sources "
                "WHERE active=1 ORDER BY (validation_status='ok') DESC,match_confidence DESC,id"
            )
        ]
    parts = [r["sku"] for r in rows if r["cluster"] == "PEÇAS+"]
    others = [r["sku"] for r in rows if r["sku"] not in parts]
    order = list(dict.fromkeys([*CASES, *parts, *others]))[
        : max(275, len(set(CASES + parts)))
    ]
    catalog = {r["sku"]: r for r in rows}
    return [
        catalog.get(s, {"sku": s, "cluster": "Controle negativo"}) for s in order
    ], sources


def capture(out, name, targets):
    ledger = out / (name + ".json")
    events = json.loads(ledger.read_text(encoding="utf8")) if ledger.exists() else {}
    stop = next(
        (
            r["status"]
            for r in events.values()
            if r.get("status") in BLOCKS or r.get("barrier")
        ),
        None,
    )
    with requests.Session() as client:
        client.headers.update(
            {
                "User-Agent": "NeveTracker commercial audit/1.0",
                "Accept-Language": "pt-BR",
            }
        )
        for sku, url, params in targets:
            if sku in events:
                continue
            if stop:
                events[sku] = {"deferred_after": stop}
                continue
            started = monotonic()
            try:
                with client.get(
                    url, params=params, allow_redirects=False, timeout=(4, 9)
                ) as resp:
                    record = {
                        "status": resp.status_code,
                        "seconds": monotonic() - started,
                        "ttfb": resp.elapsed.total_seconds(),
                        "bytes": len(resp.content),
                    }
                    if resp.status_code == 200:
                        if not params and any(
                            pattern in resp.text[:16000].lower()
                            for pattern in (
                                "<title>robot check",
                                "<title>access denied",
                                "<title>captcha",
                            )
                        ):
                            record["barrier"] = True
                            stop = 403
                        else:
                            file = f"{name}-{sku}.gz"
                            (out / file).write_bytes(gzip.compress(resp.content))
                            record["file"] = file
                    if resp.status_code in BLOCKS:
                        stop = resp.status_code
                        record["retry_after"] = resp.headers.get("Retry-After")
            except requests.RequestException as exc:
                record = {"error": type(exc).__name__, "seconds": monotonic() - started}
            events[sku] = record
            write_json(ledger, events)
            sleep(0.12)
    write_json(ledger, events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases, sources = select_cases(args.db)
    write_json(out / "materials.json", cases)
    skus = [r["sku"] for r in cases]
    jobs = {
        k: [
            (
                s,
                "https://" + host + "/api/catalog_system/pub/products/search",
                {"ft": s, "_from": 0, "_to": 49},
            )
            for s in skus
        ]
        for k, host in STORES.items()
    }
    # A separate product-page panel uses registered links. Avoid repeated probing on denial.
    domain_rules = {
        "gold_service": "goldservice.com.br",
        "friolar": "friolarpecas.com.br",
        "dufrio": "dufrio.com.br",
        "magalu": "magazineluiza.com.br",
        "amazon": "amazon.com.br",
        "mercado_livre": "mercadolivre.com.br",
        "shopee": "shopee.com.br",
        "comclick": "comclick.com.br",
        "refrigeracao_mota": "refrigeracaomota.com.br",
        "mg_parts": "mgparts.com.br",
        "electrolux": "electrolux.com.br",
        "midea": "midea.com.br",
        "leroy_merlin": "leroymerlin.com.br",
    }
    for key, domain in domain_rules.items():
        panel = {}
        for row in sources:
            host = (urlsplit(row["url"]).hostname or "").lower()
            if (
                row["store"] == key
                and row["sku"] in skus
                and (host == domain or host.endswith("." + domain))
            ):
                panel.setdefault(row["sku"], row)
        priority = sorted(panel, key=lambda s: skus.index(s))[:5]
        write_json(out / ("urls-" + key + ".json"), {s: panel[s] for s in priority})
        jobs["pdp-" + key] = [(s, panel[s]["url"], None) for s in priority]
    with ThreadPoolExecutor(6) as pool:
        pending = [pool.submit(capture, out, k, t) for k, t in jobs.items()]
        for job in pending:
            job.result()
    print(f"{len(cases)} materiais; {len(jobs)} grupos de origem")


if __name__ == "__main__":
    main()
