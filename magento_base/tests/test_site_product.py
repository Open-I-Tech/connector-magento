# pylint: disable=protected-access
"""Products of the site: read from the site, linked by their reference."""

from unittest import mock

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import FakeResponse, MagentoCase, fake_site


def item(magento_id, sku, type_id="simple", stock_item_id=None):
    data = {"id": magento_id, "sku": sku, "type_id": type_id}
    if stock_item_id:
        data["extension_attributes"] = {"stock_item": {"item_id": stock_item_id}}
    return data


def page(items, total):
    return FakeResponse(200, {"items": items, "total_count": total})


@tagged("post_install", "-at_install")
class TestSiteProduct(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Product = cls.env["product.product"]
        cls.hook = Product.create({"name": "Hook", "default_code": "004383"})
        cls.blind = Product.create({"name": "Blind", "default_code": "005410"})
        cls.twin_a, cls.twin_b = Product.create(
            [
                {"name": "Twin A", "default_code": "TWIN"},
                {"name": "Twin B", "default_code": "TWIN"},
            ]
        )

    def _links(self, active_test=True):
        return (
            self.env["magento.product"]
            .with_context(active_test=active_test)
            .search([("backend_id", "=", self.backend.id)])
        )

    def test_the_products_of_the_site_are_linked_by_their_reference(self):
        with fake_site(
            page(
                [
                    item(7837, "004383", stock_item_id=134205),
                    item(8001, "005410", "virtual"),
                    item(9000, "UNKNOWN"),
                ],
                3,
            )
        ):
            self.backend.action_magento_read_site_products()
        links = self._links()
        self.assertEqual(
            {(link.sku, link.product_id, link.magento_id) for link in links},
            {
                ("004383", self.hook, 7837),
                ("005410", self.blind, 8001),
                ("UNKNOWN", self.env["product.product"], 9000),
            },
        )
        self.assertEqual(
            links.filtered(lambda link: link.sku == "004383").stock_item_id, 134205
        )

    def test_only_the_simple_and_virtual_products_are_read(self):
        with fake_site(page([], 0)) as site:
            self.backend.action_magento_read_site_products()
        params = site.calls[0]["params"]
        filters = {key: value for key, value in params.items() if "filters" in key}
        self.assertIn("simple,virtual", filters.values())
        self.assertIn("in", filters.values())

    def test_a_reference_shared_by_two_articles_is_not_linked(self):
        with fake_site(page([item(1, "TWIN")], 1)):
            self.backend.action_magento_read_site_products()
        self.assertFalse(self._links().product_id)

    def test_the_reference_is_exact(self):
        """R-I14 (BL-16): X0051 on the site does not find 0051."""
        self.env["product.product"].create({"name": "Short", "default_code": "0051"})
        with fake_site(page([item(1, "X0051")], 1)):
            self.backend.action_magento_read_site_products()
        self.assertFalse(self._links().product_id)

    def test_every_page_is_read(self):
        with fake_site(
            page([item(1, "004383")], 3),
            page([item(2, "005410")], 3),
            page([item(3, "OTHER")], 3),
        ) as site:
            self.backend.with_context(
                magento_page_size=1
            ).action_magento_read_site_products()
        self.assertEqual(len(site.calls), 3)
        self.assertEqual(len(self._links()), 3)
        self.assertEqual(
            [call["params"]["searchCriteria[currentPage]"] for call in site.calls],
            [1, 2, 3],
        )

    def test_a_second_reading_updates_and_archives(self):
        with fake_site(page([item(1, "004383"), item(2, "005410")], 2)):
            self.backend.action_magento_read_site_products()
        with fake_site(page([item(1, "004383", stock_item_id=55)], 1)):
            self.backend.action_magento_read_site_products()
        self.assertEqual(self._links().sku, "004383")
        self.assertEqual(self._links().stock_item_id, 55)
        gone = self._links(active_test=False).filtered(
            lambda link: link.sku == "005410"
        )
        self.assertFalse(gone.active)
        # Back on the site: active again, the same row.
        with fake_site(page([item(1, "004383"), item(2, "005410")], 2)):
            self.backend.action_magento_read_site_products()
        self.assertTrue(gone.active)
        self.assertEqual(len(self._links(active_test=False)), 2)

    def test_an_article_created_later_is_linked_at_the_next_reading(self):
        with fake_site(page([item(1, "NEW01")], 1)):
            self.backend.action_magento_read_site_products()
        new = self.env["product.product"].create(
            {"name": "New", "default_code": "NEW01"}
        )
        with fake_site(page([item(1, "NEW01")], 1)):
            self.backend.action_magento_read_site_products()
        self.assertEqual(self._links().product_id, new)

    def test_a_failed_reading_changes_nothing_and_says_what_to_do(self):
        with fake_site(page([item(1, "004383")], 1)):
            self.backend.action_magento_read_site_products()
        with fake_site(page([item(2, "005410")], 2), FakeResponse(503)):
            with self.assertRaises(UserError) as error:
                self.backend.with_context(
                    magento_page_size=1
                ).action_magento_read_site_products()
        self.assertIn(self.backend.name, str(error.exception))
        # Half a reading would archive the products of the missing pages.
        self.assertEqual(self._links().sku, "004383")

    def test_the_reading_says_what_it_found(self):
        with fake_site(page([item(1, "004383"), item(2, "NOPE")], 2)):
            action = self.backend.action_magento_read_site_products()
        message = action["params"]["message"]
        self.assertIn("2", message)
        self.assertIn("NOPE", message)

    # -- relecture 1 ------------------------------------------------------------

    def test_m6_the_pages_are_read_in_a_fixed_order(self):
        with fake_site(page([], 0)) as site:
            self.backend.action_magento_read_site_products()
        params = site.calls[0]["params"]
        self.assertEqual(params["searchCriteria[sortOrders][0][field]"], "entity_id")
        self.assertEqual(params["searchCriteria[sortOrders][0][direction]"], "ASC")

    def test_m6_a_product_read_twice_makes_one_row(self):
        with fake_site(
            page([item(1, "004383"), item(2, "005410")], 3),
            page([item(2, "005410"), item(3, "OTHER")], 3),
        ):
            self.backend.with_context(
                magento_page_size=2
            ).action_magento_read_site_products()
        self.assertEqual(
            sorted(self._links().mapped("sku")), ["004383", "005410", "OTHER"]
        )

    def test_m6_an_incomplete_reading_archives_nothing(self):
        with fake_site(page([item(1, "004383"), item(2, "005410")], 2)):
            self.backend.action_magento_read_site_products()
        # The site says 2 products, but a shift of the pages gives only one.
        with fake_site(page([item(1, "004383")], 2), page([], 2)):
            action = self.backend.with_context(
                magento_page_size=1
            ).action_magento_read_site_products()
        self.assertEqual(len(self._links()), 2)
        self.assertIn("2", action["params"]["message"])

    def test_an_unchanged_product_is_not_written_again(self):
        with fake_site(page([item(1, "004383")], 1)):
            self.backend.action_magento_read_site_products()
        link = self._links()
        with mock.patch.object(
            type(link), "write", autospec=True, side_effect=AssertionError
        ):
            with fake_site(page([item(1, "004383")], 1)):
                self.backend.action_magento_read_site_products()
