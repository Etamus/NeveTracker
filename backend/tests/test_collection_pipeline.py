from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from services import extraction_resources as resources
from services.product_resolver import ProductIdentity, resolve_candidate
from services.shopee_dom import search_cards


class CollectionPipelineTests(unittest.TestCase):
    def test_listing_aliases_keep_one_real_delivery_service_for_each_destination(self):
        from services.precise_extraction import _merge_marketplace_observations
        base = dict(sku='W10531315', source='Mercado Livre', seller='ABC', price=29, availability='in_stock',
                    url='https://www.mercadolivre.com.br/sensor/p/MLB10?wid=MLB12', destination_zip='01001000')
        paid = dict(base, shipping_cost=9.99, delivery_max_days=8, shipping_method='Normal')
        free = dict(base, shipping_cost=0, delivery_max_days=2, shipping_method='Expressa')
        for pair in ([free, paid], [paid, free]):
            result = _merge_marketplace_observations([*pair, dict(free, destination_zip='30130003'), dict(free, seller='DEF')])
            self.assertEqual(len(result), 3)
            self.assertEqual((result[0]['shipping_cost'], result[0]['delivery_max_days'], result[0]['shipping_method']),
                             (9.99, 8, 'Normal'))
        self.assertEqual(len(_merge_marketplace_observations([
            paid, dict(paid, price=31), dict(paid, url=paid['url']+'#variation=42'),
        ])), 3)

    def test_identical_confirmed_snapshot_is_written_once_per_run_but_changes_survive(self):
        from datetime import datetime, timedelta
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from database import Base
        from models.product import OfferObservation
        from services.observation_writer import persist_observations
        from services.scraper_service import _save_result
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        item = dict(sku='W10531315', name='Sensor W10531315', source='Mercado Livre', store='ABC', price=29,
                    url='https://www.mercadolivre.com.br/p/MLB10?wid=MLB12', _observation_run_start=datetime.utcnow()-timedelta(seconds=1))
        clock = item['_observation_run_start']
        with Session(engine) as db:
            for seconds, (price, fresh) in enumerate([(29,1), (29,0), (30,1), (29,1)], start=1):
                def save(row, session):
                    return _save_result(row, session, observed_at=clock+timedelta(seconds=seconds))
                self.assertEqual(persist_observations(db, [dict(item, price=price)], save)[1], fresh)
            next_run = clock + timedelta(seconds=5)
            self.assertEqual(persist_observations(db, [dict(item, _observation_run_start=next_run)],
                             lambda row, session: _save_result(row, session, observed_at=next_run))[1],1)
            self.assertEqual(persist_observations(db, [dict(item, _observation_run_start=next_run)],
                             lambda row, session: _save_result(row, session, observed_at=next_run+timedelta(seconds=1)))[1],1)
            self.assertEqual(db.query(OfferObservation).count(),5)

    def test_parallel_marketplace_download_is_shared_but_each_seller_is_validated(self):
        from models.product import ProductSource
        from services.precise_extraction import _marketplace_product_results
        url = 'https://www.mercadolivre.com.br/sensor/p/MLB123?wid=MLB100'
        group = {'mercado_livre': [ProductSource(id=i, sku='W10531315', store='mercado_livre',
                                                  seller=s, url=url) for i, s in enumerate(('A','B'), 1)]}
        identity = ProductIdentity(sku='W10531315')
        ctrl = SimpleNamespace(precise_parallel_pages=True, concurrent_requests_per_domain=2, request_timeout_seconds=5)
        def parse(source, product, cep, timeout, *, public_page):
            return {'status':'OK', 'seller':source.seller, 'destination':cep, 'html':public_page['html']}
        with patch('services.mercado_livre_browser.fetch_public_html', return_value={'status':'OK', 'html':'public'}) as http, patch(
                'crawlers.mercado_livre_public.collect_public_product', side_effect=parse), patch(
                'services.marketplace_intervention.suspension', return_value=None):
            for cep in ('01001000', '30130003'):
                result = _marketplace_product_results(group, identity, cep, ctrl)
                self.assertEqual([(r['seller'], r['destination']) for r in result.values()], [('A', cep), ('B', cep)])
            self.assertEqual(http.call_count, 2)

    def test_pair_and_conflicting_host_appliances(self):
        pair = ProductIdentity(
            sku="W10638550",
            model="W10638550",
            name="Combo 2 Filtros de Carvão para Coifa",
        )
        title = "Filtro de Ar de Carvão (Par) W10638550 para Coifa"
        self.assertTrue(resolve_candidate(pair, {"name": title}).accepted)
        self.assertFalse(
            resolve_candidate(
                ProductIdentity(sku=pair.sku, model=pair.sku, name="Filtro de Carvão"),
                {"name": title},
            ).accepted
        )
        valve = ProductIdentity(
            sku="W11344668",
            model="W11344668",
            name="Válvula de Entrada para Lava Louças",
        )
        self.assertFalse(
            resolve_candidate(
                valve, {"name": "Válvula de Entrada W11344668 para Lavadora Brastemp"}
            ).accepted
        )
        self.assertTrue(
            resolve_candidate(
                valve, {"name": "Válvula de Entrada W11344668 para Lava Louças"}
            ).accepted
        )

    def test_appliance_in_compatibility_text_does_not_reject_a_registered_spare(self):
        rows = [
            (
                "W10686100",
                "Controle Eletrônico Bivolt para Geladeira",
                "Placa Potência Geladeira Brastemp W10686100 Bivolt",
            ),
            (
                "W11132264",
                "Trempe para Fogão e Cooktop",
                "Grade Trempe Ferro Fundido Fogão W11132264",
            ),
            (
                "W11510292",
                "Interruptor Duplo para Freezer e Refrigerador",
                "Interruptor Duplo Geladeira W11510292",
            ),
            (
                "W11629019",
                "Recipiente Evaporador para Geladeira",
                "Bandeja Evaporação Geladeira W11629019",
            ),
            (
                "W11109236",
                "Forma de Gelo Smart Ice para Geladeira",
                "Forma de Gelo Conjunto Original W11109236",
            ),
        ]
        for sku, name, title in rows:
            ident = ProductIdentity(sku=sku, model=sku, name=name)
            self.assertTrue(resolve_candidate(ident, {"name": title}).accepted, sku)
            self.assertFalse(
                resolve_candidate(
                    ident, {"name": "Geladeira Brastemp com " + sku}
                ).accepted,
                sku,
            )

    def test_sitemap_reuses_the_same_url_inventory_across_request_timeouts(self):
        from services import manufacturer_pages as site
        from time import monotonic

        with (
            patch.object(site, "_sitemap_cache", {}),
            patch.object(site, "_download_sitemap", return_value=("url",)) as fetch,
        ):
            self.assertEqual(
                site.manufacturer_sitemap("consul", 3.5),
                site.manufacturer_sitemap("consul", 15),
            )
            site.manufacturer_sitemap("brastemp", 15)
            self.assertEqual(fetch.call_count, 2)
            with (
                patch.object(site, "_sitemap_reading", {"midea"}),
                resources.request_deadline(monotonic() + 0.02),
            ):
                with self.assertRaises(TimeoutError):
                    site.manufacturer_sitemap("midea", 15)

    def test_amazon_spider_shares_asin_aliases_but_keeps_merchant_requests(self):
        import asyncio
        from crawlers.scrapy_engine import ProductSourceSpider

        root = 'https://www.amazon.com.br'
        urls = ['/Refil/dp/B0F2GL95CR/ref=sr_1_1', '/dp/B0F2GL95CR', '/dp/B0F2GL95CR?m=MERCHANT']
        sources = [SimpleNamespace(id=index, store='amazon', url=root + url) for index, url in enumerate(urls)]
        spider = ProductSourceSpider(sources, ProductIdentity(sku='W11509387'), {})

        async def requests():
            return [(request.url, request.cb_kwargs['source_id']) async for request in spider.start()]

        self.assertEqual(asyncio.run(requests()), [
            (root + '/dp/B0F2GL95CR', [0, 1]),
            (root + '/dp/B0F2GL95CR?m=MERCHANT', [2]),
        ])

    def test_large_response_cancellation_does_not_publish_late_results(self):
        from scrapy.http import HtmlResponse
        from crawlers.scrapy_engine import ProductSourceSpider

        stop = Event()
        output = {}
        source = SimpleNamespace(
            id=1, store="dufrio", url="https://www.dufrio.com.br/termostato.html"
        )
        spider = ProductSourceSpider(
            [source], ProductIdentity(sku="326006453"), output, stop_requested=stop
        )
        response = HtmlResponse(url=source.url, body=b"a" * (128 * 1024))

        def cancelled(*args, **kwargs):
            stop.set()
            return {"status": "OK"}

        with (
            patch(
                "crawlers.scrapy_engine._parse_off_reactor",
                side_effect=lambda fn, r, ids: fn(r, ids),
            ) as dispatch,
            patch(
                "crawlers.scrapy_engine.parse_product_response", side_effect=cancelled
            ),
        ):
            spider.parse_source(response, 1)
        dispatch.assert_called_once()
        self.assertFalse(output)

    def test_shopee_aliases_share_only_confirmed_same_listing_and_seller(self):
        from services.precise_extraction import _marketplace_product_results
        from models.product import ProductSource

        control = SimpleNamespace(request_timeout_seconds=10)
        identity = ProductIdentity(sku="W11199342", model="W11199342")
        short = "https://shopee.com.br/product/1/2"
        slug = "https://shopee.com.br/Refil-i.1.2"

        def collect(urls, results, sellers=None):
            sources = [
                ProductSource(
                    id=i,
                    sku=identity.sku,
                    store="shopee",
                    url=url,
                    seller=sellers[i] if sellers else "Loja A",
                    shop_id="1",
                    item_id="2",
                )
                for i, url in enumerate(urls)
            ]
            with (
                patch(
                    "services.marketplace_intervention.suspension", return_value=None
                ),
                patch("services.marketplace_intervention.enabled", return_value=True),
                patch(
                    "services.marketplace_session.browser_endpoint", return_value=True
                ),
                patch(
                    "services.shopee_public.collect_account_product",
                    side_effect=results,
                ) as fetch,
            ):
                rows = _marketplace_product_results(
                    {"shopee": sources}, identity, "01001000", control
                )
            return fetch.call_count, rows

        ok = {"status": "OK", "item": {"url": short, "seller": "Loja A", "price": 90,
                                       "destination_zip": "01001000", "shipping_cost": 7.14, "delivery_max_days": 8}}
        calls, rows = collect([short, slug], [ok])
        self.assertEqual(calls, 1)
        self.assertTrue(rows[1]["_same_observation"])
        for urls, first in [
            ([short + "?model_id=10", slug + "?model_id=12"], ok),
            ([short, slug], {"status": "BLOCKED"}),
            (
                [short, slug],
                {
                    "status": "OK",
                    "item": {"url": short + "?model_id=2", "seller": "Loja A"},
                },
            ),
            (
                [short, slug],
                {"status": "OK", "item": {"url": short, "seller": "Loja B"}},
            ),
        ]:
            calls, rows = collect(urls, [first, ok])
            self.assertEqual(calls, 2)
            self.assertNotIn("_same_observation", rows[1])

        control.precise_parallel_pages = True
        named = dict(ok['item'], _published_shop_id='1', shipping_cost=7.14,
                     destination_zip='01001000', delivery_max_days=8)
        for sellers in (['Shopee Loja 1', 'Loja A'], [None, 'Loja A'], ['Loja A', None]):
            calls, rows = collect([short, slug], [dict(ok, item=named)], sellers)
            self.assertEqual(calls, 1)
            self.assertTrue(rows[1]['_same_observation'])
        sellers = [None, 'Loja A']
        for change in ({'destination_zip':'30130003'}, {'delivery_max_days':None}, {'_published_shop_id':'4'}):
            calls, rows = collect([short, slug], [dict(ok, item={**named, **change}), ok], sellers)
            self.assertEqual(calls, 2)

    def test_variation_in_user_shopee_link_survives_both_storage_paths(self):
        from services.product_sources import canonical_source_url
        from services.scraper_service import _offer_url_identity
        from urllib.parse import urlencode

        base = "https://shopee.com.br/Refil-i.1.2"
        url = (
            base
            + "?"
            + urlencode(
                {
                    "extraParams": '{"display_model_id":111,"model_selection_logic":3}',
                    "image_ids": "irrelevant",
                }
            )
        )
        for canonical in (canonical_source_url, _offer_url_identity):
            self.assertNotEqual(canonical(url), canonical(url.replace("111", "222")))
            self.assertNotIn("image_ids", canonical(url))
            self.assertEqual(canonical(canonical(url)), canonical(url))

    def test_catalog_cash_and_installments_use_minimum_sale_quantity(self):
        from services.vtex_public import catalog_offers

        sku = "326006453"
        product = {
            "productName": "Termostato " + sku,
            "productReference": sku,
            "link": "https://www.consul.com.br/termostato/p",
            "items": [
                {
                    "itemId": "1890",
                    "measurementUnit": "un",
                    "unitMultiplier": 5,
                    "sellers": [
                        {
                            "sellerId": "1",
                            "commertialOffer": {
                                "Price": 41.90,
                                "IsAvailable": True,
                                "Installments": [
                                    {
                                        "NumberOfInstallments": 2,
                                        "Value": 20.95,
                                        "TotalValuePlusInterestRate": 41.90,
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        (offer,) = catalog_offers("consul", sku, [product])
        self.assertEqual(
            (offer["price"], offer["installment_value"], offer["installment_price"]),
            (209.5, 104.75, 209.5),
        )
        self.assertIn("venda mínima em un: 5", offer["name"])

    def test_two_sqlite_writers_keep_both_observations(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import Session
        from services.observation_writer import persist_observations

        with TemporaryDirectory() as folder:
            engine = create_engine(
                "sqlite:///" + (Path(folder) / "writer.db").as_posix()
            )
            try:
                with engine.begin() as db:
                    db.execute(text("PRAGMA journal_mode=WAL"))
                    db.execute(text("CREATE TABLE captures (id INTEGER PRIMARY KEY)"))
                gate = Barrier(2)

                def write(value):
                    def save(item, session):
                        session.execute(text("SELECT id FROM captures")).all()
                        sleep(0.03)
                        session.execute(
                            text("INSERT INTO captures VALUES (:id)"),
                            {"id": item["id"]},
                        )
                        return 1

                    with Session(engine) as session:
                        gate.wait(2)
                        return persist_observations(session, [{"id": value}], save)

                with ThreadPoolExecutor(2) as pool:
                    self.assertEqual(
                        list(pool.map(write, [1, 2])), [(1, 1, 0), (1, 1, 0)]
                    )
                with engine.connect() as db:
                    self.assertEqual(
                        db.execute(text("SELECT COUNT(*) FROM captures")).scalar(), 2
                    )
            finally:
                engine.dispose()

    def test_cross_store_requests_transfer_capacity_and_restore_the_parent(self):
        both = Barrier(2)

        def worker(keys):
            outer, inner = keys
            with resources.request_slot(outer):
                both.wait(2)
                with resources.request_slot(inner), resources.request_slot(inner):
                    with resources._condition:
                        self.assertEqual(resources._active[inner], 1)
                        self.assertLessEqual(sum(resources._active.values()), 2)
                with resources._condition:
                    self.assertEqual(resources._active[outer], 1)

        with (
            patch.dict(resources._settings, concurrent_requests_per_domain=1),
            patch.object(resources, "effective_workers", return_value=2),
            ThreadPoolExecutor(2) as pool,
        ):
            list(pool.map(worker, [("a", "b"), ("b", "a")]))
        self.assertEqual(resources.snapshot()["active_requests"], 0)

    def test_cancelled_cross_store_request_releases_both_leases(self):
        cancel = Event()
        with (
            self.assertRaises(resources.ExtractionCancelled),
            resources.cancellation_scope(cancel),
        ):
            with resources.request_slot("a"), resources.request_slot("b"):
                cancel.set()
        self.assertEqual(resources.snapshot()["active_requests"], 0)

    def test_validated_cartridge_and_incompatible_titles(self):
        identity = ProductIdentity(sku="W11199342", model="W11199342", brand="Consul")
        self.assertIn("CIX06AX", identity.search_terms)
        title = "Refil Filtro Consul CIX06AX para Purificador Consul CPB34 CPC31"
        self.assertTrue(resolve_candidate(identity, {"name": title}).accepted)
        for name in (
            "Kit com 3 refis Consul CIX06AX",
            "Purificador Consul CPB34 usa CIX06AX",
            "Refil universal compatível com Consul CIX06AX",
            "Tampa para filtro Consul CIX06AX",
        ):
            self.assertFalse(resolve_candidate(identity, {"name": name}).accepted, name)

    def test_recommendation_is_not_a_successful_search(self):
        link = '<a href="/product/342086228/19100445617"><img alt="Refil Consul CIX06AX"></a>'
        self.assertEqual(
            search_cards("<aside>" + link + "</aside>", search_only=True), []
        )
        self.assertEqual(
            len(
                search_cards(
                    '<div class="shopee-search-item-result__item">' + link + "</div>",
                    search_only=True,
                )
            ),
            1,
        )

    def test_manufacturer_kits_require_the_same_commercial_reference(self):
        from services.vtex_public import catalog_offers

        ident = ProductIdentity(
            sku="W10638550",
            model="W10638550",
            name="Combo 2 Filtros de Carvão para Coifa",
        )
        product = {
            "productName": "Combo 2 Filtros de Carvão para Coifa - W10638550",
            "productReference": "W10638550",
            "link": "https://www.consul.com.br/filtro/p",
            "items": [
                {
                    "itemId": "9",
                    "sellers": [
                        {
                            "sellerId": "1",
                            "commertialOffer": {"Price": 10, "IsAvailable": True},
                        }
                    ],
                }
            ],
        }
        self.assertEqual(
            len(catalog_offers("consul", ident.sku, [product], identity=ident)), 1
        )
        part = ProductIdentity(
            sku="W10866791", model="W10866791", name="Kit de instalação de gás"
        )
        self.assertFalse(
            resolve_candidate(
                part,
                {"model": "CJ-W10866791_2GN", "name": "Kit instalação dupla W10866791"},
            ).accepted
        )

    def test_native_retry_after_is_scoped_to_the_store_and_method(self):
        from services import vtex_public as vtex

        response = SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "120"},
            raise_for_status=lambda: None,
        )
        with (
            patch.dict(vtex._retry_at, clear=True),
            patch.object(vtex, "monotonic", return_value=100),
        ):
            vtex._check_response(response, "consul", "catalog")
            self.assertEqual(vtex._retry_at[("consul", "catalog")], 220)
            with self.assertRaises(RuntimeError):
                vtex._check_capacity("consul", "catalog")
            vtex._check_capacity("consul", "checkout")
            vtex._check_capacity("brastemp", "catalog")

    def test_same_keyword_from_previous_page_does_not_complete_the_cursor(self):
        from services.shopee_session_search import search

        data = {"items": [{"item_basic": {"shopid": 1, "itemid": 2, "name": "Refil"}}]}
        response = {
            "status": "OK",
            "html": "",
            "payloads": [
                {
                    "url": "https://shopee.com.br/api/v4/search/search_items?keyword=SKU&newest=0&limit=60",
                    "data": data,
                }
            ],
        }
        with (
            patch(
                "services.shopee_session_search._validated_tab_search",
                return_value=None,
            ),
            patch("services.marketplace_intervention.enabled", return_value=True),
            patch("services.marketplace_intervention.pending", return_value=None),
            patch("services.marketplace_access.limited", return_value=None),
            patch("services.shopee_page_transport.read_page", return_value=response),
        ):
            items, _, ok = search("https://shopee.com.br/search?keyword=SKU&page=1")
            self.assertFalse(ok)
            self.assertFalse(items)
