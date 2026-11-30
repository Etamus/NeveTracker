"""Optional, anonymous Shopify lookups for the MG Parts storefront."""
import logging
import re
from concurrent.futures import ThreadPoolExecutor, wait
from threading import BoundedSemaphore, Lock, local
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util import Retry

from services.extraction_resources import (
    optional_request_slot, remaining_request_time, request_deadline, submit_in_context,
)
from services.product_resolver import resolve_candidate
from services.product_sources import canonical_source_url


ORIGIN = "https://www.mgparts.com.br"
_log = logging.getLogger(__name__)
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mg-parts-api")
_slots = BoundedSemaphore(2)
_local = local()
_cooldown_lock = Lock()
_retry_at = 0


def optional_lookup(function, *args):
    # Never queue optional work behind another SKU or hold a database session.
    remaining = remaining_request_time()
    if not _slots.acquire(blocking=False):
        return None
    deadline = monotonic() + min(3, remaining if remaining is not None else 3)

    def run():
        try:
            with request_deadline(deadline):
                return function(*args)
        except Exception as exc:
            # Cancellation propagates separately (ExtractionCancelled is BaseException).
            _log.debug("Optional Shopify lookup failed: %s", type(exc).__name__)
            return None

    try:
        future = submit_in_context(_workers, run)
    except BaseException:
        _slots.release()
        raise
    future.add_done_callback(lambda _: _slots.release())
    return future


def ready_results(jobs):
    jobs = {key: future for key, future in jobs.items() if future is not None}
    if not jobs:
        return {}
    done, pending = wait(jobs.values(), timeout=0.25)
    for future in pending:
        future.cancel()
    return {key: future.result() for key, future in jobs.items() if future in done}


def _read(path, params=None):
    global _retry_at
    with _cooldown_lock:
        if monotonic() < _retry_at:
            return {}
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    with optional_request_slot("mg_parts") as reserved:
        if not reserved:
            return {}
        with _local.session.get(ORIGIN + path, params=params, headers={"Accept": "application/json"},
                                timeout=min(3, remaining_request_time() or 3), allow_redirects=False) as response:
            if response.status_code in {429, 503}:
                try:
                    delay = Retry().get_retry_after(response)
                except InvalidHeader:
                    delay = None
                with _cooldown_lock:
                    _retry_at = max(_retry_at, monotonic() + (delay or 60))
            if response.status_code != 200:
                return {}
            data = response.json()
            return data if isinstance(data, dict) else {}


def product_handle(url):
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc in {"mgparts.com.br", "www.mgparts.com.br"}:
        match = re.fullmatch(r"/products/([a-z0-9-]+)/?", parsed.path)
        if match:
            return match[1]


def discover(identity):
    data = _read("/search/suggest.json", {
        "q": identity.sku, "resources[type]": "product", "resources[limit]": 10,
        "resources[options][fields]": "title,variants.sku", "resources[options][unavailable_products]": "show",
    })
    candidates = []
    for product in ((data.get("resources") or {}).get("results") or {}).get("products") or []:
        handle = product.get("handle")
        if not isinstance(handle, str) or not re.fullmatch(r"[a-z0-9-]+", handle):
            continue
        item = {"name": product.get("title"), "url": f"{ORIGIN}/products/{handle}",
                "source": "MG Parts", "seller": "MG Parts", "store": "MG Parts",
                "discovery_method": "shopify_predictive_search"}
        if resolve_candidate(identity, item).accepted:
            candidates.append(item)
    return candidates


def read_product(handle):
    if not re.fullmatch(r"[a-z0-9-]+", handle):
        return None
    # Shopify's integer prices use the storefront session's presentment currency.
    if monotonic() >= getattr(_local, "brl_until", 0):
        if _read("/cart.js").get("currency") != "BRL":
            return None
        _local.brl_until = monotonic() + 300
    product = _read(f"/products/{handle}.js")
    return product if product.get("handle") == handle else None


def verified_offer(product, url, identity):
    if not product or product.get("handle") != product_handle(url):
        return None
    if not isinstance(product.get("title"), str) or not product["title"].strip():
        return None
    variants = product.get("variants") or []
    if not isinstance(variants, list) or not all(isinstance(row, dict) for row in variants):
        return None
    selected = parse_qs(urlsplit(url).query).get("variant")
    matches = [v for v in variants if str(v.get("sku") or "").strip().upper() == identity.sku.upper()
               and (selected == [str(v.get("id"))] if selected else len(variants) == 1)]
    if len(matches) != 1:
        return None
    variant = matches[0]
    available, cents = variant.get("available"), variant.get("price")
    if (type(variant.get("id")) is not int or variant["id"] <= 0 or type(available) is not bool
            or available and (type(cents) is not int or cents <= 0)):
        return None
    item = {"name": product.get("title"), "sku": variant["sku"], "structured_sku": variant["sku"],
            "url": url, "source": "MG Parts", "store": "MG Parts", "seller": "MG Parts",
            "brand": product.get("vendor") or identity.brand, "category": product.get("type") or identity.name or identity.sku,
            "image_url": urljoin(ORIGIN, product["featured_image"]) if isinstance(product.get("featured_image"), str) else None,
            "price": cents / 100 if available else None,
            "availability": "in_stock" if available else "out_of_stock", "discovery_source": "shopify_product_api",
            "_shopify_variant": {"id": variant["id"], "available": available, "sku": variant["sku"], "url": url}}
    match = resolve_candidate(identity, item)
    return {"status": "OK", "items": [item], "match": match} if match.accepted else None


def supplement(html, verified):
    """Keep richer valid page observations. Recover only an unreadable matching offer."""
    status = (html or {}).get("status")
    offer = verified["items"][0]
    if status == "OK" and offer["availability"] == "in_stock":
        # The existing logistics path can quote this verified variant directly.
        # Preserve the seller price, payment terms and page context from HTML.
        for item in html.get("items") or [html.get("item") or {}]:
            if (item.get("seller") or item.get("store")) == offer["seller"] and (
                canonical_source_url(item.get("url")) == canonical_source_url(offer["url"])
                and item.get('sku') == offer['sku']
            ):
                item["_shopify_variant"] = offer["_shopify_variant"]
    if status in {None, "PARSER_ERROR", "TIMEOUT", "BROWSER_ERROR", "BLOCKED"}:
        return verified
    if status == "OUT_OF_STOCK" and offer["availability"] == "out_of_stock":
        return verified
    return html
