"""Read visible search cards from the logged-in site's current interface."""
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup, Tag
from services.shopee_public import item_ids
from services.structured_products import number


def search_cards(html, *, search_only=False):
    soup=html if isinstance(html,Tag) else BeautifulSoup(html,'lxml')
    items={}
    selector = 'a[href*="-i."],a[href*="/product/"]'
    if search_only:
        selector = ':is(.shopee-search-item-result,.shopee-search-item-result__item,[data-sqe="item"]) :is(' + selector + ')'
    for link in soup.select(selector):
        url=urljoin('https://shopee.com.br/',link.get('href') or '')
        shop,item=item_ids(url)
        if not shop or not item:continue
        image=next((img for img in link.select('img[alt]') if img.get('alt') not in {'flag-label','icon',''}),None)
        heading=link.select_one('[data-sqe="name"],.line-clamp-2')
        name=image.get('alt') if image else heading.get_text(' ',strip=True) if heading else None
        if not name:continue
        for node in link.select('del,s,strike'):node.decompose()
        text=link.get_text(' ',strip=True)
        prices=re.findall(r'R\$\s*([\d.,]+)',text)
        price=number(prices[0]) if prices else None
        unavailable=bool(re.search(r'\b(?:sem estoque|esgotado)\b',text,re.I))
        value=dict(name=name,url=url,shop_id=shop,item_id=item,seller=f'Shopee Loja {shop}',store=f'Shopee Loja {shop}',source='Shopee',
            price=None if unavailable else price,cash_price=None if unavailable else price,
            image_url=image.get('src') if image else None,discovery_source='shopee_authenticated_listing')
        if unavailable:value['availability']='out_of_stock'
        items[(shop,item)]=value
    return list(items.values())


def results_page(html, page):
    """Read only the requested results page, including its published pagination."""
    soup=BeautifulSoup(html,'lxml')
    current=soup.select_one('.shopee-mini-page-controller__current')
    total=soup.select_one('.shopee-mini-page-controller__total')
    number=current.get_text(strip=True) if current else ''
    pages=total.get_text(strip=True) if total else ''
    if (number and number != str(page+1)) or (page and not number):
        return [], False
    return search_cards(soup,search_only=True), bool(number.isdecimal() and pages.isdecimal() and int(number)<int(pages))
