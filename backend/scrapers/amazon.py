from bs4 import BeautifulSoup
from urllib.parse import urljoin

from services.amazon_prices import amazon_installments, amazon_price
from utils import fetch_marketplace_data


def scrape_amazon(product_name):
    html_content = fetch_marketplace_data("amazon", product_name)
    if not html_content:
        return []

    soup = BeautifulSoup(html_content, "lxml")
    products = []

    items = soup.find_all("div", {"data-component-type": "s-search-result"})[:50]

    for item in items:
        title_tag = item.find("h2")
        link_tag = item.select_one('h2 a[href], a.s-no-outline[href]')
        image_tag = item.find("img", class_="s-image")
        pricing = item.select_one('.s-price-instructions-style') or item
        price = amazon_price(pricing)

        if title_tag and price:
            products.append(
                {
                    "name": title_tag.text.strip(),
                    "price": price,
                    "store": "Amazon",
                    "url": urljoin("https://www.amazon.com.br", link_tag["href"]) if link_tag else "",
                    "brand": "Amazon",
                    "category": product_name,
                    "image_url": image_tag.get("src") if image_tag else None,
                    **amazon_installments(pricing, price),
                }
            )

    return products
