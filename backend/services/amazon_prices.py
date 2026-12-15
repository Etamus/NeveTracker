"""Commercial values from Amazon's own purchase panels and offer cards."""
import re
from itertools import chain
from urllib.parse import urlsplit

from services.product_resolver import normalize_text
from services.structured_products import number


AMAZON_HOSTS = {'amazon.com.br', 'www.amazon.com.br'}
_PAYMENT_SCOPE = re.compile(r"installment|parcelamento|per.?month|monthly|unitprice|priceperunit", re.I)
_INSTALLMENT = re.compile(r"\b(\d{1,2})\s*[x×]\s*(?:de\s*)?R\$\s*([\d.]+,\d{2})", re.I)
_INSTALLMENT_PREFIX = re.compile(r'\b\d{1,2}\s*[x×]\s*(?:de\s*)?(?:R\$\s*)?$', re.I)
_PRODUCT_PATH = re.compile(r'/(?:dp|gp/product)/([A-Z0-9]{10})(?:/(?:ref=[^/]*)?)?$', re.I)
_PDP_PANELS = ':is(#corePrice_feature_div, #corePriceDisplay_desktop_feature_div, #corePriceDisplay_mobile_feature_div)'
_PDP_SELECTORS = (
    f'{_PDP_PANELS} :is(.priceToPay, .apex-pricetopay-value), #apex_desktop :is(.priceToPay, .apex-pricetopay-value)',
    f'{_PDP_PANELS} .a-price, #priceblock_dealprice, #priceblock_ourprice, #priceblock_saleprice',
)


def amazon_product_url(url):
    parts = urlsplit(url)
    match = _PRODUCT_PATH.search(parts.path)
    if not match or parts.hostname not in AMAZON_HOSTS:
        return url
    # The ASIN identifies the variant. Keep all query parameters, especially
    # the merchant and purchase options, when combining requests.
    return parts._replace(path=f'/dp/{match[1].upper()}').geturl()


def _context_allows_price(node, scope):
    for parent in chain((node,), node.parents):
        if parent is scope:
            break
        markers = ' '.join([parent.get('id', ''), *parent.get('class', [])])
        if (parent.has_attr('hidden') or parent.get('aria-hidden') == 'true'
                or {'aok-hidden', 'a-hidden'} & set(parent.get('class', []))
                or _PAYMENT_SCOPE.search(markers)):
            return False
    return True


def amazon_price(scope, *, panel="listing"):
    selectors = {
        'product': _PDP_SELECTORS, 'seller': ('.a-price, .olpOfferPrice',), 'listing': ('.a-price',)
    }[panel]
    for selector in selectors:
        for box in scope.select(selector):
            if (box.get('data-a-strike') == 'true' or 'a-text-price' in box.get('class', [])
                    or not _context_allows_price(box, scope)):
                continue
            # The amount alone omits "2x de", which commonly lives in a
            # sibling span in the same line.
            preceding = box.previous_sibling
            while preceding is not None and not str(preceding).strip():
                preceding = preceding.previous_sibling
            label = (preceding.get_text(' ', strip=True) if getattr(preceding, 'name', None)
                     else str(preceding or ''))
            if _INSTALLMENT_PREFIX.search(label):
                continue
            offscreen = box.select_one('.a-offscreen')
            if offscreen:
                price = number(offscreen.get_text(' ', strip=True))
            elif 'a-price' in box.get('class', []):
                whole, fraction = box.select_one('.a-price-whole'), box.select_one('.a-price-fraction')
                price = number(whole.get_text(strip=True).rstrip(',.') + ',' + fraction.get_text(strip=True)) if whole and fraction else None
            else:
                price = number(box.get_text(' ', strip=True))
            if price is not None:
                return price
    return None


def amazon_installments(scope, cash_price, *, product=False):
    if product:
        scope = scope.select_one(
            '#installmentCalculatorCentral_feature_div, #installmentCalculator_feature_div, '
            '#installmentCalculatorMobile_feature_div'
        )
    if scope is None:
        return {}
    match = _INSTALLMENT.search(scope.get_text(' ', strip=True))
    if not match:
        return {}
    count, amount = int(match[1]), number(match[2])
    if not count or amount is None:
        return {}
    total = round(count * amount, 2)
    if cash_price is not None and total < cash_price:
        return {}
    return {'installment_count': count, 'installment_value': amount, 'installment_price': total,
            'payment_difference': round(total - cash_price, 2) if cash_price is not None else None}


def amazon_availability(page):
    for node in page.select('#availability, #outOfStock'):
        if not _context_allows_price(node, page):
            continue
        status = normalize_text(node.get_text(' ', strip=True))
        if re.match(r'nao (?:esta )?disponivel\b|indisponivel\b|sem estoque\b|esgotado\b', status):
            return 'out_of_stock'
        if re.match(r'em estoque\b|disponivel\b', status):
            return 'in_stock'
    return None
