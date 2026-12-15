from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import islice
import math
import re
from services.seller_selection import seller_matches
from types import SimpleNamespace
from sqlalchemy.orm import sessionmaker
from sqlalchemy import tuple_
from services.observation_writer import persist_observations as _persist_observations
from threading import BoundedSemaphore, Condition, RLock
from cachetools import TTLCache, cached
from urllib.parse import urlparse

from crawlers.paged_discovery import valid_product_url as _valid_store_url
from crawlers.registry import collect_product_source
from crawlers.scrapy_engine import collect_sources_with_scrapy
from services.extraction_resources import check_cancelled, submit_in_context
from services.offer_enrichment import enrich_offers, normalize_postal_code
from models.product import KnownSku, PriceHistory, Product, ProductSource, ScrapeCursor
from services.bing_shopping import search_bing_shopping
from scrapers.comparison import scrape_comparison_offers
from services.crawler_control import get_control
from services import mg_parts_public
from services.product_resolver import BUNDLE_MISMATCH, appliance_variant, identity_from_models, resolve_candidate
from services.scrape_pagination import (
    browser_retry_due, coverage_rows, summarize_store_coverage, discover_html_pages, discover_indexed_pages, enqueue_seller_offer_page,
)
from services.product_sources import (
    active_sources,
    canonical_source_url,
    mark_source_result,
    upsert_product_source,
)
from services.playwright_fallback import collect_product_with_playwright, collect_shipping_with_playwright
from services.store_registry import TARGET_STORES, find_target_store
from services.structured_products import merge_offer_details, offer_available
from services.browser_health import browser_available, record_browser_result


MAX_COLLECTION_PER_RUN = 40
MAX_COLLECTION_PER_STORE = 12
MAX_DISCOVERY_STORES_PER_RUN = 3
FAILED_SOURCE_RETRY_AFTER = timedelta(minutes=30)
_external_cache = TTLCache(maxsize=1000, ttl=900)
_external_condition = Condition(RLock())
_sqlite_discovery_connections = BoundedSemaphore(4)
# Public catalog workers reuse their own TLS connections between materials.
# Account browsers and SQLite sessions never enter this pool.
_catalog_workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix='public-catalog')
_external_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='external-discovery')


@contextmanager
def _discovery_connection(bind):
    if bind.dialect.name != 'sqlite':
        yield
        return
    # Parallel discovery nests under SKU workers. Reserve a shared budget so it
    # cannot occupy all SQLite connections while other SKUs and the UI need them.
    while not _sqlite_discovery_connections.acquire(timeout=.1):
        check_cancelled()
    try:
        check_cancelled()
        yield
    finally:
        _sqlite_discovery_connections.release()


@cached(_external_cache, key=lambda search, term, store_keys: (search, term.strip().lower(), store_keys), condition=_external_condition)
def _shared_external_search(search, term, store_keys):
    # Parallel storefronts share one in-flight comparator request for this SKU.
    return search(term, store_keys=store_keys) or []


def _source_due(source, collection_after, now):
    if (source.validation_status == 'ok' and collection_after and source.last_attempted_at
            and source.last_attempted_at >= collection_after):
        return False
    from services.marketplace_intervention import suspension as pending,released_after
    if getattr(source,'store',None) in {'mercado_livre','shopee'}:
        if pending(source.store):return False
        if source.validation_status!='ok' and released_after(source.store,source.last_attempted_at):return True
    if collection_after and source.last_attempted_at and source.last_attempted_at >= collection_after:
        return False
    if collection_after and getattr(source,'store',None)=='mercado_livre' and source.validation_status in {'blocked','timeout','parser_error'}:
        # A new explicit run must try the public transport, rather than inherit
        # the previous run's desktop failure for another thirty minutes.
        return True
    if getattr(source, 'store', None) == 'mercado_livre':
        from services.mercado_livre_session import validated_after
        if validated_after(source.last_attempted_at):
            return True
    if getattr(source,'store',None)=='shopee':
        from services.marketplace_session import validated_after
        if validated_after('shopee',source.last_attempted_at):return True
    return not (
        source.validation_status in {"blocked", "timeout", "parser_error"}
        and source.last_attempted_at
        and now - source.last_attempted_at < FAILED_SOURCE_RETRY_AFTER
    )


def _source_batch(sources, limit=MAX_COLLECTION_PER_RUN, per_store=MAX_COLLECTION_PER_STORE):
    grouped = defaultdict(list)
    for source in sources:
        grouped[source.store].append(source)
    selected = []
    for index in range(per_store):
        for store_sources in grouped.values():
            if index < len(store_sources):
                selected.append(store_sources[index])
                if len(selected) >= limit:
                    return selected
    return selected


def _identity(db, sku):
    known = db.query(KnownSku).filter(KnownSku.sku == sku).first()
    if not known:
        known = KnownSku(sku=sku)
        db.add(known)
        db.flush()
    products = db.query(Product).filter(Product.sku == sku).all()
    return identity_from_models(known, products), products


@lru_cache(maxsize=4096)
def _registered_title_match(identity, title, url):
    # Only immutable matching inputs. Corrected material metadata, titles and
    # variant URLs immediately form different keys, including during a resume.
    return resolve_candidate(identity, {"name": title, "url": url})


def _bootstrap_existing_sources(db, identity, products, selected_stores=None):
    variant = appliance_variant(identity.sku)
    if (selected_stores is not None and not selected_stores) or (not products and not variant):
        return 0
    # A product can have separate seller observations on the same PDP, and
    # dozens of historical rows per CEP. Read only distinct source identities.
    known = set(db.query(ProductSource.store, ProductSource.url, ProductSource.seller)
                .filter(ProductSource.sku == identity.sku))
    by_id = {product.id: product for product in products}
    offers = db.query(PriceHistory.product_id, PriceHistory.url, PriceHistory.source, PriceHistory.store).join(
        Product, Product.id == PriceHistory.product_id
    ).filter(Product.sku == identity.sku, PriceHistory.url.is_not(None)).distinct()
    created = 0
    if variant:
        for source in active_sources(db, variant.group(1), selected_stores):
            if not _valid_store_url(source.url, source.store):
                continue
            key = (source.store, source.url, source.seller)
            if key in known or not source.listing_name:
                continue
            candidate = {"name": source.listing_name, "url": source.url, "seller": source.seller,
                         "model": source.model, "brand": source.brand, "_seller_unknown": not source.seller}
            match = resolve_candidate(identity, candidate)
            if match.accepted and upsert_product_source(db, identity, source.store, candidate, match):
                known.add(key)
                created += 1
    for price in offers:
        store = find_target_store(price.source, price.store, price.url)
        if (not store or (selected_stores is not None and store["key"] not in selected_stores)
                or not _valid_store_url(price.url, store["key"])):
            continue
        key = (store["key"], canonical_source_url(price.url)[:2000], str(price.store or store['key'])[:120])
        product = by_id.get(price.product_id)
        if key in known or product is None:
            continue
        candidate = {"name": product.name, "url": key[1], "seller": key[2], "brand": product.brand}
        match = resolve_candidate(identity, candidate)
        if match.accepted and upsert_product_source(db, identity, store["key"], candidate, match):
            known.add(key)
            created += 1
    if created:
        db.commit()
    return created


def _direct_candidates(store, identity, timeout, catalog_products=None, catalog_snapshots=None, supplemental_api=False):
    if store['key'] in {'electrolux','midea','consul','brastemp'}:
        from services.vtex_public import catalog, catalog_offers
        try:
            if catalog_products is None or isinstance(catalog_products, Exception):
                catalog_products = catalog(store['key'], identity.sku, timeout, **({'supplemental_api': True} if supplemental_api else {}))
            if catalog_snapshots is not None:
                catalog_snapshots[store['key']] = catalog_products
            return catalog_offers(store['key'], identity.sku, catalog_products, identity=identity)
        except Exception as exc:print(f"[CATALOG][{store['key']}] {exc}")
    if store["key"] in {"amazon", "magalu", "mercado_livre"}:
        return []

    candidates = []
    if store['key'] == 'dufrio':
        from services.manufacturer_pages import sitemap_candidates
        try:
            for term in tuple(dict.fromkeys((identity.sku, *identity.search_terms)))[:3]:
                candidates.extend({**item, 'seller': store['label']} for item in sitemap_candidates('dufrio', term, timeout))
        except Exception as exc:
            print(f"[DISCOVERY][DUFRIO] Sitemap indisponível: {exc}")
        if candidates:
            return candidates
    for scraper in store.get("direct_scrapers", ()):
        for term in tuple(dict.fromkeys((identity.sku, *identity.search_terms)))[:3]:
            try:
                result = scraper(term) or []
            except Exception as exc:
                print(f"[DISCOVERY][{store['key'].upper()}] PARSER_ERROR: {exc}")
                result = []
            candidates.extend(result)
    return candidates


def _belongs_to_store(item, store_key):
    matched = find_target_store(item.get("source"), item.get("store"), item.get("url"))
    return bool(matched and matched["key"] == store_key)


def _valid_offer(identity, item, match=None, expected_store=None):
    store = find_target_store(item.get("source"))
    price = item.get("price")
    seller = str(item.get("seller") or item.get("store") or "").strip()
    title_skus = {value.upper() for value in re.findall(r"\bW\d{8}\b", str(item.get("name") or ""), re.I)}
    if (
        not store or (expected_store is not None and store["key"] != expected_store)
        or not _valid_store_url(item.get("url"), store["key"])
        or not seller or isinstance(price, bool)
        or (price is None and offer_available(item))
        or (price is not None and (not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0))
        or (re.fullmatch(r'W\d{8}', identity.sku.upper()) and title_skus and identity.sku.upper() not in title_skus)
        or not (match or resolve_candidate(identity, item)).accepted
    ):
        return False
    shipping = item.get("shipping_cost")
    if shipping is not None and (
        isinstance(shipping, bool) or not isinstance(shipping, (int, float))
        or not math.isfinite(shipping) or shipping < 0
    ):
        return False
    for field in ("delivery_min_days", "delivery_max_days"):
        value = item.get(field)
        if value is None:
            continue
        try:
            numeric_days = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if (
            isinstance(value, bool) or not math.isfinite(numeric_days)
            or numeric_days < 0 or not numeric_days.is_integer()
        ):
            return False
        item[field] = int(numeric_days)
    minimum = item.get("delivery_min_days")
    maximum = item.get("delivery_max_days")
    return not (minimum is not None and maximum is not None and maximum < minimum)


def _external_candidates(identity, store_key, store_keys=None):
    store_keys = store_keys or (store_key,)
    result = []
    seen = set()
    for term in tuple(dict.fromkeys((identity.sku, *identity.search_terms)))[:2]:
        for search in (search_bing_shopping, scrape_comparison_offers):
            check_cancelled()
            try:
                candidates = _shared_external_search(search, term, store_keys)
            except Exception as exc:
                print(f"[DISCOVERY][{store_key.upper()}] SEARCH_ERROR: {exc}")
                continue
            for item in candidates:
                key = (item.get("url"), item.get("seller") or item.get("store"))
                if _belongs_to_store(item, store_key) and key not in seen:
                    seen.add(key)
                    result.append(item)
    return result


def _html_and_parallel_api(db, identity, store, control, progress, include_other_sources, catalog_products=None, catalog_snapshots=None):
    """Keep database-backed HTML discovery on its owning thread."""
    from services.vtex_public import HOSTS
    native_catalog = store['key'] in HOSTS
    def html():
        try:
            return discover_html_pages(db, identity, store, control.request_timeout_seconds, progress=progress)
        except Exception as exc:
            print(f"[DISCOVERY][{store['key'].upper()}] HTML_ERROR: {exc}")
            return []
    if include_other_sources and store['key'] == 'mg_parts' and getattr(control, 'api_with_scraping', True):
        future = mg_parts_public.optional_lookup(mg_parts_public.discover, identity)
        candidates = html()
        extras = mg_parts_public.ready_results({'search': future}).get('search') or []
        known = {mg_parts_public.product_handle(item['url']) for item in candidates if item.get('url')
                 and resolve_candidate(identity, item).accepted}
        return candidates + [item for item in extras if mg_parts_public.product_handle(item['url']) not in known], None
    if not include_other_sources or not native_catalog:
        return html(), None
    future = submit_in_context(
        _catalog_workers, _direct_candidates, store, identity, control.request_timeout_seconds,
        **({'supplemental_api': True} if store['key'] == 'midea' and getattr(control, 'api_with_scraping', True) else {}),
        **({'catalog_products': catalog_products} if catalog_products is not None else {}),
        **({'catalog_snapshots': catalog_snapshots} if catalog_snapshots is not None else {}),
    )
    try:
        candidates = html()
        try:
            direct = future.result()
        except Exception as exc:
            print(f"[DISCOVERY][{store['key'].upper()}] API_ERROR: {exc}")
            direct = []
        return candidates, direct
    finally:
        future.cancel()


def _discover_store(
    db, identity, store, control, known_source_ids=None, retry_failed=False,
    progress=None, include_other_sources=True, catalog_products=None, catalog_snapshots=None,
):
    check_cancelled()
    if getattr(control, 'precise_parallel_pages', False):
        progress = progress if progress is not None else {}
        progress.update(parallel_pages=True, seller_page_workers=min(4, control.concurrent_requests_per_domain))
    known_source_ids = set(known_source_ids or ())
    saved = []
    seen = set()
    seen_with_price = set()
    saved_ids = set()

    def save_candidates(candidates, method):
        for candidate in candidates:
            check_cancelled()
            if not seller_matches(getattr(control,'sellers',{}),candidate,store['key'],allow_unknown=True):
                continue
            candidate_method = candidate.get("discovery_method") or method
            if not _valid_store_url(candidate.get("url"), store["key"]):
                continue
            title_skus = {value.upper() for value in re.findall(
                r"\bW\d{8}\b", str(candidate.get("name") or candidate.get("title") or ""), re.I,
            )}
            if re.fullmatch(r'W\d{8}', identity.sku.upper()) and title_skus and identity.sku.upper() not in title_skus:
                continue
            identity_key = (candidate.get("url"), candidate.get("seller") or candidate.get("store"))
            has_price = isinstance(candidate.get("price"), (int, float)) and candidate["price"] > 0
            if identity_key in seen and (not has_price or identity_key in seen_with_price):
                continue
            seen.add(identity_key)
            if has_price:
                seen_with_price.add(identity_key)
            match = resolve_candidate(identity, candidate)
            if (match.accepted and not (identity.name and identity.brand)
                    and candidate.get('discovery_source')=='storefront_public_catalog'):
                known=db.query(KnownSku).filter_by(sku=identity.sku).first()
                if known:
                    if not known.description:known.description=candidate.get('name')
                    if not known.brand:known.brand=candidate.get('brand')
            if not match.accepted and candidate.get('_requires_pdp_verification'):
                db.commit()
                provisional = ProductSource(sku=identity.sku, store=store['key'], url=candidate['url'],
                                            seller=candidate.get('seller'))
                verified = collect_product_source(provisional, identity, None, control.request_timeout_seconds)
                confirmed = next((item for item in verified.get('items', []) if _valid_offer(identity, item, expected_store=store['key'])), None)
                if confirmed:
                    candidate = confirmed
                    candidate_method = 'search_pdp_verified'
                    match = resolve_candidate(identity, candidate)
            if not match.accepted:
                print(f"[MATCH][{store['key'].upper()}] INVALID_MATCH para {identity.sku}")
                continue
            source = upsert_product_source(db, identity, store["key"], candidate, match)
            if source:
                enqueue_seller_offer_page(db, identity, store["key"], candidate, match=match)
            if source and has_price:
                source.listing_method = candidate_method
            if source and source.id not in saved_ids and (not retry_failed or source.id not in known_source_ids):
                saved.append(source)
                saved_ids.add(source.id)
                print(
                    f"[DISCOVERY][{store['key'].upper()}] {identity.sku} via {match.method} "
                    f"({match.confidence:.2f}, {candidate_method})"
                )

    if progress is not None and progress.get('parallel_pages'):
        def save_page(items):
            try:
                save_candidates(items, "html_pages")
                db.commit()
            except BaseException:
                db.rollback()
                raise
        progress['save_page'] = save_page
    external_work = None
    if include_other_sources and control.external_discovery_fallback and getattr(control, 'precise_parallel_pages', False):
        external_work = submit_in_context(_external_workers, _external_candidates, identity, store['key'],
                                          getattr(control, 'store_keys', None))
    html_candidates, parallel_direct = _html_and_parallel_api(
        db, identity, store, control, progress, include_other_sources, catalog_products, catalog_snapshots,
    )
    save_candidates(html_candidates, "html_pages")
    db.commit()
    check_cancelled()
    if control.external_discovery_fallback:
        indexed_candidates = discover_indexed_pages(
            db, identity, store, control.request_timeout_seconds, progress=progress,
        )
        save_candidates(indexed_candidates, "indexed_search")
        db.commit()
    check_cancelled()
    public_marketplace = store["key"] == "mercado_livre"
    direct_candidates = parallel_direct if parallel_direct is not None else (
        [] if public_marketplace or not include_other_sources
        else _direct_candidates(store, identity, control.request_timeout_seconds,
                                **({'catalog_products':catalog_products} if catalog_products is not None else {}))
    )
    save_candidates(direct_candidates, "direct")
    db.commit()
    if (
        include_other_sources and not saved and not direct_candidates
        and (not public_marketplace or not known_source_ids or retry_failed)
        and store.get("direct_scrapers")
    ):
        from services.scraper_service import _run_store_scrapers

        try:
            quick_candidates = _run_store_scrapers(store, identity.sku)
        except Exception as exc:
            print(f"[FALLBACK][{store['key'].upper()}] QUICK_ERROR: {exc}")
            quick_candidates = []
        if quick_candidates:
            print(f"[FALLBACK][{store['key'].upper()}] Busca rapida acionada")
            save_candidates(quick_candidates, "quick_fallback")
    if (
        include_other_sources
        and control.external_discovery_fallback
    ):
        db.commit()
        candidates = (external_work.result() if external_work is not None else
                      _external_candidates(identity, store["key"], getattr(control, "store_keys", None)))
        save_candidates(candidates, "external_fallback")
    db.commit()
    if not saved:
        print(f"[DISCOVERY][{store['key'].upper()}] NOT_FOUND para {identity.sku}")
    return saved


def _marketplace_product_results(grouped, identity, postal_code, control):
    if not (grouped.get("shopee") or grouped.get("mercado_livre")):
        return {}
    from services.extraction_resources import effective_workers
    from services.marketplace_intervention import suspension, enabled
    from services.marketplace_session import browser_endpoint, metadata_file
    from services.shopee_public import collect_account_product

    def collect(source, collector):
        check_cancelled()
        access = suspension(source.store)
        if access:
            return {"status": "ACCESS_REQUIRED", "reason": access["reason"]}
        try:
            return collector(source, identity, postal_code, control.request_timeout_seconds)
        except Exception as exc:
            return {"status": "PARSER_ERROR", "reason": str(exc)}

    # Keep each account's limit. Only column snapshots cross threads.
    groups = {}
    for store in ("shopee", "mercado_livre"):
        if grouped.get(store):
            groups[store] = [SimpleNamespace(**{col.key: getattr(source, col.key, None)
                for col in ProductSource.__table__.columns}) for source in grouped[store]]
    shopee = groups.get("shopee", [])
    ml = groups.get("mercado_livre", [])
    def collect_shopee():
        from services.shopee_public import item_ids
        account = enabled("shopee") and (browser_endpoint("shopee") or metadata_file("shopee").exists())
        collector = collect_account_product if account else collect_product_source
        verified = {}
        published = {}
        results = {}
        for source in shopee:
            check_cancelled()
            url = urlparse(source.url)
            ids = item_ids(source.url)
            key = (*ids, source.seller)
            share = (all(ids) and not url.query and not url.fragment
                     and ids == (source.shop_id, source.item_id))
            if share and ids in published:
                results[source.id] = {**published[ids], '_same_observation': True}
                continue
            if share and key in verified:
                results[source.id] = {**verified[key], '_same_observation': True}
                continue
            result = collect(source, collector)
            if account:
                result = {**result, '_account_page_read': True}
            results[source.id] = result
            offers = result.get('items') or ([result['item']] if result.get('item') else [])
            if not share or result.get('status') != 'OK' or len(offers) != 1:
                continue
            offer = offers[0]
            actual_url = urlparse(offer.get('url') or '')
            if item_ids(offer.get('url')) != ids or actual_url.query or actual_url.fragment:
                continue
            if offer.get('is_cached') or offer.get('_access_required') or offer.get('_logistics_error'):
                continue
            if postal_code and offer_available(offer) and (
                    offer.get('destination_zip') != postal_code or offer.get('shipping_cost') is None
                    or offer.get('delivery_max_days') is None):
                continue
            if getattr(control, 'precise_parallel_pages', False) and offer.get('_published_shop_id') == ids[0]:
                published[ids] = result
            if source.seller and (offer.get('seller') or offer.get('store')) == source.seller:
                verified[key] = result
        return results

    def collect_ml():
        by_url = defaultdict(list)
        for source in ml:
            by_url[source.url].append(source)
        def collect_url(entries):
            if len(entries) == 1 or not getattr(control, 'precise_parallel_pages', False):
                return {source.id: collect(source, collect_product_source) for source in entries}
            from crawlers.mercado_livre_public import collect_public_product
            from services.mercado_livre_browser import fetch_public_html
            page = None
            published = None
            def read(source, identity, cep, timeout):
                nonlocal page, published
                if published is not None:
                    return {**published, '_same_observation': True}
                response = page if page is not None else fetch_public_html(source.url, timeout)
                if response.get('status') == 'OK' and response.get('html'):
                    page = response
                result = collect_public_product(source, identity, cep, timeout, public_page=response)
                offers = result.get('items') or []
                if page is not None and result.get('status') == 'OK' and len(offers) == 1:
                    item = offers[0]
                    # Nordic publishes the actual listing and seller, independently of
                    # the legacy source alias. Only reuse a confirmed destination.
                    if (item.get('discovery_source') == 'mercado_livre_nordic'
                            and item.get('seller') and item.get('item_id')
                            and not item.get('is_cached') and not item.get('_logistics_error')
                            and (not cep or not offer_available(item) or
                                 (item.get('destination_zip') == cep and item.get('shipping_cost') is not None
                                  and item.get('delivery_max_days') is not None))):
                        published = result
                return result
            return {source.id: collect(source, read) for source in entries}
        with ThreadPoolExecutor(max_workers=max(1, min(len(ml), control.concurrent_requests_per_domain))) as pool:
            groups = by_url.values() if getattr(control, 'precise_parallel_pages', False) else ([source] for source in ml)
            jobs = [submit_in_context(pool, collect_url, entries) for entries in groups]
            return {key: result for job in as_completed(jobs) for key, result in job.result().items()}

    if not ml:
        return collect_shopee()
    if not shopee:
        return collect_ml()
    if effective_workers("quote_workers") < 2:
        return {**collect_shopee(), **collect_ml()}
    with ThreadPoolExecutor(max_workers=1) as pool:
        shopee_work = submit_in_context(pool, collect_shopee)
        results = collect_ml()
        results.update(shopee_work.result())
    return results


def _collect_sources(db, identity, sources, postal_code, control, progress=None, catalog_snapshots=None):
    check_cancelled()
    from services.marketplace_intervention import suspension as pending,defer_access
    from services.marketplace_intervention import access_read_batch
    with access_read_batch():
        sources=[source for source in sources if not pending(source.store) and seller_matches(getattr(control,'sellers',{}),source,source.store,allow_unknown=True)]
    if not sources:
        return [], set()
    grouped = defaultdict(list)
    for source in sources:
        grouped[source.store].append(source)
    collected = []
    logistics_indices = []
    successful_stores = set()
    from urllib.parse import parse_qs, urlsplit
    native_sources = [source for source in sources if source.store in {'electrolux','midea','brastemp','consul'} and 'idsku' in parse_qs(urlsplit(source.url).query)]
    native_ids = {source.id for source in native_sources}
    magalu_sources=[source for source in sources if source.store=='magalu' and urlsplit(source.url).hostname=='www.magazinevoce.com.br']
    magalu_ids = {source.id for source in magalu_sources}
    native_ids.update(magalu_ids)
    http_sources = [source for source in sources if source.store not in {"mercado_livre", "shopee"} and source.id not in native_ids]
    snapshots = catalog_snapshots if catalog_snapshots is not None else {}

    def collect_http():
        if not http_sources:
            return {}
        try:
            return collect_sources_with_scrapy(
                http_sources, identity, control.concurrent_requests_per_domain,
                control.request_timeout_seconds,
            )
        except Exception as exc:
            return {source.id: {"status": "PARSER_ERROR", "reason": str(exc)} for source in http_sources}

    @cached({}, condition=Condition(RLock()))
    def prepare_catalog(store_key):
        from services.vtex_public import catalog, index_catalog_offers

        products = snapshots.get(store_key)
        if store_key not in snapshots:
            try:
                products = catalog(store_key, identity.sku, control.request_timeout_seconds,
                                   **({'supplemental_api': True} if store_key == 'midea' and getattr(control, 'api_with_scraping', True) else {}))
            except Exception as exc:
                products = exc
        snapshots[store_key] = products
        if isinstance(products, Exception):
            return products
        try:
            return index_catalog_offers(store_key, identity.sku, products, identity=identity)
        except Exception as exc:
            return exc

    def collect_native():
        from services.vtex_public import collect_source
        from services.magalu_public_shipping import collect_source as collect_magalu_source
        from services.extraction_resources import fair_map

        def collect_one(source):
            try:
                if source.id in magalu_ids:
                    return collect_magalu_source(source, identity, postal_code, control.request_timeout_seconds)
                # Reuse the in-flight catalog for this store. A slow catalog
                # never delays another store's product or delivery requests.
                index = prepare_catalog(source.store)
                if isinstance(index, Exception):
                    raise index
                return collect_source(source, identity, postal_code, control.request_timeout_seconds, offer_index=index)
            except Exception as exc:
                return {"status": "PARSER_ERROR", "reason": str(exc)}

        return {source.id: result for source, result in fair_map(
            collect_one, [*native_sources, *magalu_sources], key=lambda source: source.store,
        )}

    product_jobs = {}
    if getattr(control, 'api_with_scraping', True):
        for source in grouped.get('mg_parts', []):
            handle = mg_parts_public.product_handle(source.url)
            if handle and handle not in product_jobs:
                product_jobs[handle] = mg_parts_public.optional_lookup(mg_parts_public.read_product, handle)

    if http_sources and (native_sources or magalu_sources):
        # Scrapy and native storefront requests share the same global budget.
        # Network workers return plain data. The calling thread owns ORM writes.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="precise-scrapy") as executor:
            http_work = submit_in_context(executor, collect_http)
            http_results = collect_native()
            http_results.update(http_work.result())
    elif native_sources or magalu_sources:
        http_results = collect_native()
    else:
        http_results = collect_http()
    api_products = mg_parts_public.ready_results(product_jobs)
    api_offers = {}
    for source in grouped.get('mg_parts', []):
        if not api_products or (source.seller or 'MG Parts').strip().casefold() != 'mg parts':
            continue
        product = api_products.get(mg_parts_public.product_handle(source.url))
        offer = mg_parts_public.verified_offer(product, source.url, identity)
        if offer and seller_matches(getattr(control, 'sellers', {}), offer['items'][0], 'mg_parts'):
            api_offers[source.id] = offer
            if not postal_code or not offer_available(offer['items'][0]):
                http_results[source.id] = mg_parts_public.supplement(http_results.get(source.id), offer)
    from services.vtex_public import HOSTS, published_catalog_listing
    native_results = {
        item['url']: item for source in native_sources for item in (http_results.get(source.id) or {}).get('items', [])
        if item.get('_vtex_store') and item.get('url')
    }
    seen_catalog_offers = set()
    browser_checked=set()
    marketplace_results = _marketplace_product_results(grouped, identity, postal_code, control)
    for store_key, store_sources in grouped.items():
        check_cancelled()
        catalog_aliases = set()
        selected = store_sources
        results = marketplace_results if store_key in {"mercado_livre", "shopee"} else http_results

        browser_sources = [source for source in selected if (
            not pending(store_key)
            and
            getattr(control, "playwright_product_fallback", False)
            and browser_available(source.url)
            and (results.get(source.id) or {}).get("status") in {"BLOCKED", "TIMEOUT", "PARSER_ERROR"}
            # The generic Playwright fallback for Shopee calls the same
            # account-page collector. Avoid a second identical navigation.
            and not (
                (results.get(source.id) or {}).get('_account_page_read')
                and (not postal_code or getattr(control, 'playwright_shipping_fallback', False))
            )
            and not (results.get(source.id) or {}).get("_retry_after")
        )]
        if browser_sources:
            if progress:
                progress(f"{identity.sku}: abrindo {store_key} no navegador para recuperar paginas")
            first = browser_sources[0]
            http_status = (results.get(first.id) or {}).get("status")
            browser_result = collect_product_with_playwright(
                first, identity, postal_code, control.request_timeout_seconds,
                include_shipping=bool(getattr(control, "playwright_shipping_fallback", False)),
            )
            browser_checked.add(first.id)
            if store_key in {'mercado_livre','shopee'} or browser_result.get("status") != "BROWSER_ERROR":
                results[first.id] = browser_result
            browser_status = browser_result.get("status")
            failed_block_recovery = http_status == "BLOCKED" and browser_status not in {"OK", "OUT_OF_STOCK"}
            if store_key != 'mercado_livre':
                record_browser_result(first.url, browser_status)
            if (
                browser_status not in {"BLOCKED", "BROWSER_ERROR", "LOGIN_REQUIRED", "ACCESS_REQUIRED",
                                       "BROWSER_BUSY", "LOGIN_PENDING", "RETRY_LATER"} and not failed_block_recovery
                or store_key == 'mercado_livre' and browser_status == 'BLOCKED' and browser_available(first.url)
            ):
                # Product recovery on Shopee shares one interactive account tab.
                # A second worker otherwise waits for that same tab, returns
                # BROWSER_BUSY, and defers an otherwise healthy queue.
                workers = 1 if store_key == 'shopee' else min(2, control.concurrent_requests_per_domain)
                with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                    futures = {submit_in_context(executor,
                        collect_product_with_playwright, source, identity,
                        postal_code, control.request_timeout_seconds,
                        include_shipping=bool(getattr(control, "playwright_shipping_fallback", False)),
                    ): source for source in browser_sources[1:]}
                    for future in as_completed(futures):
                        source = futures[future]
                        try:
                            recovered = future.result()
                            browser_checked.add(source.id)
                            if store_key in {'mercado_livre','shopee'} or recovered.get("status") != "BROWSER_ERROR":
                                results[source.id] = recovered
                        except Exception as exc:
                            print(f"[FALLBACK][{store_key.upper()}] BROWSER_ERROR: {exc}")

        for source in selected:
            check_cancelled()
            result = results.get(source.id) or {
                "status": "PARSER_ERROR", "reason": "Coletor nao retornou esta fonte",
            }
            if source.id in api_offers:
                result = mg_parts_public.supplement(result, api_offers[source.id])
            status = result.get("status") or "PARSER_ERROR"
            if store_key in {'mercado_livre','shopee'} and status in {'BLOCKED','LOGIN_REQUIRED','ACCESS_REQUIRED'} and source.id in browser_checked:
                from services.marketplace_intervention import require_access
                require_access(store_key,identity.sku,result.get('reason'),source.url)
            elif status in {'BROWSER_BUSY','BROWSER_ERROR','TIMEOUT','RETRY_LATER','LOGIN_PENDING'}:
                defer_access(store_key,identity.sku,result.get('reason'))
            if status == "OK":
                items = result.get("items") or [result["item"]]
                offer_urls = Counter(offer.get("url") for offer in items)
                rejected = 0
                valid_items = 0
                for item in items:
                    if not seller_matches(getattr(control,'sellers',{}),item,store_key):
                        continue
                    single_offer_url = offer_urls[item.get('url')] == 1
                    # Manufacturer PDPs sometimes omit the channel in their
                    # generated URL. Quoting with the default channel can
                    # create a duplicate listing with another price or SLA.
                    if store_key in HOSTS and store_key in snapshots and not item.get('_vtex_store'):
                        index = prepare_catalog(store_key)
                        published = published_catalog_listing(item, index) if isinstance(index, dict) else None
                        if published:
                            catalog_aliases.add((canonical_source_url(item['url']), item.get('seller') or item.get('store')))
                            from services.structured_products import LOGISTICS_FIELDS
                            item = {key: value for key, value in item.items() if key not in LOGISTICS_FIELDS
                                    and key not in {'_page_context', '_logistics_attempted_zip', '_http_logistics_attempted_zip'}}
                            item.update(native_results.get(published['url'], published))
                    seller_match = resolve_candidate(identity, item)
                    if not _valid_offer(identity, item, seller_match, expected_store=store_key):
                        rejected += 1
                        print(f"[COLLECTION][{store_key.upper()}] Oferta de vendedor invalida")
                        continue
                    valid_items += 1
                    successful_stores.add(store_key)
                    seller_source = upsert_product_source(db, identity, store_key, item, seller_match)
                    if seller_source and seller_source.id != source.id:
                        mark_source_result(seller_source, 'OK')
                        seller_source.listing_method = "pdp_offers"
                    if result.get('_same_observation'):
                        continue
                    if item.get('_vtex_store'):
                        if item['url'] in seen_catalog_offers:
                            continue
                        seen_catalog_offers.add(item['url'])
                    if (
                        postal_code and store_key != "mercado_livre" and single_offer_url
                        and offer_available(item) and item.get("_logistics_attempted_zip") != postal_code
                        and not (item.get("destination_zip") == postal_code and item.get("shipping_cost") is not None and item.get("delivery_max_days") is not None)
                    ):
                        logistics_indices.append(len(collected))
                    collected.append(item)
                if rejected and not valid_items:
                    mark_source_result(source, "PARSER_ERROR", "Nenhuma oferta retornada passou na validação.")
                    continue
                mark_source_result(source, status, result.get("reason"))
                source.match_confidence = result["match"].confidence
                source.match_method = result["match"].method
                if result.get('seller_coverage_limited'):
                    source.validation_status = 'partial'
                    source.failure_reason = (
                        f"Pagina anuncia {result.get('declared_seller_offers')} ofertas; "
                        f"{len(items)} ofertas individuais publicas foram lidas. "
                        "A abertura de mais opcoes pode exigir login no Mercado Livre."
                    )
            else:
                mark_source_result(source, status, result.get("reason"))
                candidate = result.get('candidate')
                if store_key == 'shopee' and candidate and resolve_candidate(identity, candidate).accepted:
                    # Public metadata can confirm identity while prices remain
                    # redacted. Preserve discovery, not a fabricated price.
                    source.listing_name = candidate.get('name') or source.listing_name
                    source.shop_id = candidate.get('shop_id') or source.shop_id
                    source.item_id = candidate.get('item_id') or source.item_id
                # A page-level stockout without an identifiable offer cannot
                # overwrite historical prices or establish stock for another seller.
                print(
                    f"[COLLECTION][{store_key.upper()}] {status}: "
                    f"{result.get('reason') or identity.sku}"
                )
                listing_price = getattr(source, "listing_price", None)
                listing_seen_at = getattr(source, "listing_seen_at", None)
                if (
                    status in {"BLOCKED", "TIMEOUT", "PARSER_ERROR"}
                    and seller_matches(getattr(control,'sellers',{}),source,store_key)
                    and listing_price is not None
                    and listing_seen_at is not None
                    and datetime.utcnow() - listing_seen_at <= timedelta(hours=24)
                ):
                    collected.append({
                        "name": getattr(source, "listing_name", None) or identity.name or identity.sku,
                        "sku": identity.sku,
                        "brand": source.brand or identity.brand or store_key,
                        "category": identity.name or identity.sku,
                        "source": next(
                            (store["label"] for store in TARGET_STORES if store["key"] == store_key),
                            store_key,
                        ),
                        "store": source.seller,
                        "seller": source.seller,
                        "url": source.url,
                        "price": listing_price,
                        "image_url": None,
                        "match_confidence": source.match_confidence,
                        "match_method": source.match_method,
                        "discovery_source": f"{getattr(source, 'listing_method', None) or 'search'}_listing",
                        "captured_at": listing_seen_at.isoformat(),
                        "is_cached": True,
                    })
                    print(f"[COLLECTION][{store_key.upper()}] Preco preservado da listagem para {source.seller}")
        if catalog_aliases:
            # Old installations can have price history for both URLs. Keep the
            # observations while excluding only the confirmed alias from current views.
            db.flush()
            db.query(ProductSource).filter(
                ProductSource.sku == identity.sku, ProductSource.store == store_key,
                tuple_(ProductSource.url, ProductSource.seller).in_(catalog_aliases),
            ).update({ProductSource.active: False, ProductSource.validation_status: 'consolidated',
                      ProductSource.failure_reason: 'Oferta confirmada no canal de venda publicado pelo catálogo.'},
                     synchronize_session=False)
        db.commit()
    check_cancelled()
    if logistics_indices:
        if progress:
            progress(f"{identity.sku}: cotando frete e prazo de {len(logistics_indices)} ofertas para {postal_code}")
        http_indices = [index for index in logistics_indices if collected[index].get('_http_logistics_attempted_zip') != postal_code]
        enriched = enrich_offers([collected[index] for index in http_indices], postal_code, force_refresh=True,
                                 per_domain=control.concurrent_requests_per_domain) if http_indices else []
        for index, item in zip(http_indices, enriched):
            if item.get("destination_zip") == postal_code:
                item["shipping_zip_code"] = postal_code
            collected[index] = item
        if control.playwright_shipping_fallback:
            missing = [
                index for index in logistics_indices
                if collected[index].get("shipping_cost") is None
                or collected[index].get("delivery_max_days") is None
            ]
            by_host = defaultdict(list)
            for index in missing:
                by_host[urlparse(collected[index]["url"]).netloc].append(index)
            remaining = []
            def probe_host(pair):
                host, indices = pair
                return host, indices, collect_shipping_with_playwright(
                    collected[indices[0]]["url"], postal_code, control.request_timeout_seconds)
            with ThreadPoolExecutor(max_workers=min(2, len(by_host)) or 1) as executor:
                futures = [submit_in_context(executor, probe_host, value) for value in by_host.items()]
                probes = [future.result() for future in futures]
            for host, indices, shipping in probes:
                first = indices[0]
                if shipping.get("_blocked_status") in {403, 429}:
                    print(f"[FALLBACK][{host}] Navegador bloqueado; demais paginas ficam para outra extracao")
                    continue
                if shipping.get('_unsupported_shipping'):
                    print(f"[FALLBACK][{host}] Nenhum formulario ou integracao de frete acessivel; demais URLs do host nao repetem essa tentativa neste lote")
                    continue
                collected[first] = merge_offer_details(collected[first], shipping)
                remaining.extend(indices[1:])
            def browser_shipping(index):
                item = collected[index]
                return index, collect_shipping_with_playwright(
                    item["url"], postal_code, control.request_timeout_seconds,
                )
            if remaining:
                with ThreadPoolExecutor(max_workers=min(2, len(remaining))) as executor:
                    futures = [submit_in_context(executor, browser_shipping, value) for value in remaining]
                    for future in futures:
                        index, shipping = future.result()
                        if not shipping.get("_blocked_status"):
                            collected[index] = merge_offer_details(collected[index], shipping)
    if grouped.get('mercado_livre'):
        collected = _merge_marketplace_observations(collected)
    return collected, successful_stores


def _merge_marketplace_observations(items):
    """Resolve repeated seller observations in a batch before writing history."""
    from services.shipping_selection import shipping_sort_key
    from services.structured_products import LOGISTICS_FIELDS
    from services.price_observations import FIELDS
    commercial_fields = tuple(field for field in FIELDS if field not in LOGISTICS_FIELDS and field != 'discovery_source')

    def evidence(row):
        return (row.get('discovery_source') == 'mercado_livre_nordic', str(row.get('captured_at') or ''))

    def delivery(row):
        return shipping_sort_key(row.get('shipping_cost'), row.get('delivery_max_days'))

    result = []
    positions = {}
    for item in items:
        if item.get('source') != 'Mercado Livre' or item.get('is_cached'):
            result.append(item)
            continue
        # Keep variant selectors, including URL fragments. Distinct commercial
        # observations can legitimately arrive during the same collection.
        key = (item.get('sku'), item.get('seller') or item.get('store'), item['url'], item.get('item_id'),
               tuple(str(item.get(field)) for field in commercial_fields),
               item.get('shipping_zip_code') or item.get('destination_zip'))
        if key not in positions:
            positions[key] = len(result)
            result.append(item)
            continue
        pos = positions[key]
        previous = result[pos]
        winner = max((previous, item), key=evidence)
        if offer_available(winner) and key[-1]:
            quote = min((previous, item), key=delivery)
            if quote is not winner and quote.get('shipping_cost') is not None:
                winner = {**{k:v for k,v in winner.items() if k not in LOGISTICS_FIELDS},
                          **{k:quote[k] for k in LOGISTICS_FIELDS if k in quote}}
        result[pos] = winner
    return result


def _stores_requiring_discovery(stores, successful_stores, known_stores=None, attempted_stores=None):
    known_stores = set(successful_stores if known_stores is None else known_stores)
    attempted_stores = set(
        (store["key"] for store in stores) if attempted_stores is None else attempted_stores
    )
    return [
        store for store in stores
        if store.get("scope") == "retail"
        or store["key"] not in known_stores
        or (store["key"] in attempted_stores and store["key"] not in successful_stores)
    ]


def _discovery_batch(db, sku, stores, limit=MAX_DISCOVERY_STORES_PER_RUN):
    """Rotate stores between batches so one blocked marketplace cannot monopolize a job."""
    if len(stores) <= limit:
        return stores[:limit]
    from sqlalchemy import func
    last_attempted = dict(db.query(ScrapeCursor.store, func.max(ScrapeCursor.last_attempted_at))
                          .filter(ScrapeCursor.sku == sku, ScrapeCursor.store.in_([s['key'] for s in stores]))
                          .group_by(ScrapeCursor.store).all())
    return sorted(
        stores,
        key=lambda store: (last_attempted.get(store["key"]) is not None,
                           last_attempted.get(store["key"]) or datetime.min),
    )[:limit]


def _discovery_attempted_since(cursors, started_at):
    return {
        cursor.store for cursor in cursors
        if cursor.last_checked_at and (started_at is None or cursor.last_checked_at >= started_at)
    }


def run_precise_extraction(
    sku, db, postal_code=None, scope="all", rediscover=False,
    collection_after=None, resume=False, progress=None, api_with_scraping=None, stores=None,
    catalog_snapshots=None, sellers=None, compact_partial=False,
):
    from services.scraper_service import _cached_sku_observations, _save_result, build_summary_from_cached_results
    from routes.products import _serialize_results

    check_cancelled()
    postal_code = normalize_postal_code(postal_code)
    catalog_snapshots = dict(catalog_snapshots or {})
    execution_started = datetime.utcnow()
    identity, products = _identity(db, sku)
    product_names = {product.id: product.name for product in products}
    from types import SimpleNamespace
    stored_control = get_control(db)
    control = SimpleNamespace(**{field: getattr(stored_control, field, default) for field, default in {
        'request_timeout_seconds': 15, 'concurrent_requests_per_domain': 2,
        'external_discovery_fallback': True, 'playwright_product_fallback': True,
        'playwright_shipping_fallback': True, 'api_with_scraping': True,
        'discovery_stores_per_round': 3, 'precise_parallel_pages': False,
    }.items()})
    if api_with_scraping is not None:
        control.api_with_scraping = api_with_scraping
    control.sellers = sellers or {}
    selected_stores = [
        store for store in TARGET_STORES
        if (scope == "all" or store.get("scope") == scope) and (not stores or store['key'] in stores)
    ]
    from services.marketplace_intervention import access_read_batch, waiting_stores, suspension as pending
    requested_keys={store['key'] for store in selected_stores}
    selected_stores=[store for store in selected_stores if not pending(store['key'])]
    selected_keys = {store["key"] for store in selected_stores}
    _bootstrap_existing_sources(db, identity, products, selected_keys)
    from services.scrape_pagination import retire_redundant_seller_pages, OPERATIONAL_KINDS
    retire_redundant_seller_pages(db, sku)
    if rediscover:
        db.query(ProductSource).filter(
            ProductSource.sku == sku,
            ProductSource.store.in_(selected_keys),
        ).update({ProductSource.active: False}, synchronize_session=False)
        db.query(ScrapeCursor).filter(
            ScrapeCursor.sku == sku,
            ScrapeCursor.store.in_(selected_keys), ScrapeCursor.kind.in_(OPERATIONAL_KINDS),
        ).update(
            {
                ScrapeCursor.completed: True,
                ScrapeCursor.updated_at: datetime.min,
                ScrapeCursor.last_status: None,
                ScrapeCursor.failure_reason: None,
                ScrapeCursor.last_attempted_at: None,
                ScrapeCursor.last_checked_at: None,
                ScrapeCursor.browser_attempted_at: None,
                ScrapeCursor.browser_attempted_url: None,
                ScrapeCursor.visited_urls: "[]",
            },
            synchronize_session=False,
        )
        db.commit()

    if not resume:
        for cursor in db.query(ScrapeCursor).filter(
            ScrapeCursor.sku == sku, ScrapeCursor.store.in_(selected_keys), ScrapeCursor.kind.in_(OPERATIONAL_KINDS),
            ScrapeCursor.completed.is_(True),
        ).all():
            if cursor.store == 'shopee' and cursor.kind == 'seller_offers':
                continue
            cursor.completed = False
            cursor.next_url = cursor.initial_url or cursor.next_url
            cursor.visited_urls = "[]"
        db.commit()

    current_terms = tuple(dict.fromkeys((identity.sku, *identity.search_terms)))[:3]
    obsolete_searches = db.query(ScrapeCursor).filter(
        ScrapeCursor.sku == sku, ScrapeCursor.store.in_(selected_keys),
        ScrapeCursor.kind == "search", ScrapeCursor.key.notin_(current_terms), ScrapeCursor.completed.is_not(True),
    )
    for cursor in obsolete_searches:
        cursor.completed = True
    db.commit()

    known_sources = active_sources(db, sku, selected_keys) if selected_keys else []
    known_sources = [source for source in known_sources if seller_matches(sellers,source,source.store,allow_unknown=True)]
    invalid_sources = []
    for source in known_sources:
        if not _valid_store_url(source.url, source.store):
            invalid_sources.append((source, "URL fora das páginas de produto da loja"))
            continue
        title = getattr(source, "listing_name", None) or product_names.get(getattr(source, "product_id", None))
        if title:
            match = (_registered_title_match(identity, title, source.url) if control.precise_parallel_pages
                     else resolve_candidate(identity, {"name": title, "url": source.url}))
            if not match.accepted and match.reason in {
                BUNDLE_MISMATCH,
                "Quantidade do kit diferente da unidade pesquisada",
                "Componente anunciado diferente da peca pesquisada",
            }:
                invalid_sources.append((source, match.reason))
    if invalid_sources:
        for source, reason in invalid_sources:
            mark_source_result(source, "INVALID_MATCH", reason)
    known_sources = [source for source in known_sources if getattr(source, "active", True)]
    # A commit expires the ORM rows. Snapshot the planning keys while loaded;
    # reading source.store again after collection cost one SELECT per source
    # on every resume, even for hundreds of already-checked listings.
    known_ids_by_store = defaultdict(set)
    for source in known_sources:
        known_ids_by_store[source.store].add(source.id)
    known_source_ids = set().union(*known_ids_by_store.values())
    now = datetime.utcnow()
    with access_read_batch():
        eligible_sources = [source for source in known_sources if _source_due(source, collection_after, now)]
    per_store = MAX_COLLECTION_PER_STORE
    if control.precise_parallel_pages and eligible_sources:
        # Keep capacity for newly discovered offers. A lone busy store may use
        # idle positions without depriving another store of its first pass.
        per_store = max(per_store, (MAX_COLLECTION_PER_RUN * 3 // 4) // len({s.store for s in eligible_sources}))
    known_batch = _source_batch(eligible_sources, per_store=per_store)
    if control.precise_parallel_pages:
        # Keep the fair base allocation. Fill unused positions with aliases for
        # a public page already in this batch; every seller still gets validated.
        urls = {(source.store, source.url) for source in known_batch if source.store in {'mercado_livre', 'shopee'}}
        ids = {source.id for source in known_batch}
        if urls and len(ids) < MAX_COLLECTION_PER_RUN:
            aliases = (source for source in eligible_sources if (source.store, source.url) in urls and source.id not in ids)
            known_batch.extend(islice(aliases, MAX_COLLECTION_PER_RUN - len(ids)))
    attempted_stores = {source.store for source in known_batch}
    if invalid_sources:
        db.commit()
    if progress:
        progress(f"{sku}: coletando {len(known_batch)} paginas de produto conhecidas")
    processed_count = fresh_count = reused_count = 0

    def checkpoint(items):
        nonlocal processed_count, fresh_count, reused_count
        if not items:
            return
        # Discovery only fills missing descriptions and brands. For previously
        # identified parts we can validate against the immutable run snapshot.
        confirmed_identity = identity
        if not (identity.name and identity.brand):
            known = db.query(KnownSku).filter_by(sku=sku).one()
            confirmed_identity = identity_from_models(known, ())
        valid = []
        for item in items:
            check_cancelled()
            if not seller_matches(sellers, item):
                continue
            if not _valid_offer(confirmed_identity, item):
                print(f"[COLLECTION][VALIDATION] Oferta rejeitada para {sku}")
                continue
            item['sku'] = confirmed_identity.sku
            if item.get('source') in {'Mercado Livre', 'Shopee'} and not item.get('is_cached'):
                item['_observation_run_start'] = collection_after or execution_started
            item['destination_zip'] = item.pop('shipping_zip_code', None) or item.get('destination_zip')
            valid.append(item)
        db.commit()
        if valid:
            changed, fresh, reused = _persist_observations(db, valid, _save_result)
            processed_count += changed
            fresh_count += fresh
            reused_count += reused

    control.store_keys = tuple(sorted(selected_keys))
    bind = db.get_bind()
    shared_db = str(bind.url) not in {"sqlite://", "sqlite:///:memory:"}
    worker_sessions = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
    def discover_one(store, session, store_progress, retry_failed, include_other_sources):
        key = store['key']
        return _discover_store(session, identity, store, control, known_source_ids=known_ids_by_store.get(key, set()),
            retry_failed=retry_failed, progress=store_progress, include_other_sources=include_other_sources,
            **({'catalog_products':catalog_snapshots[key]} if key in catalog_snapshots else {}),
            **({'catalog_snapshots':catalog_snapshots} if key in {'consul','brastemp','midea','electrolux'} else {}))

    def discover_worker(store, retry_failed, include_other_sources):
        with _discovery_connection(bind), worker_sessions() as session:
            found = discover_one(store, session, {"collection_after": collection_after}, retry_failed, include_other_sources)
            return [source.id for source in found]

    early_stores = []
    discovery_width = control.discovery_stores_per_round
    if control.precise_parallel_pages:
        from services.extraction_resources import effective_workers
        discovery_width = max(1, min(4, effective_workers('quote_workers')))
        if shared_db and known_batch and identity.name and identity.brand and discovery_width > 1 and not resume:
            missing = selected_keys - known_ids_by_store.keys()
            if missing:
                # A store with neither links nor cursors must run discovery
                # regardless of how other stores' known PDPs turn out.
                existing = db.query(ScrapeCursor.store).filter(ScrapeCursor.sku == sku,
                    ScrapeCursor.store.in_(missing), ScrapeCursor.kind.in_(OPERATIONAL_KINDS)).distinct()
                missing.difference_update(row.store for row in existing)
                early_stores = [store for store in selected_stores if store['key'] in missing][:discovery_width - 1]

    early_ids, early_done = set(), set()
    with ExitStack() as stack:
        early_work = {}
        if early_stores:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(early_stores)))
            early_work = {submit_in_context(pool, discover_worker, store, False, True): store for store in early_stores}
        collected, successful_stores = _collect_sources(db, identity, known_batch, postal_code, control, progress,
                                                       catalog_snapshots=catalog_snapshots)
        if identity.name and identity.brand:
            checkpoint(collected)
            collected = []
        for future in as_completed(early_work):
            key = early_work[future]['key']
            try:
                early_ids.update(future.result())
                early_done.add(key)
            except Exception as exc:
                print(f"[DISCOVERY][{key.upper()}] PARSER_ERROR: {exc}")
    cursors = db.query(ScrapeCursor).filter(
        ScrapeCursor.sku == sku,
        ScrapeCursor.store.in_(selected_keys), ScrapeCursor.kind.in_(OPERATIONAL_KINDS),
    ).all()
    cursor_work_stores = {
        cursor.store for cursor in cursors
        if not cursor.completed and (
            cursor.last_attempted_at is None
            or cursor.last_status in {"OK", "OK_BROWSER"}
            or browser_retry_due(cursor)
        )
    }
    stores_to_discover = _stores_requiring_discovery(
        selected_stores, successful_stores,
        known_stores=set(known_ids_by_store),
        attempted_stores=attempted_stores,
    )
    if collection_after:
        from services.scrape_pagination import REFRESH_AFTER
        # A successful known PDP says nothing about newly listed sellers. Run
        # normal discovery when a store has never been searched or its exact
        # search expired. A fresh complete cursor retains its existing cadence.
        exact_searches = {c.store: c for c in cursors if c.kind == 'search' and c.key == sku}
        cursor_work_stores.update(store for store in successful_stores
            if store not in exact_searches or (exact_searches[store].completed
                and (exact_searches[store].updated_at or datetime.min) < now - REFRESH_AFTER))
    stores_to_discover = [
        store for store in selected_stores
        if store['key'] not in early_done and not pending(store['key'])
        and (store in stores_to_discover or store["key"] in cursor_work_stores)
    ]

    new_sources = db.query(ProductSource).filter(ProductSource.id.in_(early_ids)).all() if early_ids else []
    discovery_progress = {"collection_after": collection_after}
    attempted_discovery_stores = _discovery_attempted_since(cursors, collection_after)
    if collection_after:
        attempted_this_job = {
            cursor.store for cursor in cursors
            if cursor.last_checked_at and cursor.last_checked_at >= collection_after
            and (cursor.kind != "search" or cursor.key in current_terms)
        }
        stores_to_discover = [
            store for store in stores_to_discover
            if store["key"] not in attempted_this_job or store["key"] in cursor_work_stores
        ]
    discovery_stores = _discovery_batch(db, sku, stores_to_discover, limit=discovery_width-len(early_done))
    pending_stores = len(stores_to_discover) - len(discovery_stores)
    def discovery_flags(store):
        key = store["key"]
        return key in attempted_stores and key not in successful_stores, not resume or key not in attempted_discovery_stores
    # In-memory SQLite fixtures share one connection; production uses isolated
    # sessions and short transactions, never one ORM session across threads.
    parallel_discovery = len(discovery_stores) > 1 and shared_db
    remaining = MAX_COLLECTION_PER_RUN - len(known_batch)
    stream_limit = MAX_COLLECTION_PER_STORE
    if control.precise_parallel_pages and discovery_stores:
        stream_limit = min(stream_limit, remaining // len(discovery_stores))
    stream_stores = (parallel_discovery and identity.name and identity.brand and
                     stream_limit > 0 and remaining >= len(discovery_stores) * stream_limit)
    if parallel_discovery:
        db.commit()
        if progress:
            progress(f"{sku}: buscando lojistas em " + ", ".join(store['label'] for store in discovery_stores))
        found_ids = set()
        with ThreadPoolExecutor(max_workers=min(discovery_width, len(discovery_stores))) as executor:
            futures = {submit_in_context(executor, discover_worker, store, *discovery_flags(store)): store for store in discovery_stores}
            for future in as_completed(futures):
                try:
                    ids = set(future.result()) - known_source_ids
                except Exception as exc:
                    print(f"[DISCOVERY][{futures[future]['key'].upper()}] PARSER_ERROR: {exc}")
                    continue
                if ids and stream_stores and any(not task.done() for task in futures):
                    # Capacity covers every store's entire allowance. Completion
                    # order therefore cannot consume another store's turn.
                    batch = db.query(ProductSource).filter(ProductSource.id.in_(ids)).order_by(ProductSource.id).limit(stream_limit).all()
                    found_ids.update(ids - {source.id for source in batch})
                    batch_items, _ = _collect_sources(db, identity, batch, postal_code, control, progress,
                                                      catalog_snapshots=catalog_snapshots)
                    checkpoint(batch_items)
                    remaining -= len(batch)
                else:
                    found_ids.update(ids)
        db.expire_all()
        if found_ids:
            new_sources.extend(db.query(ProductSource).filter(ProductSource.id.in_(found_ids)).all())
    for store in ([] if parallel_discovery else discovery_stores):
        if progress:
            progress(f"{sku}: buscando lojistas em {store['label']}")
        try:
            new_sources.extend(discover_one(store, db, discovery_progress, *discovery_flags(store)))
        except Exception as exc:
            db.rollback()
            print(f"[DISCOVERY][{store['key'].upper()}] PARSER_ERROR: {exc}")
    new_sources = [source for source in new_sources if source.id not in known_source_ids]
    if new_sources and remaining:
        if progress:
            progress(f"{sku}: conferindo {min(len(new_sources), remaining)} novas ofertas")
        new_items, _ = _collect_sources(
            db, identity, _source_batch(new_sources, limit=remaining), postal_code, control, progress,
            catalog_snapshots=catalog_snapshots,
        )
        collected.extend(new_items)

    checkpoint(collected)
    db.commit()
    if progress:
        progress(f"{sku}: consolidando {fresh_count} ofertas verificadas")
    summary = {}
    summary["processed_count"] = processed_count
    summary["fresh_count"] = fresh_count
    summary["reused_listing_count"] = reused_count
    summary["mode"] = "precise"
    # Access can be released while other stores are running. Stores skipped at
    # the start still need a resume pass even if their global wait is now clear.
    summary['waiting_marketplaces']=sorted((requested_keys-selected_keys)|set(waiting_stores(requested_keys)))
    final_cursors, active_after = coverage_rows(db, sku, selected_stores, sellers)
    summary["coverage_by_store"] = summarize_store_coverage(selected_stores, final_cursors, active_after)
    summary["failed_sources"] = sum(row["failed_sources"] for row in summary["coverage_by_store"])
    summary['limited_sources'] = sum(row.get('limited_sources', 0) for row in summary['coverage_by_store'])
    summary["failed_sources_without_price"] = sum(
        row["failed_sources_without_price"] for row in summary["coverage_by_store"]
    )
    summary["source_count"] = len(active_after)
    if collection_after:
        now = datetime.utcnow()
        with access_read_batch():
            pending_sources = sum(_source_due(source, collection_after, now) for source in active_after)
        pending_pages = sum(cursor.completed is False for cursor in final_cursors)
        summary["pending_sources"] = pending_sources
        pending_stores=sum(not pending(store['key']) for store in stores_to_discover if store not in discovery_stores)
        summary["pending_stores"] = pending_stores
        summary["pending_pages"] = pending_pages
        pending_browser = sum(store["browser_pending"] for store in summary["coverage_by_store"])
        pending_unattempted = sum(store["unattempted_pages"] for store in summary["coverage_by_store"])
        summary["pending_browser"] = pending_browser
        summary["pending_unattempted_pages"] = pending_unattempted
        actionable_pages = sum(
            not cursor.completed and not pending(cursor.store) and (
                cursor.last_attempted_at is None or cursor.last_status in {"OK", "OK_BROWSER"}
                or browser_retry_due(cursor)
            )
            for cursor in final_cursors
        )
        summary["pending_actionable_pages"] = actionable_pages
        summary["more_work"] = bool(
            pending_sources or pending_stores or actionable_pages
        )
    if compact_partial and summary.get("more_work"):
        # Offer/price observations were committed above. The queue only needs
        # the checkpoint until this phase can produce its full, scoped report.
        summary["checkpoint_only"] = True
        return summary
    scoped_rows = _cached_sku_observations(db, sku, preferred_zip=postal_code, store_keys=selected_keys)
    cached = _serialize_results(list(scoped_rows), db, fresh_after=collection_after or execution_started)
    if sellers:
        cached = [item for item in cached if seller_matches(sellers, item)]
    if postal_code:
        from services.quick_extraction import scope_cached_results
        cached = scope_cached_results(cached, postal_code)
    summary = {**build_summary_from_cached_results(cached, sku), **summary}
    return summary
