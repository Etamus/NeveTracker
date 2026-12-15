from urllib.parse import quote_plus
from threading import Condition, RLock
from time import monotonic

from cachetools import TTLCache, cached
from urllib3.exceptions import InvalidHeader
from urllib3.util import Retry

from services.http_client import create_resilient_session
from services.shopee_public import money as _price

BASE_URL = "https://shopee.com.br"
SEARCH_URL = f"{BASE_URL}/api/v4/search/search_items"
IMAGE_URL = "https://down-br.img.susercontent.com/file/{image_id}"

cache = TTLCache(maxsize=100, ttl=900)
_public_condition = Condition(RLock())
_retry_until = 0.0
_denied_queries = TTLCache(maxsize=128, ttl=180)


class _PublicSearchUnavailable(Exception):
    pass


def _defer_public_search(response, query):
    global _retry_until
    try:
        delay = Retry().get_retry_after(response)
    except (InvalidHeader, TypeError, ValueError):
        delay = None
    with _public_condition:
        _denied_queries[query] = True
        if response.status_code not in (429, 503) and delay is None and len(_denied_queries) < 2:
            return
        _retry_until = max(_retry_until, monotonic() + (delay if delay is not None else 180))
        _denied_queries.clear()


def _headers(product_query):
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "Referer": f"{BASE_URL}/search?keyword={quote_plus(product_query)}",
        "x-api-source": "pc",
        "x-requested-with": "XMLHttpRequest",
    }


def _image_url(image_id):
    if not image_id:
        return None
    return IMAGE_URL.format(image_id=image_id)


def scrape_shopee(product_query: str):
    try:
        return _public_search(product_query)
    except _PublicSearchUnavailable:
        return []
    except Exception as exc:
        print(f"Erro ao buscar na Shopee: {exc}")
        return []


@cached(cache, condition=_public_condition)
def _public_search(product_query):
    # Only this anonymous search method is paused. Authenticated searches,
    # individual product pages and confirmed destination quotes are separate.
    with _public_condition:
        if monotonic() < _retry_until or product_query in _denied_queries:
            raise _PublicSearchUnavailable
    session = create_resilient_session()
    params = {
        "by": "relevancy",
        "keyword": product_query,
        "limit": 50,
        "newest": 0,
        "order": "desc",
        "page_type": "search",
        "scenario": "PAGE_GLOBAL_SEARCH",
        "version": 2,
    }

    try:
        page = session.get(
            f"{BASE_URL}/search",
            params={"keyword": product_query},
            headers=_headers(product_query),
            timeout=15,
        )
        if page.status_code == 429:
            _defer_public_search(page, product_query)
            raise _PublicSearchUnavailable
        response = session.get(
            SEARCH_URL,
            params=params,
            headers=_headers(product_query),
            timeout=15,
        )
        if response.status_code != 200:
            print(f"Shopee retornou HTTP {response.status_code}")
            if response.status_code in (401, 403, 429, 503):
                _defer_public_search(response, product_query)
            raise _PublicSearchUnavailable

        data = response.json()
        if data.get("error"):
            print(f"Shopee retornou erro {data.get('error')}")
            if data['error'] == 90309999:
                _defer_public_search(response, product_query)
            raise _PublicSearchUnavailable

        with _public_condition:
            _denied_queries.clear()
        products = []
        for item in data.get("items", []):
            basic = item.get("item_basic") or item
            name = basic.get("name")
            price = _price(basic.get("price") or basic.get("price_min"))
            shop_id = basic.get("shopid")
            item_id = basic.get("itemid")
            unavailable = basic.get("stock") == 0
            if not name or (price is None and not unavailable) or not shop_id or not item_id:
                continue

            products.append(
                {
                    "name": name.strip(),
                    "price": price,
                    "store": f"Shopee Loja {shop_id}",
                    "source": "Shopee",
                    "seller": f"Shopee Loja {shop_id}",
                    "url": f"{BASE_URL}/product/{shop_id}/{item_id}",
                    "brand": (basic.get("brand") or {}).get("name") if isinstance(basic.get("brand"), dict) else basic.get("brand"),
                    "shop_id": str(shop_id), "item_id": str(item_id),
                    "availability": "out_of_stock" if unavailable else None,
                    "category": product_query,
                    "image_url": _image_url(basic.get("image")),
                }
            )

        return products
    finally:
        session.close()
