"""Cross-check broad spare-part searches against the store's published product index."""
import logging
import re
from threading import Condition, RLock
from time import monotonic
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from cachetools import TTLCache, cached
from services.extraction_resources import check_cancelled, remaining_request_time, request_deadline
from services.http_client import create_resilient_session
from services.product_resolver import normalize_identifier


HOSTS = {'friolar': 'www.friolarpecas.com.br', 'gold_service': 'www.goldservice.com.br',
         'mg_parts': 'www.mgparts.com.br'}
PART_CODE = re.compile(r'(?:W\d{8}|326\d{6})', re.I)
_condition = Condition(RLock())
_unavailable = TTLCache(maxsize=len(HOSTS), ttl=60)
_loading = set()


def listing_path(url):
    return unquote(urlsplit(url).path).rstrip('/')


def _index_codes(by_code, path, values):
    for value in values:
        for match in PART_CODE.finditer(normalize_identifier(value)):
            by_code.setdefault(match[0].upper(), set()).add(path)


def _include_shopify_variants(session, host, sitemap_paths, by_code, timeout):
    # Search can find variant codes that appear in neither the title nor the slug.
    # Check catalog coverage against the independent sitemap before trusting it.
    covered = set()
    page = 1
    while True:
        check_cancelled()
        with session.get(f'https://{host}/products.json', params={'limit': 250, 'page': page},
                         timeout=min(timeout, 8), allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError('Catálogo de variantes indisponível')
            data = response.json()
            products = data.get('products') if isinstance(data, dict) else None
        if not isinstance(products, list):
            raise ValueError('Catálogo de variantes inválido')
        before = len(covered)
        for product in products:
            if not isinstance(product, dict):
                raise ValueError('Produto inválido no catálogo')
            handle = product.get('handle')
            variants = product.get('variants')
            if not isinstance(handle, str) or not handle or not isinstance(variants, list) or not variants:
                raise ValueError('Produto sem variantes no catálogo')
            path = '/products/' + handle
            covered.add(path)
            _index_codes(by_code, path, (path, product.get('title')))
            for variant in variants:
                if not isinstance(variant, dict):
                    raise ValueError('Variante inválida no catálogo')
                _index_codes(by_code, path, (variant.get('sku'), variant.get('title'), variant.get('barcode')))
        if len(products) < 250:
            break
        if len(covered) == before:
            raise ValueError('Paginação repetida no catálogo')
        page += 1
    if not sitemap_paths <= covered:
        raise ValueError('Cobertura divergente entre catálogo e sitemap')
    sitemap_paths.update(covered)


@cached(TTLCache(maxsize=len(HOSTS), ttl=900), key=lambda store, timeout: store, condition=_condition)
def _load_index(store, timeout):
    with _condition:
        if store in _unavailable:
            raise ValueError('Catálogo temporariamente indisponível')
    try:
        remaining = remaining_request_time()
        with request_deadline(monotonic() + min(25, remaining if remaining is not None else 25)):
            return _build_index(store, timeout)
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        with _condition:
            _unavailable[store] = True
        logging.getLogger(__name__).debug('Sitemap indisponível em %s: %s', store, type(exc).__name__)
        raise


def _build_index(store, timeout):
    host = HOSTS[store]
    def read(session, url):
        check_cancelled()
        with session.get(url, timeout=min(timeout, 8), allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(f'Sitemap HTTP {response.status_code}')
            return ElementTree.fromstring(response.content)

    with create_resilient_session() as session:
        root = read(session, f'https://{host}/sitemap.xml')
        children = [node.text or '' for node in root.findall('{*}sitemap/{*}loc')
                    if re.search(r'/(?:sitemap/product-\d+|sitemap_products_\d+)\.xml$', urlsplit(node.text or '').path)]
        if not children:
            raise ValueError('Índice de produtos ausente')
        paths = set()
        by_code = {}
        for child in dict.fromkeys(children):
            if urlsplit(child).netloc != host or urlsplit(child).scheme != 'https':
                raise ValueError('Sitemap externo')
            entries = read(session, child).findall('{*}url')
            if not entries:
                raise ValueError('Sitemap de produtos incompleto')
            for entry in entries:
                url = entry.findtext('{*}loc') or ''
                if urlsplit(url).netloc != host:
                    raise ValueError('Produto fora do catálogo')
                path = listing_path(url)
                if not path:
                    continue
                paths.add(path)
                title = entry.findtext('{*}image/{*}title') or ''
                # Include codes split by punctuation in either title or slug.
                _index_codes(by_code, path, (path, title))
        if not paths:
            raise ValueError('Catálogo vazio')
        if store == 'mg_parts':
            _include_shopify_variants(session, host, paths, by_code, timeout)
        return paths, by_code


def covered_description_page(store, identity, term, cards, exact_cards, timeout):
    """Only shorten a redundant description when exact search and catalog agree."""
    sku = identity.sku.upper()
    if (store not in HOSTS or not PART_CODE.fullmatch(sku) or term != identity.name
            or term == identity.sku or sku not in term.upper() or not cards
            or any(code.upper() != sku for code in PART_CODE.findall(term))
            or any(value and value.upper() != sku for value in (identity.model, identity.mpn, identity.ean))):
        return False
    with _condition:
        if store in _unavailable or store in _loading:
            return False
        _loading.add(store)
    try:
        index = _load_index(store, timeout)
    except (OSError, ValueError, ElementTree.ParseError):
        return False
    finally:
        with _condition:
            _loading.discard(store)
    if not index:
        return False
    paths, by_code = index
    page_paths = {listing_path(item['url']) for item in cards}
    if not page_paths <= paths:
        return False
    known = by_code.get(sku, set())
    # A title-only listing outside the index is evidence against using this
    # shortcut. An indexed match still unseen on the live pages keeps them open.
    seen = set()
    for row in (*exact_cards, *cards):
        path = listing_path(row['url'])
        if sku.lower() in normalize_identifier(row.get('name')) and path not in known:
            return False
        # A generic description card with a hidden variant cannot close its
        # search until an exact candidate was actually sent for PDP validation.
        has_identifier = sku.lower() in normalize_identifier(row.get('name')) or sku.lower() in normalize_identifier(path)
        if row.get('_requires_pdp_verification') or (has_identifier and (
                row.get('price') is not None or row.get('availability') == 'out_of_stock')):
            seen.add(path)
    return known <= seen
