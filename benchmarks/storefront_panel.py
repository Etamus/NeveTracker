"""Replay fresh product pages, two shipping destinations and real SQLite writes."""

import argparse
import gzip
import json
import inspect
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit
from unittest.mock import patch

import requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--capture-logistics", action="store_true")
    parser.add_argument("--parser", choices=("default", "lxml"), default="default")
    args = parser.parse_args()
    read = lambda p: json.loads(p.read_text(encoding="utf8"))
    corpus = args.corpus
    ceps = ("01001000", "30130003")
    with TemporaryDirectory(prefix="neve-pdp-") as folder:
        os.environ["DATABASE_URL"] = (
            "sqlite:///" + (Path(folder) / "panel.db").as_posix()
        )
        sys.path.insert(0, str(args.backend.resolve()))
        from bs4 import BeautifulSoup
        from crawlers import base

        parse_product_response = base.parse_product_response
        from crawlers.profiles import STORE_PROFILES, DEFAULT_PROFILE
        from database import Base, engine, SessionLocal
        from scrapy.http import HtmlResponse
        from services import offer_enrichment as enrichment
        from services.product_resolver import ProductIdentity
        from services.scraper_service import _normalize_result, _save_result

        scoped_normalization = (
            "identity" in inspect.signature(_normalize_result).parameters
        )
        from services.structured_products import merge_offer_details
        from services.shopee_public import parse_public_html
        from crawlers.mercado_livre_public import parse_product_html

        Base.metadata.create_all(engine)
        materials = {r["sku"]: r for r in read(corpus / "materials.json")}
        logs = []
        refused = set()
        with requests.Session() as capture, SessionLocal() as db:
            for ledger in sorted(corpus.glob("pdp-*.json")):
                store = ledger.stem[4:]
                urls = read(corpus / ("urls-" + store + ".json"))
                for sku, hit in read(ledger).items():
                    record = dict(
                        store=store, sku=sku, http=hit.get("status"), offers=[]
                    )
                    logs.append(record)
                    if not hit.get("file"):
                        record["status"] = (
                            hit.get("error")
                            or hit.get("deferred_after")
                            or hit.get("status")
                        )
                        continue
                    reg = materials[sku]
                    info = urls[sku]
                    source = SimpleNamespace(
                        **info, asin=None, item_id=None, external_product_id=None
                    )
                    identity = ProductIdentity(
                        sku,
                        reg.get("ean"),
                        reg.get("mpn"),
                        reg.get("model") or sku,
                        reg.get("brand"),
                        reg.get("description"),
                    )
                    body = gzip.decompress((corpus / hit["file"]).read_bytes())
                    response = HtmlResponse(url=info["url"], body=body, encoding="utf8")
                    if args.capture_logistics and store in {"friolar", "gold_service"}:
                        key = re.search(
                            r"""var\s+PRODUTO_ID\s*=\s*['"](\d+)""", response.text
                        )
                        endpoint = re.search(
                            r"""URL_PRODUTO_FRETE_CALCULAR\s*=\s*['"]([^'"]+)""",
                            response.text,
                        )
                        for cep in ceps:
                            if not key or not endpoint or store in refused:
                                continue
                            url = urljoin(info["url"], endpoint.group(1))
                            if (
                                urlsplit(url).netloc != urlsplit(info["url"]).netloc
                                or urlsplit(url).scheme != "https"
                            ):
                                continue
                            path = corpus / f"rates-{store}-{key[1]}-{cep}.gz"
                            if path.exists():
                                continue
                            try:
                                result = capture.get(
                                    url,
                                    params={
                                        "cep": cep,
                                        "produto_id": key[1],
                                        "quantidade": 1,
                                    },
                                    timeout=(4, 10),
                                    allow_redirects=False,
                                )
                                if result.status_code in {401, 403, 429, 503}:
                                    refused.add(store)
                                if result.status_code == 200 and isinstance(
                                    result.json(), list
                                ):
                                    path.write_bytes(gzip.compress(result.content))
                                else:
                                    record.setdefault("capture_issues", {})[cep] = (
                                        result.status_code
                                    )
                            except (ValueError, requests.RequestException) as exc:
                                record.setdefault("capture_issues", {})[cep] = type(
                                    exc
                                ).__name__
                    t = perf_counter()
                    if store == "shopee":
                        out = parse_public_html(response.text, source, identity)
                    elif store == "mercado_livre":
                        out = parse_product_html(
                            response.text, response.url, source, identity
                        )
                    else:
                        extra = {}
                        if hasattr(base, "ProductPage"):
                            page = base.ProductPage(response)
                            extra["page"] = page
                            if args.parser == "lxml":
                                page.soup = BeautifulSoup(response.text, "lxml")
                        out = parse_product_response(
                            response,
                            source,
                            identity,
                            STORE_PROFILES.get(store, DEFAULT_PROFILE),
                            **extra,
                        )
                    record.update(status=out["status"], parse_s=perf_counter() - t)
                    for item in out.get("items") or (
                        [out["item"]] if out.get("item") else []
                    ):

                        class Rates:
                            def close(self):
                                pass

                            def get(self, url, *, params, **kwargs):
                                path = (
                                    corpus
                                    / f"rates-{store}-{params['produto_id']}-{params['cep']}.gz"
                                )
                                return SimpleNamespace(
                                    status_code=200 if path.exists() else 404,
                                    json=lambda: json.loads(
                                        gzip.decompress(path.read_bytes())
                                    ),
                                )

                        for cep in (
                            ceps if store in {"friolar", "gold_service"} else (None,)
                        ):
                            enrich_t = perf_counter()
                            value = item
                            if cep:
                                with patch.object(enrichment, "_session", Rates):
                                    detail = enrichment._fetch_details_uncached(
                                        item["url"], item.get("price"), cep, item
                                    )
                                value = merge_offer_details(item, detail)
                            persist_t = perf_counter()
                            norm = _normalize_result(
                                value,
                                sku,
                                item["source"],
                                **(
                                    {"identity": identity}
                                    if scoped_normalization
                                    else {}
                                ),
                            )
                            if norm:
                                _save_result(norm, db)
                                db.commit()
                            record["offers"].append(
                                dict(
                                    cep=cep,
                                    fields={
                                        k: v
                                        for k, v in (norm or {}).items()
                                        if not k.startswith("_")
                                        and k
                                        not in {"captured_at", "logistics_captured_at"}
                                    },
                                    enrich_s=persist_t - enrich_t,
                                    write_s=perf_counter() - persist_t,
                                )
                            )
                    record["total_s"] = perf_counter() - t
        engine.dispose()
    args.out.write_text(
        json.dumps(logs, ensure_ascii=False, default=str), encoding="utf8"
    )


if __name__ == "__main__":
    main()
