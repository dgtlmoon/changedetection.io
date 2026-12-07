#!/usr/bin/env python3
"""Tests for product SKU/MPN/GTIN extraction in Restock & Price mode (#4764)."""
import shutil
import tempfile
import unittest

from changedetectionio.content_fetchers.base import Fetcher
from changedetectionio.processors.restock_diff import Restock
from changedetectionio.processors.restock_diff.plugins.api_state import get_api_watch_processor_state
from changedetectionio.processors.restock_diff.processor import (
    extract_itemprop_availability_safe,
    get_itemprop_availability,
    perform_site_check,
)
from changedetectionio.processors.restock_diff.pure_python_extractor import (
    extract_metadata_pure_python,
    query_price_availability,
)
from changedetectionio.store import ChangeDetectionStore


def _make_product_html(jsonld_body: str) -> str:
    return (
        '<html><head>'
        f'<script type="application/ld+json">{jsonld_body}</script>'
        '</head><body><h1>Widget</h1></body></html>'
    )


class TestRestockSkuExtraction(unittest.TestCase):
    def test_jsonld_identifier_preference_order(self):
        """Preference order must be sku > mpn > gtin* > productID in both extractors."""
        cases = [
            (
                '{"@context":"https://schema.org","@type":"Product","name":"W",'
                '"productID":"PID-1","gtin13":"9780002551328","mpn":"MPN-1","sku":"SKU-1",'
                '"offers":{"@type":"Offer","price":"19.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}',
                'SKU-1',
            ),
            (
                '{"@context":"https://schema.org","@type":"Product","name":"W",'
                '"productID":"PID-1","gtin13":"9780002551328","mpn":"MPN-1",'
                '"offers":{"@type":"Offer","price":"19.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}',
                'MPN-1',
            ),
            (
                '{"@context":"https://schema.org","@type":"Product","name":"W",'
                '"productID":"isbn:9780002551328","gtin13":"9780002551328",'
                '"offers":{"@type":"Offer","price":"19.99","priceCurrency":"EUR","availability":"OutOfStock"}}',
                '9780002551328',
            ),
            (
                '{"@context":"https://schema.org","@type":"Product","name":"W",'
                '"productID":"PID-ONLY",'
                '"offers":{"@type":"Offer","price":"19.99","priceCurrency":"EUR","availability":"InStock"}}',
                'PID-ONLY',
            ),
            # Numeric SKU & @graph wrapping
            (
                '{"@context":"https://schema.org","@graph":['
                '{"@type":"WebSite","name":"Shop"},'
                '{"@type":"Product","name":"W","sku":123456,'
                '"offers":{"@type":"Offer","price":29.5,"priceCurrency":"USD","availability":"https://schema.org/InStock"}}]}',
                '123456',
            ),
            # SKU on nested Offer when Product itself has none
            (
                '{"@context":"https://schema.org","@type":["Product","IndividualProduct"],"name":"W",'
                '"offers":{"@type":"Offer","sku":"OFFER-SKU-9","price":"49.00","priceCurrency":"USD","availability":"https://schema.org/InStock"}}',
                'OFFER-SKU-9',
            ),
        ]

        for jsonld_body, expected_sku in cases:
            html = _make_product_html(jsonld_body)
            pure = query_price_availability(extract_metadata_pure_python(html))
            extruct_val = get_itemprop_availability(html)
            safe_val = extract_itemprop_availability_safe(html)

            self.assertEqual(pure.get('sku'), expected_sku, f"pure_python failed for {jsonld_body}")
            self.assertEqual(extruct_val.get('sku'), expected_sku, f"extruct failed for {jsonld_body}")
            self.assertEqual(safe_val.get('sku'), expected_sku, f"safe failed for {jsonld_body}")

    def test_microdata_identifier_extraction_and_preference(self):
        html_meta = """
        <div itemscope itemtype="https://schema.org/Product">
            <h1 itemprop="name">Camera</h1>
            <meta itemprop="productID" content="PID-99">
            <meta itemprop="gtin13" content="4006381333931">
            <meta itemprop="mpn" content="MPN-77">
            <span itemprop="sku"> CAM-42 </span>
            <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="priceCurrency" content="USD">
                <span itemprop="price">499.00</span>
                <link itemprop="availability" href="https://schema.org/InStock">
            </div>
        </div>
        """
        pure = query_price_availability(extract_metadata_pure_python(html_meta))
        extruct_val = get_itemprop_availability(html_meta)
        self.assertEqual(pure.get('sku'), 'CAM-42')
        self.assertEqual(extruct_val.get('sku'), 'CAM-42')

        html_gtin_fallback = """
        <div itemscope itemtype="https://schema.org/Product">
            <span itemprop="gtin12">012345678905</span>
            <span itemprop="productID">FALLBACK-ID</span>
            <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
                <meta itemprop="price" content="15.00">
                <link itemprop="availability" href="https://schema.org/InStock">
            </div>
        </div>
        """
        self.assertEqual(query_price_availability(extract_metadata_pure_python(html_gtin_fallback)).get('sku'), '012345678905')
        self.assertEqual(get_itemprop_availability(html_gtin_fallback).get('sku'), '012345678905')


class TestRestockSkuNoChangeDetection(unittest.TestCase):
    def setUp(self):
        self.test_datastore_path = tempfile.mkdtemp()
        self.store = ChangeDetectionStore(
            datastore_path=self.test_datastore_path,
            include_default_watches=False,
        )

    def tearDown(self):
        self.store.stop_thread = True
        shutil.rmtree(self.test_datastore_path, ignore_errors=True)

    def _run_check(self, uuid, html):
        watch = self.store.data['watching'][uuid]
        proc = perform_site_check(self.store, uuid)
        proc.fetcher = Fetcher()
        proc.fetcher.content = html
        proc.fetcher.headers = {'Content-Type': 'text/html'}
        proc.fetcher.status_code = 200
        proc.fetcher.instock_data = None
        proc.fetcher.backend_name = None
        proc.fetcher.screenshot = None
        proc.fetcher.xpath_data = None
        return proc.run_changedetection(watch)

    def test_adding_or_changing_sku_does_not_trigger_change_and_keeps_snapshot_identical(self):
        """Adding a SKU to an already-watched page (or changing it later) stores the SKU
        without recording a change, changing last_changed, or altering snapshot_content/md5."""
        uuid = self.store.add_watch(url='https://example.com/widget', extras={'processor': 'restock_diff'})
        watch = self.store.data['watching'][uuid]

        html_no_sku = _make_product_html(
            '{"@context":"https://schema.org","@type":"Product","name":"Widget",'
            '"offers":{"@type":"Offer","price":"25.00","priceCurrency":"USD","availability":"https://schema.org/InStock"}}'
        )
        changed1, update1, snapshot1 = self._run_check(uuid, html_no_sku)
        self.assertIsNone(update1['restock'].get('sku'))
        self.store.update_watch(uuid=uuid, update_obj=update1)
        watch.save_history_blob(contents=snapshot1, timestamp=1700000000, snapshot_id=update1['previous_md5'])
        initial_last_changed = watch.last_changed
        initial_history_n = watch.history_n
        initial_md5 = watch.get('previous_md5')

        # Now the retailer adds a SKU to the JSON-LD without changing price or availability
        html_with_sku = _make_product_html(
            '{"@context":"https://schema.org","@type":"Product","name":"Widget","sku":"WDG-001",'
            '"offers":{"@type":"Offer","price":"25.00","priceCurrency":"USD","availability":"https://schema.org/InStock"}}'
        )
        changed2, update2, snapshot2 = self._run_check(uuid, html_with_sku)
        self.assertFalse(changed2, "First-time SKU detection must not trigger a change")
        self.assertEqual(update2['restock'].get('sku'), 'WDG-001')
        self.assertEqual(snapshot2, snapshot1, "SKU must stay out of the restock snapshot text")
        self.assertEqual(update2['previous_md5'], initial_md5, "SKU must stay out of the restock snapshot hash")
        self.store.update_watch(uuid=uuid, update_obj=update2)
        self.assertEqual(watch['restock']['sku'], 'WDG-001')
        self.assertEqual(watch.last_changed, initial_last_changed)
        self.assertEqual(watch.history_n, initial_history_n)

        # Later SKU change also does not trigger a change
        html_new_sku = _make_product_html(
            '{"@context":"https://schema.org","@type":"Product","name":"Widget","sku":"WDG-002",'
            '"offers":{"@type":"Offer","price":"25.00","priceCurrency":"USD","availability":"https://schema.org/InStock"}}'
        )
        changed3, update3, snapshot3 = self._run_check(uuid, html_new_sku)
        self.assertFalse(changed3, "Changing SKU must not trigger a change")
        self.assertEqual(update3['restock'].get('sku'), 'WDG-002')
        self.assertEqual(snapshot3, snapshot1)
        self.assertEqual(update3['previous_md5'], initial_md5)
        self.store.update_watch(uuid=uuid, update_obj=update3)
        self.assertEqual(watch['restock']['sku'], 'WDG-002')
        self.assertEqual(watch.last_changed, initial_last_changed)

        # Notification token & REST API state expose the SKU
        tokens = watch.extra_notification_token_values()
        self.assertEqual(tokens['restock']['sku'], 'WDG-002')
        placeholders = dict(watch.extra_notification_token_placeholder_info())
        self.assertIn('restock.sku', placeholders)

        api_state = get_api_watch_processor_state(watch, 'restock_diff', 'detail')
        self.assertEqual(api_state['sku'], 'WDG-002')

    def test_sku_notification_token_and_openapi_schema(self):
        """{{restock.sku}} renders safely (with or without a SKU) and OpenAPI schema documents sku."""
        from changedetectionio.api import build_merged_spec_dict
        from changedetectionio.forms import ValidateJinja2Template
        from changedetectionio.jinja2_custom import render as jinja_render
        from changedetectionio.notification_service import NotificationContextData

        class _Field:
            def __init__(self, data):
                self.data = data

        ValidateJinja2Template()(None, _Field("SKU: {{ restock.sku }}"))
        self.assertEqual(jinja_render(template_str="SKU={{ restock.sku }}", **NotificationContextData()), "SKU=")
        ctx_with_sku = NotificationContextData(restock={'sku': 'ABC-999', 'price': 10.0, 'in_stock': True})
        self.assertEqual(jinja_render(template_str="SKU={{ restock.sku }}", **ctx_with_sku), "SKU=ABC-999")

        spec = build_merged_spec_dict()
        state_props = spec['components']['schemas']['processor_state_restock_diff']['properties']
        self.assertIn('sku', state_props)
        self.assertEqual(state_props['sku']['type'], ['string', 'null'])

    def test_pre_upgrade_watch_backfills_sku_when_html_unchanged(self):
        """A watch saved before SKU support existed should populate sku on its first check
        even if the raw page HTML has not changed, with no change detected."""
        html_with_sku = _make_product_html(
            '{"@context":"https://schema.org","@type":"Product","name":"Widget","sku":"UPG-999",'
            '"offers":{"@type":"Offer","price":"50.00","priceCurrency":"USD","availability":"https://schema.org/InStock"}}'
        )
        uuid = self.store.add_watch(
            url='https://example.com/upgrade-widget',
            extras={
                'processor': 'restock_diff',
                # Simulate pre-SKU watch.json (no 'sku' key in stored restock dict)
                'restock': {'in_stock': True, 'price': 50.0, 'currency': 'USD', 'last_price': None},
            },
        )
        watch = self.store.data['watching'][uuid]
        # Pre-seed the raw content checksum so raw_changed is False on next check
        proc_seed = perform_site_check(self.store, uuid)
        proc_seed.fetcher = Fetcher()
        proc_seed.fetcher.content = html_with_sku
        proc_seed.update_last_raw_content_checksum(proc_seed.get_raw_document_checksum())

        # Reload watch simulating restart after upgrade
        from changedetectionio.processors.restock_diff import Watch as RestockWatch
        reloaded = RestockWatch(
            datastore_path=self.test_datastore_path,
            __datastore=self.store,
            default={
                **dict(watch),
                'restock': {'in_stock': True, 'price': 50.0, 'currency': 'USD', 'last_price': None},
            },
        )
        self.store.data['watching'][uuid] = reloaded

        changed, update_obj, _ = self._run_check(uuid, html_with_sku)
        self.assertFalse(changed)
        self.assertEqual(update_obj['restock']['sku'], 'UPG-999')
        self.assertFalse(reloaded._sku_backfill_needed)


if __name__ == '__main__':
    unittest.main()
