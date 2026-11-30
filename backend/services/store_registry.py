import re
import unicodedata
from functools import lru_cache
from urllib.parse import urlparse

from scrapers.amazon import scrape_amazon
from scrapers.leroy import scrape_leroy
from scrapers.mercadoLivre import scrape_mercadoLivre
from scrapers.shopee import scrape_shopee
from scrapers.specialty_stores import (
    scrape_comclick,
    scrape_dufrio,
    scrape_friolar,
    scrape_gold_service,
    scrape_mg_parts,
    scrape_refrigeracao_mota,
)


# One direct extractor per storefront keeps the normal path predictable. Offers
# exposed by Buscape/Zoom are collected once, separately, and merged by source.
TARGET_STORES = (
    {"key": "electrolux", "label": "Electrolux", "aliases": ("Eletrolux", "electrolux.com.br"), "scope": "retail", "cadence": "3x_daily", "direct_scrapers": ()},
    {"key": "midea", "label": "Midea", "aliases": ("midea.com.br",), "scope": "retail", "cadence": "3x_daily", "direct_scrapers": ()},
    {"key": "consul", "label": "Consul", "aliases": ("consul.com.br",), "scope": "retail", "cadence": "3x_daily", "direct_scrapers": ()},
    {"key": "brastemp", "label": "Brastemp", "aliases": ("brastemp.com.br",), "scope": "retail", "cadence": "3x_daily", "direct_scrapers": ()},
    {
        "key": "mercado_livre",
        "label": "Mercado Livre",
        "aliases": ("mercadolivre", "mercado livre", "mercadolivre.com.br"),
        "scope": "retail",
        "cadence": "3x_daily",
        "direct_scrapers": (scrape_mercadoLivre,),
    },
    {
        "key": "shopee",
        "label": "Shopee",
        "aliases": ("shopee.com.br",),
        "scope": "retail",
        "cadence": "3x_daily",
        "direct_scrapers": (scrape_shopee,),
    },
    {
        "key": "leroy_merlin",
        "label": "Leroy Merlin",
        "aliases": ("leroy", "leroymerlin", "leroymerlin.com.br"),
        "scope": "retail",
        "cadence": "3x_daily",
        "direct_scrapers": (scrape_leroy,),
    },
    {
        "key": "amazon",
        "label": "Amazon Brasil",
        "aliases": ("Amazon", "amazon.com.br"),
        "scope": "retail",
        "cadence": "3x_daily",
        "direct_scrapers": (scrape_amazon,),
    },
    {
        "key": "magalu",
        "label": "Magazine Luiza",
        "aliases": ("Magalu", "magazineluiza", "magazineluiza.com.br", "magazinevoce.com.br"),
        "scope": "retail",
        "cadence": "3x_daily",
        "direct_scrapers": (),
    },
    {
        "key": "dufrio",
        "label": "Dufrio",
        "aliases": ("Duofrio", "dufrio.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_dufrio,),
    },
    {
        "key": "friolar",
        "label": "Friolar",
        "aliases": ("Friolar Peças", "friolar pecas", "friolarpecas.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_friolar,),
    },
    {
        "key": "refrigeracao_mota",
        "label": "Refrigeração Mota",
        "aliases": ("Refrigeracao Mota", "refrigeracaomota.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_refrigeracao_mota,),
    },
    {
        "key": "mg_parts",
        "label": "MG Parts",
        "aliases": ("MGParts", "mgparts.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_mg_parts,),
    },
    {
        "key": "gold_service",
        "label": "Gold Service",
        "aliases": ("GoldService", "goldservice.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_gold_service,),
    },
    {
        "key": "comclick",
        "label": "ComClick",
        "aliases": ("Com Click", "comclick.com.br"),
        "scope": "sites",
        "cadence": "hourly",
        "direct_scrapers": (scrape_comclick,),
    },
)

STORE_BY_LABEL = {store["label"]: store for store in TARGET_STORES}


def _normalize_store_name(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return " ".join(re.findall(r"[a-z0-9]+", ascii_text))


_STORE_NAMES = [
    (store, tuple(f' {_normalize_store_name(name)} ' for name in (store['label'], *store['aliases'])))
    for store in TARGET_STORES
]
_STORE_HOSTS = [
    (alias, store) for store in TARGET_STORES for alias in store['aliases'] if '.' in alias
]


@lru_cache(maxsize=2048)
def _store_for_name(value):
    text = f' {_normalize_store_name(value)} '
    return next((store for store, names in _STORE_NAMES if any(name in text for name in names)), None)


def find_target_store(*values):
    """Return the configured storefront represented by a merchant name or URL."""
    # A brand/manufacturer name in a merchant label must never override the
    # actual marketplace hosting the offer.
    for value in values:
        if '://' not in str(value or ''):
            continue
        try:
            host = (urlparse(str(value)).hostname or '').lower()
        except ValueError:
            return None
        if excluded_store_url(value):
            return None
        for alias, store in _STORE_HOSTS:
            if host == alias or host.endswith('.' + alias):
                return store

    for value in values:
        if value:
            store = _store_for_name(str(value))
            if store:
                return store
    return None


def target_store_label(*values):
    store = find_target_store(*values)
    return store["label"] if store else None


EXCLUDED_STORE_DOMAINS = ('angeloni.com.br', 'americanas.com.br', 'buscape.com.br',
                          'fastshop.com.br', 'webcontinental.com.br', 'kitchenaid.com.br')
EXCLUDED_STORE_LABELS = ('angeloni', 'americanas', 'buscape', 'buscapé', 'fast shop', 'webcontinental', 'kitchenaid')


def excluded_store_url(url):
    host = (urlparse(str(url or '')).hostname or '').lower()
    return any(host == domain or host.endswith('.' + domain) for domain in EXCLUDED_STORE_DOMAINS)


def excluded_store_source(source):
    from sqlalchemy import func
    return func.lower(func.trim(func.coalesce(source, ''), ' .')).in_(EXCLUDED_STORE_LABELS)


def excluded_store_link(url):
    from sqlalchemy import func, or_
    normalized = func.lower(func.coalesce(url, ''))
    return or_(*(normalized.like(pattern) for domain in EXCLUDED_STORE_DOMAINS
                 for pattern in (f'%://{domain}/%', f'%://%.{domain}/%')))


def excluded_store_rows(source, url):
    from sqlalchemy import or_
    return or_(excluded_store_source(source), excluded_store_link(url))
