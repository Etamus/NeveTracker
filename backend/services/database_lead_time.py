from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, or_

from models.product import LeadTimeDestination, LeadTimeQuote, PriceHistory, Product, ProductSource
from services.lead_time_destinations import BY_UF, CAPITALS
from services.price_observations import LOCAL
from services.product_sources import HIDDEN_CURRENT_SOURCE_STATUSES
from services.store_registry import excluded_store_rows
from services.structured_products import UNAVAILABLE_STATES


def saved_delivery_ranges(db, skus, search, sources, sellers, fulfillment, postal_codes, date_from, date_to):
    from routes.products import _analytics_sheet_query, _sheet_skus

    requested_skus = _sheet_skus(skus)
    if not requested_skus:
        return []
    prices = _analytics_sheet_query(db, skus, search, sources, sellers, fulfillment, date_from, date_to)
    cached = prices.filter(PriceHistory.destination_zip.isnot(None),
                           or_(PriceHistory.availability.is_(None), ~func.lower(PriceHistory.availability).in_(UNAVAILABLE_STATES)),
                           PriceHistory.delivery_max_days.isnot(None))
    quotes = db.query(LeadTimeQuote).filter(LeadTimeQuote.sku.in_(requested_skus),
        LeadTimeQuote.status == 'quoted', LeadTimeQuote.delivery_max_days.isnot(None),
        ~excluded_store_rows(LeadTimeQuote.source, LeadTimeQuote.url),
        ~exists().where((ProductSource.sku == LeadTimeQuote.sku) & (ProductSource.url == LeadTimeQuote.url)
                        & (ProductSource.seller == LeadTimeQuote.seller)
                        & ProductSource.validation_status.in_(HIDDEN_CURRENT_SOURCE_STATUSES)))
    if postal_codes:
        ceps = [cep.replace('-', '') for cep in postal_codes]
        cached = cached.filter(PriceHistory.destination_zip.in_(ceps))
        quotes = quotes.filter(LeadTimeQuote.postal_code.in_(ceps))
    if sources:
        quotes = quotes.filter(LeadTimeQuote.source.in_(sources))
    if sellers:
        quotes = quotes.filter(LeadTimeQuote.seller.in_(sellers))
    for word in search.split():
        quotes = quotes.filter(or_(LeadTimeQuote.sku.icontains(word, autoescape=True), exists().where(
            (Product.sku == LeadTimeQuote.sku) & Product.name.icontains(word, autoescape=True))))
    if date_from:
        lower = datetime.combine(date_from, datetime.min.time(), LOCAL).astimezone(timezone.utc)
        quotes = quotes.filter(LeadTimeQuote.captured_at >= lower.replace(tzinfo=None))
    if date_to and date_to < datetime.max.date():
        upper = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), LOCAL).astimezone(timezone.utc)
        quotes = quotes.filter(LeadTimeQuote.captured_at < upper.replace(tzinfo=None))
    if fulfillment:
        from sqlalchemy import select
        matches = prices.with_entities(Product.sku.label('sku'), PriceHistory.url.label('url'),
                                      PriceHistory.destination_zip.label('cep'), PriceHistory.store.label('seller')).subquery()
        quotes = quotes.filter(exists(select(1).where((matches.c.sku == LeadTimeQuote.sku) & (matches.c.url == LeadTimeQuote.url)
                                    & (matches.c.cep == LeadTimeQuote.postal_code) & (matches.c.seller == LeadTimeQuote.seller))))

    states = {}
    totals = defaultdict(lambda: [0, 0, None, 0])
    seen = set()

    def add(key, low, high):
        sku, source, seller, url, cep, kind = key
        identity = (sku, source, seller, url, cep)
        if identity in seen:
            return
        seen.add(identity)
        group = totals[source, cep, kind or 'unknown']
        group[0] += 1
        group[1] += high
        group[2] = min(low if low is not None else high, group[2]) if group[2] is not None else low if low is not None else high
        group[3] = max(group[3], high)

    values = (LeadTimeQuote.sku, LeadTimeQuote.source, LeadTimeQuote.seller, LeadTimeQuote.url, LeadTimeQuote.postal_code,
              LeadTimeQuote.delivery_days_type, LeadTimeQuote.delivery_min_days, LeadTimeQuote.delivery_max_days)
    for row in quotes.with_entities(*values, LeadTimeQuote.uf).yield_per(1000):
        if row.uf in BY_UF:
            states[row.postal_code] = row.uf
        add(row[:6], *row[6:8])
    values = (Product.sku, PriceHistory.source, PriceHistory.store, PriceHistory.url, PriceHistory.destination_zip,
              PriceHistory.delivery_days_type, PriceHistory.delivery_min_days, PriceHistory.delivery_max_days)
    for row in cached.with_entities(*values).yield_per(1000):
        add(row[:6], *row[6:])
    missing = {cep for _, cep, _ in totals if cep not in states}
    if missing:
        states.update({dest['postal_code']: dest['uf'] for dest in CAPITALS if dest['postal_code'] in missing})
        states.update(db.query(LeadTimeDestination.postal_code, LeadTimeDestination.uf).filter(
            LeadTimeDestination.postal_code.in_(missing), LeadTimeDestination.uf.in_(BY_UF)).all())
        states.update(db.query(LeadTimeQuote.postal_code, LeadTimeQuote.uf).filter(
            LeadTimeQuote.postal_code.in_(missing), LeadTimeQuote.uf.in_(BY_UF)).distinct().all())

    rows = [{'uf': states[cep], 'state': BY_UF[states[cep]]['state'], 'source': source, 'postal_code': cep, 'days_type': kind,
             'count': count, 'minimum': low, 'average': round(total/count, 1), 'maximum': high}
            for (source, cep, kind), (count, total, low, high) in totals.items() if cep in states]
    return sorted(rows, key=lambda row: (row['uf'], row['source'], row['postal_code'], row['days_type']))
