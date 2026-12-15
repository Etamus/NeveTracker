"""Speed-first collection: concurrent first pages, no PDP/browser retry cascade."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from threading import BoundedSemaphore, Event
from time import monotonic
from types import SimpleNamespace

from services.extraction_resources import (
    ExtractionCancelled, check_cancelled, remaining_request_time, request_deadline,
    request_slot, settings, submit_in_context,
)
from services.store_registry import TARGET_STORES


_workers = ThreadPoolExecutor(max_workers=32, thread_name_prefix='quick-store')
_capacity = BoundedSemaphore(64)


class UnreadableListing(ValueError):
    """The storefront answered, but its search page contained no readable cards."""


def first_page(store, sku, *, identity=None):
    timeout = min(settings()["quick_timeout_seconds"], remaining_request_time() or float('inf'))
    from services.marketplace_intervention import suspension
    access = suspension(store['key'])
    if access:
        raise ValueError(access.get('reason') or 'A loja está aguardando verificação de acesso.')
    from services.vtex_public import HOSTS, catalog, catalog_offers
    if store['key'] in HOSTS:
        return catalog_offers(store['key'], sku, catalog(store['key'], sku, timeout, first_page_only=True), identity=identity)
    from crawlers.paged_discovery import fetch_search_page, search_url
    diagnostics = {}
    values, _, _ = fetch_search_page(store['key'], search_url(store['key'], sku),
                                     timeout=timeout, use_browser=False, diagnostics=diagnostics)
    if not values and diagnostics.get('status') not in (None, 'OK'):
        if diagnostics.get('status') == 'PARSER_ERROR' and diagnostics.get('reason') == 'Busca sem cards nem mensagem de resultado vazio':
            raise UnreadableListing(diagnostics['reason'])
        raise ValueError(diagnostics.get('reason') or diagnostics['status'])
    return values


def _completed_stores(futures, deadline, enough_stores=None):
    pending = set(futures)
    quiet_deadline = deadline
    try:
        while pending:
            check_cancelled()
            remaining = min(deadline, quiet_deadline) - monotonic()
            if remaining <= 0:
                break
            completed, pending = wait(pending, timeout=min(.1, remaining), return_when=FIRST_COMPLETED)
            for future in completed:
                yield futures[future], future
            if completed and enough_stores and enough_stores() and len(pending) * 3 <= len(futures):
                # Most stores have answered and independent stores supplied real
                # offers. Give the tail a short grace period after each arrival.
                quiet_deadline = min(deadline, monotonic() + .4)
        for future in pending:
            # A store may finish on time while the caller persists a previous
            # result. The caller checks its completion timestamp before saving.
            yield futures[future], future if future.done() and not future.cancelled() else None
    finally:
        for future in pending:
            future.cancel()


def _scope_shipping(item, requested_zip):
    from services.offer_enrichment import normalize_postal_code
    from services.structured_products import LOGISTICS_FIELDS
    quoted_zip = item.get('destination_zip')
    if requested_zip and quoted_zip and normalize_postal_code(str(quoted_zip)) == requested_zip:
        return item if quoted_zip == requested_zip else {**item, 'destination_zip': requested_zip}
    return {key: value for key, value in item.items() if key not in LOGISTICS_FIELDS}


def scope_cached_results(items, postal_code):
    """For each seller listing, prefer the cached quote for the requested CEP."""
    from services.offer_enrichment import normalize_postal_code
    requested = normalize_postal_code(postal_code) if postal_code else None
    ranked = {}
    for item in items:
        scoped = _scope_shipping(item, requested)
        key = (item.get('id'), item.get('url'), item.get('source'), item.get('store'))
        local_price = not requested or bool(scoped.get('destination_zip')) or not item.get('destination_zip')
        rank = (local_price, item.get('last_update') or datetime.min)
        if key not in ranked or rank > ranked[key][0]:
            ranked[key] = (rank, scoped)
    return [value for _, value in ranked.values()]


def run_quick_extraction(sku, db, postal_code=None, scope='all', stores=None, catalog_snapshots=None, sellers=None, listing_snapshots=None, *, persist=True):
    from crawlers.paged_discovery import valid_product_url
    from services.seller_selection import seller_matches
    from services.observation_writer import persist_observations
    from services.scraper_service import (
        _normalize_result, _save_result, _cached_sku_observations, _offer_identity, build_summary_from_cached_results,
    )
    from services.offer_enrichment import normalize_postal_code
    from routes.products import _serialize_results
    from services.vtex_public import catalog_offers
    selected = [store for store in TARGET_STORES
                if (scope == 'all' or store.get('scope') == scope) and (not stores or store['key'] in stores)]
    keys = {store['key'] for store in selected}
    # Dufrio's search can return a JS shell. Keep one known product URL ready
    # for that case. Only a fresh response matching the material can supply a price.
    from models.product import KnownSku, ProductSource
    from services.product_resolver import ProductIdentity, identity_from_models, _pack_quantity
    known = db.query(KnownSku).filter_by(sku=sku).first()
    model_identity = identity_from_models(known, ()) if known else ProductIdentity(sku=sku, model=sku)
    kit_identity = model_identity if _pack_quantity(model_identity.name) > 1 else None
    model_source = None
    if 'dufrio' in keys and not (listing_snapshots is not None and 'dufrio' in listing_snapshots):
        row = db.query(ProductSource).filter_by(sku=sku, store='dufrio', active=True).order_by(
            (ProductSource.validation_status == 'ok').desc(), ProductSource.match_confidence.desc(),
            ProductSource.last_attempted_at.desc(), ProductSource.id).first()
        if row and valid_product_url(row.url, 'dufrio'):
            fields = ('store', 'url', 'seller', 'brand', 'external_product_id', 'asin', 'item_id')
            model_source = SimpleNamespace(**{field: getattr(row, field) for field in fields})
    started = datetime.utcnow()
    fresh = processed = 0
    requested_zip = normalize_postal_code(postal_code) if postal_code else None
    errors = []
    deadline = monotonic() + settings()["quick_timeout_seconds"]
    stop = Event() if len(selected) > 2 else None

    def collect(store):
        with request_deadline(deadline, stop=stop):
            remaining_request_time()
            if listing_snapshots is not None and store['key'] in listing_snapshots:
                candidates = listing_snapshots[store['key']]
                if candidates is None:
                    raise ValueError('A consulta ao preço publicado falhou nesta loja.')
                return candidates, monotonic()
            if catalog_snapshots and store['key'] in catalog_snapshots:
                return catalog_offers(store['key'], sku, catalog_snapshots[store['key']], identity=kit_identity), monotonic()
            from services.vtex_public import HOSTS
            from contextlib import nullcontext
            # Native catalogs already reserve the transport for each HTTP call.
            # Release it before decoding JSON, normalizing offers or saving them.
            with nullcontext() if store['key'] in HOSTS else request_slot(store['key']):
                try:
                    candidates = first_page(store, sku, **({'identity': kit_identity} if kit_identity else {}))
                except UnreadableListing:
                    if not model_source or store['key'] != 'dufrio':
                        raise
                    candidates = []
                if not candidates and model_source and store['key'] == 'dufrio':
                    from crawlers.base import collect_http
                    from crawlers.profiles import STORE_PROFILES
                    result = collect_http(model_source, model_identity, None, STORE_PROFILES['dufrio'],
                                          timeout=remaining_request_time())
                    if result['status'] != 'OK':
                        raise ValueError(result.get('reason') or result['status'])
                    candidates = result['items']
                return candidates, monotonic()

    # Only network work runs in the shared pool. Slow stores cannot force
    # this SKU to wait past its budget or retain a database session.
    futures = {}
    try:
        for store in selected:
            check_cancelled()
            remaining = deadline - monotonic()
            while remaining > 0 and not _capacity.acquire(timeout=min(.1, remaining)):
                check_cancelled()
                remaining = deadline - monotonic()
            if remaining <= 0:
                errors.append({'store': store['key'], 'reason': 'Capacidade da coleta rápida ocupada.'})
                continue
            try:
                future = submit_in_context(_workers, collect, store)
            except BaseException:
                _capacity.release()
                raise
            future.add_done_callback(lambda _: _capacity.release())
            futures[future] = store
    except ExtractionCancelled:
        for future in futures:
            future.cancel()
        raise
    seen = set()
    collected = []
    confirmed_stores = set()
    enough_stores = (lambda: len(confirmed_stores) >= 2) if stop is not None else None
    for store, future in _completed_stores(futures, deadline, enough_stores):
        check_cancelled()
        if future is None:
            if stop is not None:
                stop.set()
            errors.append({'store': store['key'], 'reason': 'Orçamento da consulta rápida encerrado antes da resposta.'})
            continue
        try:
            candidates, finished = future.result()
            if finished > deadline:
                raise TimeoutError('Tempo da consulta rápida esgotado.')
            to_write = []
            for candidate in candidates:
                check_cancelled()
                try:
                    if not valid_product_url(candidate.get('url'), store['key']):
                        continue
                    if candidate.get('_seller_unknown'):
                        candidate = {**candidate, 'seller': 'Não informado'}
                    item = _normalize_result(candidate, sku, store['label'],
                                             identity=model_identity if store['key'] == 'dufrio' else kit_identity)
                    if not item or not seller_matches(sellers,item,store['key']):
                        continue
                    item['source'] = store['label']
                    identity = _offer_identity(item)
                    if identity in seen:
                        continue
                    item['sku'] = sku
                    # Never relabel generic search-page logistics as a CEP quotation.
                    item = _scope_shipping(item, requested_zip)
                    if persist:
                        to_write.append(item)
                    else:
                        collected.append({**item, 'current_price': item.get('price')})
                        fresh += 1
                        confirmed_stores.add(store['key'])
                    seen.add(identity)
                except Exception as exc:
                    errors.append({'store': store['key'], 'reason': str(exc)[:300]})
            if to_write:
                if db.in_transaction():
                    db.commit()
                def failed(item, exc):
                    seen.discard(_offer_identity(item))
                    errors.append({'store': store['key'], 'reason': str(exc)[:300]})
                for offset in range(0, len(to_write), 16):
                    changed, saved, _ = persist_observations(db, to_write[offset:offset+16], _save_result, failed)
                    processed += changed
                    fresh += saved
                    if saved:
                        confirmed_stores.add(store['key'])
        except Exception as exc:
            errors.append({'store': store['key'], 'reason': str(exc)[:300]})
        if persist and db.in_transaction():
            db.commit()
    if not persist:
        summary = build_summary_from_cached_results(collected, sku)
        summary.update(fresh_count=fresh, processed_count=processed, mode='quick', limitations=errors)
        return summary
    rows = list(_cached_sku_observations(db, sku, preferred_zip=requested_zip, store_keys=keys))
    saved = _serialize_results(rows, db, resolve_redirects=False, fresh_after=started)
    saved = [_scope_shipping(item, requested_zip) for item in saved
             if seller_matches(sellers,item)]
    summary = build_summary_from_cached_results(saved, sku)
    summary.update(fresh_count=fresh, processed_count=processed, mode='quick', limitations=errors)
    return summary
