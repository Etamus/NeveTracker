"""Live price checks for repeat extractions, with destination-specific delivery evidence."""
from datetime import datetime, time, timedelta, timezone
from time import monotonic
import json

from sqlalchemy import or_, select, union_all, update
from sqlalchemy.orm import aliased
from models.product import LeadTimeQuote, OfferObservation, PriceHistory, Product, ProductSource, ScrapeCursor
from services.price_observations import LOCAL, record_observation
from services.structured_products import offer_available


COMMERCIAL_FIELDS = ('price', 'cash_price', 'installment_price', 'installment_count',
                     'installment_value', 'availability', 'brand', 'name')
SCHEDULED_PRICE_CHECK = 'scheduled_price_check'
REFERENCE_DAYS = 7


def day_start_utc(now=None):
    now = now or datetime.utcnow()
    aware = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    local = aware.astimezone(LOCAL)
    return datetime.combine(local.date(), time.min, LOCAL).astimezone(timezone.utc).replace(tzinfo=None)


def unchanged_catalog_stores(db, sku, stores, postal_codes, now=None, *, supplemental_api=False):
    """One complete public catalog request replaces repeated discovery/quotes.

    Only supported authoritative catalogs qualify, and only when every current
    seller/variant has complete same-day quotes at every requested destination.
    Returned quotes retain their original capture time and are explicitly cached.
    Any change, missing data, new seller, timeout or parser error falls through.
    """
    from services.vtex_public import HOSTS, LABELS, catalog, catalog_offers
    from services.extraction_resources import fair_map
    from services.lead_time_service import quote_key
    from services.product_sources import canonical_source_url
    from services.scrape_pagination import OPERATIONAL_KINDS
    if not postal_codes:
        return {}, {}
    midnight = day_start_utc(now)
    sources = db.query(ProductSource).filter(ProductSource.sku == sku,
        ProductSource.store.in_([key for key in stores if key in HOSTS]),
        ProductSource.active.is_(True)).all()
    grouped = {}
    for source in sources:
        grouped.setdefault(source.store, []).append(source)
    if grouped:
        unfinished = db.query(ScrapeCursor.store).filter(
            ScrapeCursor.sku == sku, ScrapeCursor.store.in_(grouped),
            ScrapeCursor.kind.in_(OPERATIONAL_KINDS), ScrapeCursor.completed.is_(False),
        ).distinct()
        for (store,) in unfinished:
            grouped.pop(store, None)
    quotes = db.query(LeadTimeQuote).filter(LeadTimeQuote.sku == sku,
        LeadTimeQuote.source.in_([LABELS[key] for key in grouped]),
        LeadTimeQuote.postal_code.in_(postal_codes), LeadTimeQuote.captured_at >= midnight).all() if grouped else []
    by_key = {row.quote_key: row for row in quotes}
    unchanged, snapshots = {}, {}
    eligible = {}
    for store, known in grouped.items():
        if any(source.validation_status != 'ok' for source in known):
            continue
        # Missing destinations cannot qualify as unchanged. Leave those stores
        # to the precise collector instead of fetching their catalog twice.
        if not all(
            (row := by_key.get(quote_key(sku, {'source': LABELS[store], 'seller': source.seller, 'url': source.url}, cep)))
            and row.status in {'quoted', 'out_of_stock'}
            for source in known for cep in postal_codes
        ):
            continue
        eligible[store] = known

    def read_catalog(store):
        try:
            return catalog(store, sku, **({'supplemental_api': True} if supplemental_api and store == 'midea' else {}))
        except Exception:
            return None

    for store, products in fair_map(read_catalog, eligible, key=lambda store: store):
        if products is None:
            continue
        snapshots[store] = products
        try:
            current = catalog_offers(store, sku, products)
            known_keys = {(canonical_source_url(source.url), source.seller) for source in eligible[store]}
            live_keys = {(canonical_source_url(item['url']), item.get('seller') or item.get('store')) for item in current}
            if not current or known_keys != live_keys:
                continue
            reused = []
            complete = True
            for item in current:
                for cep in postal_codes:
                    row = by_key.get(quote_key(sku, item, cep))
                    if row is None or row.status not in {'quoted', 'out_of_stock'}:
                        complete = False
                        break
                    old = json.loads(row.item_json)
                    if any(item.get(field) != old.get(field) for field in COMMERCIAL_FIELDS):
                        complete = False
                        break
                    if offer_available(item) and (row.shipping_cost is None or row.delivery_max_days is None):
                        complete = False
                        break
                    if not offer_available(item) and row.status != 'out_of_stock':
                        complete = False
                        break
                    reused.append({**old, 'is_cached': True,
                        'logistics_captured_at': row.captured_at.isoformat(),
                        '_same_day_price_checked': True})
                if not complete:
                    break
            if complete:
                unchanged[store] = reused
        except Exception:
            # A failed check is not evidence of an unchanged price.
            continue
    return unchanged, snapshots


def _latest_prices_for_check(db, sku, postal_code, labels):
    # Start with the SKU index, then seek the newest row for each exact CEP
    # representation. Filtering by store first scans other SKUs' history.
    probes = []
    for destination in (postal_code, f'{postal_code[:5]}-{postal_code[5:]}', None, ''):
        newest = select(PriceHistory.id).where(
            PriceHistory.product_id == Product.id, PriceHistory.destination_zip == destination,
        ).order_by(PriceHistory.timestamp.desc(), PriceHistory.id.desc()).limit(1).correlate(Product)
        probes.append(select(newest.scalar_subquery()).select_from(Product).where(Product.sku == sku))
    return db.query(Product, PriceHistory).join(PriceHistory).filter(
        PriceHistory.id.in_(union_all(*probes)), PriceHistory.source.in_(labels))


def _published_terms_match(item, old, *, overnight, destinations, requoted):
    if item['price'] != old['price'] or offer_available(item) != offer_available(old):
        return False
    published = ('cash_price', 'installment_price', 'installment_count', 'installment_value',
                 'name', 'brand', 'fulfillment_type', 'fulfilled_by')
    if any(item.get(field) is not None and item[field] != old.get(field) for field in published):
        return False
    if overnight and any(item.get(field) != old.get(field) for field in
                         ('installment_price', 'installment_count', 'installment_value')):
        return False
    if not requoted and item.get('destination_zip') in destinations:
        return all(item.get(field) is None or item[field] == old.get(field) for field in
                   ('shipping_cost', 'delivery_min_days', 'delivery_max_days', 'delivery_days_type'))
    return True


def scheduled_price_check(db, sku, stores, postal_code, mode, *, now=None, job_created_at=None, supplemental_api=False):
    """Verify known offers against a current listing; refresh overnight native delivery quotes."""
    from crawlers.paged_discovery import fetch_search_page, search_url
    from services.extraction_resources import fair_map, remaining_request_time, request_deadline, settings
    from services.product_resolver import ProductIdentity, resolve_candidate
    from services.quick_extraction import first_page
    from services.scrape_pagination import OPERATIONAL_KINDS
    from services.scraper_service import _cached_item, _normalize_result, _offer_identity
    from services.store_registry import TARGET_STORES, find_target_store
    from services.vtex_public import HOSTS, catalog, catalog_offers

    checked_at = now or datetime.utcnow()
    midnight = day_start_utc(checked_at)
    oldest = midnight - timedelta(days=REFERENCE_DAYS)
    configs = {store['key']: store for store in TARGET_STORES if store['key'] in stores
               and (mode == 'quick' or store['key'] in HOSTS or store['scope'] == 'sites')}
    if not configs:
        return {}, {}, {}
    destinations = (postal_code, f'{postal_code[:5]}-{postal_code[5:]}')
    labels = {label for store in configs.values() for label in (store['label'], *store.get('aliases', ()))}
    baseline = {}
    # Select the most recent observation per offer and destination. A recent
    # success for one seller cannot hide an older or failed observation for another.
    for product, price in _latest_prices_for_check(db, sku, postal_code, labels):
        store = find_target_store(price.source)
        if not store or store['key'] not in configs or not price.url or not price.timestamp:
            continue
        item = _cached_item(product, price, store['label'])
        identity = _offer_identity(item)
        scoped = price.destination_zip in destinations
        rank = (scoped and price.timestamp >= midnight, price.timestamp, price.id)
        offers = baseline.setdefault(store['key'], {})
        if identity not in offers or rank > offers[identity][0]:
            offers[identity] = (rank, item, price)

    checkout_keys = {}
    for store, offers in list(baseline.items()):
        if any(price.is_cached or not oldest <= price.timestamp <= checked_at or
               (offer_available(item) and price.price is None) or
               (mode == 'precise' and offer_available(item) and
                (price.destination_zip not in destinations or price.shipping_cost is None or price.delivery_max_days is None))
               for _, item, price in offers.values()):
            baseline.pop(store)
            continue
        stale_delivery = {key for key, (_, item, price) in offers.items() if offer_available(item)
                          and (price.shipping_cost is not None or price.delivery_max_days is not None)
                          and (price.logistics_captured_at or price.timestamp) < midnight}
        if stale_delivery:
            if mode == 'precise' and store in HOSTS:
                checkout_keys[store] = stale_delivery
            else:
                # Other stores need their regular CEP collector. Quick mode
                # keeps its normal first-page time budget.
                baseline.pop(store)
    sources = {}
    for source in db.query(ProductSource).filter(ProductSource.sku == sku, ProductSource.store.in_(configs)):
        if source.active:
            sources.setdefault(source.store, []).append(source)
    if mode == 'precise':
        cursors = db.query(ScrapeCursor).filter(ScrapeCursor.sku == sku, ScrapeCursor.store.in_(configs),
                                              ScrapeCursor.kind.in_(OPERATIONAL_KINDS)).all()
        # A recently completed search that published no candidates can be
        # verified again cheaply. Empty pages after a block are never reused.
        for cursor in cursors:
            if (cursor.store not in sources and cursor.kind == 'search' and cursor.key == sku and
                cursor.completed and cursor.last_status in {'OK', 'OK_BROWSER'} and not cursor.candidates_found and
                cursor.last_checked_at and oldest <= (cursor.last_attempted_at or cursor.last_checked_at) <= checked_at):
                baseline.setdefault(cursor.store, {})
        for cursor in cursors:
            if not cursor.completed:
                baseline.pop(cursor.store, None)
    for store, offers in list(baseline.items()):
        known = sources.get(store, [])
        source_keys = {_offer_identity({'url': source.url, 'store': source.seller or configs[store]['label'],
                                       'source': configs[store]['label']}) for source in known}
        if any(source.validation_status != 'ok' for source in known) or (
            mode == 'precise' and source_keys != offers.keys()
        ):
            baseline.pop(store)
        elif mode == 'precise' and any(
            not source.last_collected_at or source.last_collected_at < oldest for source in known
        ) and any(price.timestamp < midnight for _, _, price in offers.values()):
            baseline.pop(store)
    if not baseline:
        return {}, {}, {}

    timeout = settings()['quick_timeout_seconds']
    deadline = monotonic() + timeout

    def read(store):
        try:
            with request_deadline(deadline if mode == 'quick' else None):
                remaining_request_time()
                if store in HOSTS:
                    products = catalog(store, sku, timeout, first_page_only=mode == 'quick',
                                       **({'supplemental_api': True} if supplemental_api and store == 'midea' and mode == 'precise' else {}))
                    remaining_request_time()
                    items = catalog_offers(store, sku, products)
                    if store in baseline and not baseline[store] and not items and mode == 'precise':
                        # A past empty HTML search must also be verified in HTML:
                        # a manufacturer's product page can precede its catalog entry.
                        diagnostics = {}
                        rows, next_url, parsed = fetch_search_page(store, search_url(store, sku),
                            timeout=timeout, diagnostics=diagnostics, use_browser=False)
                        return rows, products, parsed and not next_url and diagnostics.get('status') == 'OK'
                    if store in baseline and store in checkout_keys:
                        from services.precise_extraction import _valid_offer
                        from services.vtex_public import quote_offer
                        if {_offer_identity(item) for item in items} != baseline[store].keys():
                            return items, products, False
                        for index, item in enumerate(items):
                            if _offer_identity(item) not in checkout_keys[store]:
                                continue
                            try:
                                quote = quote_offer(item, postal_code, timeout)
                            except Exception:
                                quote = None
                            if (not quote or not quote.get('_price_verified') or quote.get('destination_zip') != postal_code
                                or quote.get('delivery_max_days') is None or quote.get('shipping_cost') is None
                                or not _valid_offer(sku_identity, quote, expected_store=store)):
                                return items, products, False
                            items[index] = quote
                    return items, products, mode == 'precise' or len(products) < 50
                if mode == 'quick':
                    items = first_page(configs[store], sku)
                    remaining_request_time()
                    return items, None, True
                diagnostics = {}
                rows, next_url, parsed = fetch_search_page(store, search_url(store, sku), timeout=timeout,
                                                          diagnostics=diagnostics, use_browser=False)
                return rows, None, parsed and not next_url and diagnostics.get('status') == 'OK'
        except Exception:
            return None, None, False

    unchanged, catalogs, listings = {}, {}, {}
    sku_identity = ProductIdentity(sku=sku, model=sku)
    # The quick collector uses first pages as well. Read its other stores in
    # the same wave and hand their results back to avoid a second pass.
    probes = list(fair_map(read, configs if mode == 'quick' else baseline, key=lambda key: key))
    checked_at = now or datetime.utcnow()
    if day_start_utc(checked_at) != midnight:
        return {}, {}, {}
    for store, (items, products, complete) in probes:
        if products is not None:
            catalogs[store] = products
        if mode == 'quick':
            listings[store] = items
        if store not in baseline or not complete or items is None:
            continue
        if not items:
            if not baseline[store]:
                unchanged[store] = []
            continue
        current = {}
        for item in items:
            if not isinstance(item, dict) or item.get('_seller_unknown') or item.get('_requires_pdp_verification'):
                complete = False
                break
            try:
                normalized = _normalize_result(item, sku, configs[store]['label'])
            except (AttributeError, KeyError, TypeError, ValueError):
                complete = False
                break
            if normalized is None and resolve_candidate(sku_identity, item).accepted:
                complete = False
                break
            if normalized:
                identity = _offer_identity(normalized)
                if identity in current and current[identity] != normalized:
                    complete = False
                    break
                current[identity] = normalized
        if not complete:
            continue
        old = baseline[store]
        if current.keys() != old.keys() or any(not _published_terms_match(
            item, old[key][1], overnight=old[key][2].timestamp < midnight, destinations=destinations,
            requoted=key in checkout_keys.get(store, ()),
        ) for key, item in current.items()):
            continue
        requoted = {key: current[key] for key in checkout_keys.get(store, ())}
        verified = _renew_confirmed_prices(db, old, checked_at, job_created_at, requoted)
        if verified is not None:
            unchanged[store] = verified
        else:
            # Another collector published a newer observation during the probe.
            # The normal collector must fetch again, not replay the losing probe.
            catalogs.pop(store, None)
            listings.pop(store, None)
    # A lost race also needs to release its writer reservation before the
    # regular collector starts I/O, even when no store qualified for reuse.
    db.commit()
    return unchanged, catalogs, listings


def _renew_confirmed_prices(db, previous, checked_at, job_created_at, requoted):
    """Update known rows in one transaction without rediscovering their product IDs."""
    from services.scraper_service import _coerce_datetime, _offer_identity, _price_detail_values
    from services.structured_products import LOGISTICS_FIELDS

    changes, verified = [], []
    midnight = day_start_utc(checked_at)
    for key, (_, item, price) in previous.items():
        captured = price.logistics_captured_at
        if captured is None and (item.get('shipping_cost') is not None or item.get('delivery_max_days') is not None):
            captured = price.timestamp
        reused = {**item, 'is_cached': False, 'id': price.product_id, 'current_price': item['price'],
                  'logistics_captured_at': captured, '_same_day_price_checked': True}
        if key in requoted:
            quote = requoted[key]
            for field in LOGISTICS_FIELDS:
                reused.pop(field, None)
                if field in quote:
                    reused[field] = quote[field]
            reused['logistics_captured_at'] = _coerce_datetime(quote.get('logistics_captured_at')) or checked_at
        if key in requoted or price.timestamp < midnight or not job_created_at or price.timestamp < job_created_at:
            changes.append((price.id, price.timestamp, price.destination_zip, reused))
            reused['last_update'] = checked_at
        verified.append(reused)
    if not changes:
        return verified
    if db.get_bind().dialect.name == 'sqlite':
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
    with db.begin_nested() as transaction:
        daily_rows = {}
        newer = aliased(PriceHistory)
        for price_id, timestamp, original_zip, item in changes:
            cep = (original_zip or '').replace('-', '')
            same_cep = (newer.destination_zip.in_((cep, f'{cep[:5]}-{cep[5:]}')) if cep else
                        or_(newer.destination_zip.is_(None), newer.destination_zip == ''))
            winner = select(newer.id).where(newer.product_id == item['id'], same_cep).order_by(
                newer.timestamp.desc(), newer.id.desc()).limit(1).scalar_subquery()
            expected = (PriceHistory.id == price_id, PriceHistory.timestamp == timestamp, PriceHistory.id == winner)
            if timestamp < midnight:
                if db.query(PriceHistory.id).filter(*expected).first() is None:
                    transaction.rollback()
                    return None
                row = PriceHistory(product_id=item['id'], price=item['price'], store=item['store'],
                                   source=item['source'], url=item['url'], timestamp=checked_at,
                                   **_price_detail_values(item))
                db.add(row)
                daily_rows[price_id] = row
                continue
            values = _price_detail_values(item) if _offer_identity(item) in requoted else {}
            affected = db.execute(update(PriceHistory).where(*expected).values(
                {**values, 'timestamp': checked_at, 'logistics_captured_at': item['logistics_captured_at']}
            ).execution_options(synchronize_session=False))
            if affected.rowcount != 1:
                transaction.rollback()
                return None
        db.flush()
        linked = {price_id for (price_id,) in db.query(OfferObservation.legacy_price_id).filter(
            OfferObservation.legacy_price_id.in_([change[0] for change in changes]))}
        for price_id, _, _, item in changes:
            record_observation(db, item, checked_at, origin=SCHEDULED_PRICE_CHECK,
                               legacy_price_id=daily_rows[price_id].id if price_id in daily_rows else
                               (None if price_id in linked else price_id))
    return verified
