"""Validate a supplied listing in an authorized local session, using a temporary database."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit


def run(args, folder):
    dbpath = Path(folder) / "observations.db"
    os.environ["DATABASE_URL"] = "sqlite:///" + dbpath.as_posix()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from database import Base, engine, SessionLocal
    from services.marketplace_intervention import suspension
    from services.product_resolver import ProductIdentity, resolve_candidate
    from services.marketplace_validation import search_url
    from services.store_registry import find_target_store
    from services.scraper_service import _normalize_result, _save_result
    from services.shopee_public import item_ids, collect_browser
    from services.shopee_session_search import search
    from services.shopee_shipping import quote_destinations
    from services.marketplace_session import render_page
    from services.mercado_livre_browser import page_status
    from crawlers.mercado_livre_public import parse_product_html

    store = find_target_store(None, None, args.url)
    if (
        not store
        or store["key"] not in ("mercado_livre", "shopee")
        or urlsplit(args.url).scheme != "https"
    ):
        raise ValueError("Informe o anúncio de um dos dois marketplaces")
    key = store["key"]
    if suspension(key):
        return {"store": key, "status": "aguardando verificação"}
    if Path(engine.url.database).resolve() != dbpath.resolve():
        raise RuntimeError("Banco de teste não isolado")
    identity = ProductIdentity(sku=args.sku, model=args.sku, brand=args.brand)
    shop, item = item_ids(args.url)
    source = SimpleNamespace(
        url=args.url,
        store=key,
        seller=None,
        shop_id=shop,
        item_id=item,
        asin=None,
        brand=args.brand,
        external_product_id=None,
    )
    report = {"store": key, "sku": args.sku, "saved": 0}
    if args.page is not None:
        if key != "shopee" or args.page < 0:
            raise ValueError("Página inválida")
        url = search_url(key, getattr(args, "search_term", None) or args.sku) + "&page=" + str(args.page)
        diagnostic = {}
        items, next_page, ok = search(url, diagnostics=diagnostic)
        report["search"] = {
            "page": args.page,
            "status": diagnostic.get("status"),
            "count": len(items),
            "success": ok,
            "next_page": next_page,
            "matches": [
                i["url"] for i in items if resolve_candidate(identity, i).accepted
            ],
        }
        if args.search_only or not ok:
            return report
    if key == "shopee":
        result = collect_browser(source, identity, timeout=15)
    else:
        page = render_page(key, args.url, timeout=15)
        state = page.get("status")
        if state == "OK":
            state, _ = page_status(
                page.get("html", ""),
                page.get("url") or args.url,
                page.get("http_status") or 200,
            )
        report.update(http=page.get("http_status"), status=state)
        if state != "OK":
            return report
        result = parse_product_html(page["html"], page["url"], source, identity)
    report["status"] = result.get("status")
    if result.get("status") != "OK":
        return report
    items = result.get("items") or ([result["item"]] if result.get("item") else [])
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as session:
        for offer in items:
            row = _normalize_result(offer, args.sku, store["label"], identity=identity)
            if row:
                _save_result(row, session)
                report["saved"] += 1
                report.setdefault("offers", []).append(
                    {
                        k: row.get(k)
                        for k in ("name", "url", "price", "store", "availability")
                    }
                )
                if key == "shopee" and args.ceps:
                    quotes = quote_destinations(row, args.ceps, timeout=18) or {}
                    report.setdefault("quotes", {})[row["url"]] = {
                        cep: {
                            field: q.get(field)
                            for field in (
                                "destination_zip",
                                "price",
                                "shipping_cost",
                                "delivery_min_days",
                                "delivery_max_days",
                                "delivery_days_type",
                            )
                        }
                        for cep, q in quotes.items()
                    }
    engine.dispose()
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sku", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--brand")
    p.add_argument("--ceps", nargs="*", default=[])
    p.add_argument("--page", type=int)
    p.add_argument("--search-term", help="Repeat the storefront's exact query while validating against --sku")
    p.add_argument("--search-only", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    with TemporaryDirectory(prefix="neve-market-") as tmp:
        try:
            result = run(args, tmp)
        finally:
            if "database" in sys.modules:
                sys.modules["database"].engine.dispose()
    args.out.write_text(
        json.dumps(result, ensure_ascii=False, default=str), encoding="utf8"
    )
