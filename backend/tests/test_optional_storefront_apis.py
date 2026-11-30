from concurrent.futures import Future
from threading import local
from unittest import TestCase
from unittest.mock import Mock, patch

from services import extraction_resources as resources, mg_parts_public as mg, vtex_public as vtex
from services.product_resolver import ProductIdentity


class OptionalStorefrontTests(TestCase):
    def setUp(self):
        self.identity = ProductIdentity(sku='W10531315')
        self.url = mg.ORIGIN + '/products/sensor-w10531315'
        self.variant = {'id': 123, 'sku': 'W10531315', 'available': True, 'price': 1611}
        self.product = {'handle': 'sensor-w10531315', 'title': 'Sensor W10531315', 'variants': [self.variant]}

    def test_exact_variant_price_stock_and_identity(self):
        def read(url=None):
            return mg.verified_offer(self.product, url or self.url, self.identity)
        offer = read()['items'][0]
        self.assertEqual(offer['price'], 16.11)
        self.assertEqual(offer['availability'], 'in_stock')
        self.assertNotIn('shipping_cost', offer)
        self.assertIsNone(read(self.url + '?variant=321'))
        self.product['variants'].append({**self.variant, 'id': 321, 'sku': 'OUTRO'})
        self.assertIsNone(read())
        self.assertIsNone(read(self.url + '?variant=321'))
        self.variant['available'] = False
        self.assertIsNone(read(self.url + '?variant=123')['items'][0]['price'])
        self.variant['sku'] = 'OUTRO'
        self.assertIsNone(read(self.url + '?variant=123'))
        self.assertIsNone(read(self.url.replace('mgparts.com.br', 'outro.example')))

    def test_other_currency_and_different_product_are_rejected(self):
        with patch.object(mg, '_local', local()), patch.object(mg, '_read', return_value={'currency': 'USD'}) as read:
            self.assertIsNone(mg.read_product(self.product['handle']))
            read.assert_called_once_with('/cart.js')
        with patch.object(mg, '_local', local()), patch.object(mg, '_read', side_effect=[{'currency': 'BRL'}, {'handle': 'outro'}]):
            self.assertIsNone(mg.read_product(self.product['handle']))

    def test_api_rate_limit_respects_retry_after_across_skus(self):
        from contextlib import nullcontext
        state = local()
        state.session = Mock()
        state.session.get.return_value = nullcontext(Mock(status_code=429, headers={'Retry-After': '120'}))
        with patch.object(mg, '_local', state), patch.object(mg, '_retry_at', 0), patch.object(
                mg, 'monotonic', return_value=1000), patch.object(mg, 'optional_request_slot', return_value=nullcontext(True)):
            self.assertEqual(mg._read('/cart.js'), {})
            self.assertEqual(mg._retry_at, 1120)
            self.assertEqual(mg._read('/products/outro.js'), {})
            state.session.get.assert_called_once()

    def test_shipping_reuses_verified_variant_without_another_product_fetch(self):
        from services.offer_enrichment import _shopify_shipping
        session = Mock()
        session.post.return_value.status_code = 200
        session.get.return_value = Mock(status_code=200, **{'json.return_value': {'shipping_rates': [
            {'name': 'PAC', 'price': '10.50', 'delivery_days': [3, 5]}]}})
        offer = mg.verified_offer(self.product, self.url, self.identity)['items'][0]
        with patch('services.offer_enrichment._postal_state', return_value='SP'):
            result = _shopify_shipping(session, self.url, '01001000', offer['sku'], offer['_shopify_variant'])
        self.assertEqual((result['shipping_cost'], result['delivery_max_days']), (10.5, 5))
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual(session.post.call_args.kwargs['data']['id'], 123)

    def test_supplement_preserves_richer_html_and_rejects_removed_or_wrong_product(self):
        verified = mg.verified_offer(self.product, self.url, self.identity)
        html = {'status': 'OK', 'items': [{'shipping_cost': 9, 'installment_price': 20}]}
        self.assertIs(mg.supplement(html, verified), html)
        for status in ['INVALID_MATCH', 'NOT_FOUND', 'OUT_OF_STOCK']:
            self.assertEqual(mg.supplement({'status': status}, verified)['status'], status)
        for status in ['BLOCKED', 'PARSER_ERROR', 'TIMEOUT']:
            self.assertIs(mg.supplement({'status': status}, verified), verified)

    def test_optional_requests_leave_capacity_for_html_and_ignore_late_results(self):
        with patch.dict(resources._settings, concurrent_requests_per_domain=2), patch.object(resources, 'effective_workers', return_value=2):
            with resources.optional_request_slot('mg_parts') as first, resources.optional_request_slot('mg_parts') as second:
                self.assertTrue(first)
                self.assertFalse(second)
                with resources.request_slot('mg_parts'):
                    self.assertEqual(resources._active['mg_parts'], 2)
        late = Future()
        self.assertEqual(mg.ready_results({'late': late}), {})
        self.assertTrue(late.cancelled())

    def test_midea_requires_complete_search_all_product_details_and_known_offers(self):
        product = {'productId': '42'}
        search = {'products': [product], 'recordsFiltered': 1}
        cases = [
            ({**search, 'recordsFiltered': 2}, None, {'known'}, None),
            (search, [], {'known'}, None),
            (search, [product], {'other'}, None),
            (search, [product], {'other', 'known'}, [product]),
        ]
        for response, details, offers, expected in cases:
            with self.subTest(response=response, details=details, offers=offers), patch.object(vtex, 'Session') as constructor, patch.object(vtex, '_midea_offers', return_value=offers):
                session = constructor.return_value.__enter__.return_value
                session.get.side_effect = [Mock(**{'json.return_value': data}) for data in (response, details)]
                self.assertEqual(vtex._midea_targeted_catalog('MD-RT411FGF01', 3, {'known'}), expected)

    def test_only_repeated_large_families_can_use_targeted_search_and_failure_falls_back(self):
        term = 'MD-RT411FGF01'
        products = [{'productId': str(i)} for i in range(55)]
        with patch.object(vtex, '_midea_coverage', {}), patch.object(vtex, '_midea_offers', return_value={'url'}), patch.object(
                vtex, '_midea_targeted_catalog', side_effect=[None, [products[0]]]) as targeted, patch.object(vtex, 'Session') as constructor:
            def get(_url, params, timeout):
                rows = [] if params['ft'] == term else products[params['_from']:params['_to']+1]
                return Mock(**{'json.return_value': rows})
            constructor.return_value.__enter__.return_value.get.side_effect = get
            self.assertEqual(vtex.catalog('midea', term, supplemental_api=True), products)
            targeted.assert_not_called()
            self.assertEqual(vtex.catalog('midea', term), products)
            targeted.assert_not_called()
            self.assertEqual(vtex.catalog('midea', term, supplemental_api=True), products)
            self.assertEqual(vtex.catalog('midea', term, supplemental_api=True), products[:1])
