import unittest
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from crawlers.paged_discovery import fetch_search_page, search_url
from database import Base
from models.product import ScrapeCursor
from services.product_resolver import ProductIdentity
from services.precise_extraction import run_precise_extraction, _persist_observations
from services.scrape_pagination import _advance, discover_html_pages
from services.specialty_search_index import covered_description_page, _include_shopify_variants


class DiscoveryAccelerationTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.identity = ProductIdentity(sku='W10531315', model='W10531315', name='Sensor original W10531315')

    def test_late_stockout_is_retained_across_rounds(self):
        host = 'https://www.goldservice.com.br'
        term = self.identity.name
        first = search_url('gold_service', term)
        second = first + '&pagina=2'
        other = {'name': 'Outro sensor', 'url': host + '/outro'}
        late = {'name': term, 'url': host + '/sensor-w10531315', 'availability': 'out_of_stock'}
        index = ({'/outro', '/sensor-w10531315'}, {'W10531315': {'/sensor-w10531315'}})
        response = {search_url('gold_service', self.identity.sku): ([], None, True),
                    first: ([other], second, True), second: ([late], None, True)}
        start = datetime.utcnow()
        with patch('services.specialty_search_index._load_index', return_value=index), patch(
                'services.scrape_pagination.fetch_search_page', side_effect=lambda _, url, *a, **kw: response[url]):
            def run():
                return discover_html_pages(self.db, self.identity, {'key': 'gold_service'}, 5, {'collection_after': start})
            self.assertEqual(run(), [other])
            self.db.commit()
            self.assertEqual(run(), [late])
            self.assertEqual(run(), [])

    def test_incomplete_index_extra_identifier_and_title_only_match_keep_search_open(self):
        card = {'name': self.identity.name, 'url': 'https://www.goldservice.com.br/renomeado'}
        with patch('services.specialty_search_index._load_index', side_effect=ValueError):
            self.assertFalse(covered_description_page('gold_service', self.identity, self.identity.name, [card], [], 5))
        with patch('services.specialty_search_index._load_index', return_value=({'/renomeado'}, {})):
            self.assertFalse(covered_description_page('gold_service', self.identity, self.identity.name, [card], [], 5))
        alt = ProductIdentity(sku=self.identity.sku, name=self.identity.name, ean='7891234567890')
        with patch('services.specialty_search_index._load_index') as load:
            self.assertFalse(covered_description_page('gold_service', alt, alt.name, [card], [], 5))
            load.assert_not_called()

    def test_exact_search_can_verify_hidden_variant_broad_numeric_description_does_not_probe_every_pdp(self):
        html = '<product-card><a class="product-card-title" href="/products/prateleira">Prateleira</a></product-card>'
        for query, provisional in [('326063836', True), ('Prateleira da porta 326063836 326063836', False)]:
            url = search_url('mg_parts', query)
            with self.subTest(query=query), patch('crawlers.paged_discovery._fetch_html', return_value=(BeautifulSoup(html, 'html.parser'), url)):
                cards, _, ok = fetch_search_page('mg_parts', url)
                self.assertTrue(ok)
                self.assertEqual(len(cards), 1)
                self.assertEqual(bool(cards[0].get('_requires_pdp_verification')), provisional)

    def test_catalog_checks_hidden_codes_and_requires_all_sitemap_products(self):
        products = [{'handle': 'compressor-emr', 'title': 'Compressor', 'variants': [{'sku': 'W11647660'}]},
                    {'handle': 'brinde', 'title': 'Brinde', 'variants': [{'sku': '7'}]}]
        response = Mock(status_code=200)
        response.json.return_value = {'products': products}
        session = Mock()
        session.get.side_effect = lambda *a, **kw: nullcontext(response)
        paths = {'/products/compressor-emr'}
        codes = {}
        _include_shopify_variants(session, 'www.mgparts.com.br', paths, codes, 5)
        self.assertEqual(codes['W11647660'], {'/products/compressor-emr'})
        self.assertIn('/products/brinde', paths)
        with self.assertRaises(ValueError):
            _include_shopify_variants(session, 'www.mgparts.com.br', {'/products/ausente'}, {}, 5)

    def test_published_freight_calculator_receives_selected_product_and_cep(self):
        from services.offer_enrichment import _loja_integrada_shipping
        session = Mock()
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = [{'price': 18.40, 'deliveryTime': '5', 'name': 'PAC'}]
        url = 'https://www.goldservice.com.br/refil-w11199342'
        html = "var PRODUTO_ID = '403391570'; var URL_PRODUTO_FRETE_CALCULAR = '/carrinho/frete';"
        result = _loja_integrada_shipping(session, None, html, url, '30130003')
        self.assertEqual((result['shipping_cost'], result['delivery_max_days']), (18.4, 5))
        req = session.get.call_args
        self.assertEqual(req.args[0], 'https://www.goldservice.com.br/carrinho/frete')
        self.assertEqual(req.kwargs['params'], {'produto_id':'403391570', 'quantidade':1, 'cep':'30130003'})
        self.assertNotIn('User-Agent', req.kwargs['headers'])
        self.assertEqual(_loja_integrada_shipping(session, None, html.replace('/carrinho/frete', '//outra.example/'), url, '30130003'), {})
        session.get.assert_called_once()

    def test_only_identified_conflicting_results_finish_without_browser(self):
        url = search_url('friolar', self.identity.sku)
        for title, provisional in [('Sensor W10661056', False), ('Sensor de temperatura', True)]:
            html = f'<div id="listagemProdutos"><div class="listagem-item"><a class="nome-produto" href="/sensor">{title}</a></div></div>'
            with self.subTest(title=title), patch('crawlers.paged_discovery._fetch_html', return_value=(BeautifulSoup(html, 'html.parser'), url)):
                items, next_url, ok = fetch_search_page('friolar', url)
                self.assertTrue(ok)
                self.assertIsNone(next_url)
                self.assertEqual([i.get('_requires_pdp_verification') for i in items], [True] if provisional else [])

    def test_dufrio_reads_current_card_cash_price_and_follows_only_enabled_next_page(self):
        url = search_url('dufrio', self.identity.sku)
        self.assertEqual(url, 'https://www.dufrio.com.br/busca?busca=W10531315')
        for disabled, expected in [('', url + '&pg=2'), ('disabled', None)]:
            html = f'''<div class="listing-products"><div class="product-card"><a class="product-card__link" href="/sensor-w10531315.html">
                <h3 class="name-display">Sensor W10531315</h3><s>R$ 12,34</s>
                <p class="prices-display__price-cash"><span>R$ 10,</span><sup>89</sup></p></a></div></div>
                <button aria-label="Próxima página" {disabled}></button>'''
            with patch('crawlers.paged_discovery._fetch_html', return_value=(BeautifulSoup(html, 'html.parser'), url)):
                items, next_url, ok = fetch_search_page('dufrio', url)
                self.assertTrue(ok)
                self.assertEqual(next_url, expected)
                self.assertEqual((items[0]['name'], items[0]['price']), ('Sensor W10531315', 10.89))
        for end, expected in [(24, '&pg=3'), (91, None)]:
            display = f'<div class="view-listing__toolbar"><h2 class="display-results">Exibindo 13-{end} de 91 produtos encontrados</h2></div>'
            page = url + '&pg=2'
            with patch('crawlers.paged_discovery._fetch_html', return_value=(BeautifulSoup(display + html, 'html.parser'), page)):
                self.assertEqual(fetch_search_page('dufrio', page)[1], url + expected if expected else None)

    def test_dufrio_matches_freight_to_cep_method_and_upper_bound(self):
        from services.playwright_fallback import _dufrio_panel_quote
        def row(label, deadline, value):
            return f'''<li class="shipping-options__item"><p class="shipping-options__label">{label}</p>
                <p class="shipping-options__deadline">{deadline}</p><p class="shipping-options__value">{value}</p></li>'''
        html = '<span class="shipping-calculator__title">Entrega para 01001-000</span>' + ''.join([
            row('Retirar na loja', '1 dia', 'R$ 1,00'),
            row('Expressa', '4 dias úteis', 'R$ 30,00'),
            row('Econômica', 'Receba em até 12 dias úteis', 'R$ 17<sup>,89</sup>')])
        self.assertEqual(_dufrio_panel_quote(html, '30130003'), {})
        got = _dufrio_panel_quote(html, '01001000')
        self.assertEqual((got['shipping_cost'], got['shipping_method'], got['delivery_max_days'], got['delivery_days_type']),
                         (17.89, 'Econômica', 12, 'business'))
        self.assertNotIn('delivery_min_days', got)

    def test_dufrio_uses_current_product_cash_price_and_one_seller_identity(self):
        from scrapy.http import HtmlResponse
        from crawlers.base import parse_product_response
        from crawlers.profiles import DEFAULT_PROFILE
        from models.product import ProductSource
        url = 'https://www.dufrio.com.br/sensor-w10531315.html'
        html = '''<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",
            "name":"Sensor W10531315","offers":{"@type":"Offer","price":12.10,"priceCurrency":"BRL"}}
            </script><main class="view-product"><div class="hero-section__purchase"><div class="product-pricing">
            <span class="product-pricing__from-price">R$ 12,34</span>
            <p class="product-pricing__cash-price">R$ 10<sup>,89</sup></p></div></div></main>'''
        response = HtmlResponse(url, body=html.encode(), encoding='utf-8')
        for seller in ('dufrio','Dufrio'):
            source = ProductSource(store='dufrio', url=url, seller=seller)
            result = parse_product_response(response, source, self.identity, DEFAULT_PROFILE)
            self.assertEqual([(r['seller'], r['price'], r['cash_price']) for r in result['items']],
                             [('Dufrio', 10.89, 10.89)])

    def test_external_index_cannot_suspend_marketplace_or_mark_its_login_recovered(self):
        for status, success in [('BLOCKED', False), ('TIMEOUT', False), ('OK', True)]:
            url = 'https://www.bing.com/search?q=sku'
            cursor = ScrapeCursor(kind='indexed_search', sku=self.identity.sku, store='shopee', key='bing', initial_url=url)
            def fetch(url, diagnostics, use_browser=False):
                diagnostics['status'] = status
                return [], None, use_browser and success
            with self.subTest(status=status), patch('services.scrape_pagination.browser_available', return_value=True), patch(
                    'services.scrape_pagination.record_browser_result'), patch('services.marketplace_intervention.require_access') as login, patch(
                    'services.marketplace_intervention.defer_access') as defer, patch('services.marketplace_intervention.record_transport_recovery') as recover:
                _advance(cursor, url, fetch, {})
                login.assert_not_called()
                defer.assert_not_called()
                recover.assert_not_called()
                self.assertEqual(bool(cursor.completed), success)

    def test_queue_commits_observations_before_deferring_summary_to_final_round(self):
        from services.scraper_service import _cached_sku_observations
        from models.product import PriceHistory
        sku = self.identity.sku
        store = 'friolar'
        started = datetime.utcnow()
        offer = {'sku': sku, 'name': self.identity.name, 'source': 'Friolar', 'store': 'Friolar',
                 'price': 22.3, 'category': None, 'image_url': None, 'url': 'https://www.friolarpecas.com.br/sensor-w10531315'}
        def discover(db, *args, **kwargs):
            cursor = db.query(ScrapeCursor).filter_by(sku=sku).first()
            if cursor:
                cursor.completed = True
            else:
                db.add(ScrapeCursor(sku=sku, store=store, kind='search', key=sku,
                                    next_url=search_url(store, sku), completed=False, last_checked_at=datetime.utcnow(),
                                    last_attempted_at=datetime.utcnow(), last_status='OK'))
            db.commit()
            return []
        def collect(db, identity, sources, *args, **kwargs):
            from services.product_sources import mark_source_result
            for source in sources:
                mark_source_result(source, 'OK')
            return ([offer] if not sources else []), set()
        with patch('services.precise_extraction._discover_store', side_effect=discover), patch(
                'services.precise_extraction._collect_sources', side_effect=collect), patch(
                'services.scraper_service._cached_sku_observations', wraps=_cached_sku_observations) as observations:
            opts = dict(stores=[store], collection_after=started, compact_partial=True)
            checkpoint = run_precise_extraction(sku, self.db, **opts)
            self.assertTrue(checkpoint['checkpoint_only'])
            observations.assert_not_called()
            self.assertAlmostEqual(self.db.query(PriceHistory).one().price, 22.3)
            final = run_precise_extraction(sku, self.db, resume=True, **opts)
            self.assertFalse(final['more_work'])
            self.assertEqual(len(final['results']), 1)
            self.assertAlmostEqual(final['results'][0]['current_price'], 22.3)
            observations.assert_called_once()

    def test_concurrent_precise_batches_preserve_every_observation(self):
        from threading import Barrier
        with TemporaryDirectory() as tmp:
            engine = create_engine('sqlite:///' + (Path(tmp) / 'parallel.db').as_posix())
            try:
                with engine.begin() as conn:
                    conn.exec_driver_sql('PRAGMA journal_mode=WAL')
                    conn.exec_driver_sql('CREATE TABLE observed (sku INTEGER PRIMARY KEY)')
                barrier = Barrier(6, timeout=10)
                def save(item, db):
                    db.execute(text('SELECT COUNT(*) FROM observed')).scalar_one()
                    db.execute(text('INSERT INTO observed VALUES (:sku)'), item)
                    return 1
                def worker(group):
                    with Session(engine) as session:
                        barrier.wait()
                        return _persist_observations(session, [{'sku': group*8+i} for i in range(8)], save)
                with ThreadPoolExecutor(max_workers=6) as pool:
                    self.assertEqual(list(pool.map(worker, range(6))), [(8, 8, 0)] * 6)
                with engine.connect() as conn:
                    self.assertEqual(conn.exec_driver_sql('SELECT COUNT(*) FROM observed').scalar_one(), 48)
            finally:
                engine.dispose()
