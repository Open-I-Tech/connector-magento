# pylint: disable=protected-access
"""R-P5, R-P6: prices and promotions read per store view, kept in the native
pricelist of the view, with the dates of the promotions."""

from datetime import datetime
from unittest import mock

from freezegun import freeze_time

from odoo.tests import tagged

from .common import FakeResponse, MagentoCase, fake_site


def base(*prices):
    return FakeResponse(
        200,
        [
            {"sku": sku, "store_id": store, "price": price}
            for sku, store, price in prices
        ],
    )


def special(*prices):
    return FakeResponse(
        200,
        [
            {
                "sku": sku,
                "store_id": store,
                "price": price,
                "price_from": start,
                "price_to": end,
            }
            for sku, store, price, start, end in prices
        ],
    )


@tagged("post_install", "-at_install")
class TestPrices(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Pricelist = cls.env["product.pricelist"]
        cls.list_fr = Pricelist.create({"name": "Site FR"})
        cls.list_de = Pricelist.create({"name": "Site DE"})
        View = cls.env["magento.store.view"]
        cls.view_fr = View.create(
            {
                "backend_id": cls.backend.id,
                "magento_id": 1,
                "code": "avosdim_fr",
                "website_id": 1,
                "pricelist_id": cls.list_fr.id,
            }
        )
        cls.view_de = View.create(
            {
                "backend_id": cls.backend.id,
                "magento_id": 5,
                "code": "avosdim_de",
                "website_id": 3,
                "pricelist_id": cls.list_de.id,
            }
        )
        cls.view_en = View.create(
            {
                "backend_id": cls.backend.id,
                "magento_id": 7,
                "code": "avosdim_en",
                "website_id": 4,
            }
        )
        Product = cls.env["product.product"]
        cls.hook = Product.create(
            {"name": "Hook", "default_code": "004383", "list_price": 55.0}
        )
        cls.blind = Product.create(
            {"name": "Blind", "default_code": "005410", "list_price": 300.0}
        )
        SiteProduct = cls.env["magento.product"]
        cls.site_hook = SiteProduct.create(
            {
                "backend_id": cls.backend.id,
                "sku": "004383",
                "product_id": cls.hook.id,
                "website_ids": "1,3",
            }
        )
        cls.site_blind = SiteProduct.create(
            {
                "backend_id": cls.backend.id,
                "sku": "005410",
                "product_id": cls.blind.id,
                "website_ids": "1",
            }
        )
        cls.site_products = cls.site_hook | cls.site_blind

    def _read(self, base_answer, special_answer=None):
        with fake_site(base_answer, special_answer or special()) as site:
            refusals = self.backend._magento_update_prices(self.site_products)
        return site, refusals

    def _price(self, pricelist, product, when):
        return pricelist._get_product_price(product, 1.0, date=when)

    def _items(self, pricelist=None):
        domain = [("magento_store_view_id", "!=", False)]
        if pricelist:
            domain.append(("pricelist_id", "=", pricelist.id))
        return self.env["product.pricelist.item"].search(domain)

    # -- R-P5 ----------------------------------------------------------------

    def test_r_p5_prices_are_read_in_one_call_per_kind_for_the_lot(self):
        site, refusals = self._read(base(("004383", 0, 49.9), ("005410", 0, 289.0)))
        self.assertFalse(refusals)
        self.assertEqual(len(site.calls), 2)
        self.assertTrue(
            site.calls[0]["url"].endswith("/V1/products/base-prices-information")
        )
        self.assertTrue(
            site.calls[1]["url"].endswith("/V1/products/special-price-information")
        )
        self.assertEqual(site.calls[0]["json"], {"skus": ["004383", "005410"]})

    def test_r_p5_a_price_of_the_default_scope_goes_to_each_site_of_the_product(self):
        self._read(base(("004383", 0, 49.9), ("005410", 0, 289.0)))
        now = datetime(2026, 12, 23, 12)
        self.assertEqual(self._price(self.list_fr, self.hook, now), 49.9)
        self.assertEqual(self._price(self.list_de, self.hook, now), 49.9)
        self.assertEqual(self._price(self.list_fr, self.blind, now), 289.0)

    def test_r_p5_the_price_of_a_store_view_wins_over_the_default_scope(self):
        self._read(base(("004383", 0, 49.9), ("004383", 5, 52.5)))
        now = datetime(2026, 12, 23, 12)
        self.assertEqual(self._price(self.list_fr, self.hook, now), 49.9)
        self.assertEqual(self._price(self.list_de, self.hook, now), 52.5)

    def test_r_p6_an_article_without_price_on_the_site_of_the_customer_is_at_0(self):
        """Q3: never the price of another site, nor the sale price."""
        self._read(base(("004383", 0, 49.9), ("005410", 0, 289.0)))
        now = datetime(2026, 12, 23, 12)
        # The blind is not on the website of the DE view.
        self.assertEqual(self._price(self.list_de, self.blind, now), 0.0)
        empty = self._items(self.list_de).filtered(
            lambda item: item.magento_price_kind == "empty"
        )
        self.assertEqual(empty.applied_on, "3_global")
        self.assertEqual((empty.compute_price, empty.fixed_price), ("fixed", 0.0))

    def test_r_p5_a_store_view_without_pricelist_is_not_read(self):
        self._read(base(("004383", 0, 49.9), ("004383", 7, 45.0)))
        self.assertFalse(
            self._items().filtered(
                lambda item: item.magento_store_view_id == self.view_en
            )
        )

    def test_t37_a_promotion_starts_and_ends_on_its_dates(self):
        """Promotion on the DE site from the 10th to the 15th: price on the
        9th, the 12th and the 16th (Q4: whole days, time of Paris)."""
        self._read(
            base(("004383", 0, 49.9)),
            special(("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        list_de, hook = self.list_de, self.hook
        self.assertEqual(self._price(list_de, hook, datetime(2027, 1, 9, 12)), 49.9)
        # 10th at 0:00 in Paris is the 9th at 23:00 UTC.
        self.assertEqual(
            self._price(list_de, hook, datetime(2027, 1, 9, 23, 0, 1)), 39.9
        )
        self.assertEqual(self._price(list_de, hook, datetime(2027, 1, 12, 12)), 39.9)
        self.assertEqual(
            self._price(list_de, hook, datetime(2027, 1, 15, 22, 59)), 39.9
        )
        # 16th at 0:30 in Paris is the 15th at 23:30 UTC: over.
        self.assertEqual(
            self._price(list_de, hook, datetime(2027, 1, 15, 23, 30)), 49.9
        )
        self.assertEqual(self._price(list_de, hook, datetime(2027, 1, 16, 12)), 49.9)
        self.assertEqual(
            self._price(self.list_fr, hook, datetime(2027, 1, 12, 12)), 49.9
        )

    def test_r_p5_a_promotion_without_end_lasts(self):
        self._read(
            base(("004383", 0, 49.9)),
            special(("004383", 0, 39.9, "2027-01-10 00:00:00", None)),
        )
        promotion = self._items(self.list_fr).filtered(
            lambda item: item.magento_price_kind == "special"
        )
        self.assertTrue(promotion.date_start)
        self.assertFalse(promotion.date_end)

    # -- R-G6: the change only -----------------------------------------------

    def test_a_second_reading_without_change_writes_nothing(self):
        self._read(
            base(("004383", 0, 49.9)),
            special(("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        before = self._items().ids
        Item = type(self.env["product.pricelist.item"])
        with (
            mock.patch.object(Item, "write", autospec=True) as write,
            mock.patch.object(Item, "create", autospec=True) as create,
            mock.patch.object(Item, "unlink", autospec=True) as unlink,
        ):
            self._read(
                base(("004383", 0, 49.9)),
                special(
                    ("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")
                ),
            )
        write.assert_not_called()
        create.assert_not_called()
        unlink.assert_not_called()
        self.assertEqual(self._items().ids, before)

    def test_a_changed_price_is_written_in_place(self):
        self._read(base(("004383", 0, 49.9)))
        item = self._items(self.list_fr).filtered(
            lambda i: i.magento_price_kind == "base"
        )
        self._read(base(("004383", 0, 47.0)))
        self.assertTrue(item.exists())
        self.assertEqual(item.fixed_price, 47.0)

    def test_a_promotion_gone_from_the_site_is_removed(self):
        self._read(
            base(("004383", 0, 49.9)),
            special(("004383", 0, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        self._read(base(("004383", 0, 49.9)))
        self.assertFalse(
            self._items().filtered(lambda item: item.magento_price_kind == "special")
        )

    def test_a_price_back_after_a_promotion_does_not_hide_the_promotion(self):
        """The rule of the promotion must stay before the rule of the price:
        Odoo takes the newest rule first."""
        self._read(
            base(("004383", 5, 49.9)),
            special(("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        self._read(
            base(("005410", 0, 289.0)),
            special(("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        self._read(
            base(("004383", 5, 49.9)),
            special(("004383", 5, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        self.assertEqual(
            self._price(self.list_de, self.hook, datetime(2027, 1, 12, 12)), 39.9
        )

    def test_a_price_gone_from_the_site_leaves_the_article_at_0(self):
        self._read(base(("004383", 0, 49.9)))
        self._read(base())
        now = datetime(2026, 12, 23, 12)
        self.assertEqual(self._price(self.list_fr, self.hook, now), 0.0)

    def test_an_article_no_longer_linked_loses_its_prices(self):
        self._read(base(("004383", 0, 49.9)))
        self.site_hook.product_id = False
        self._read(base(("004383", 0, 49.9)))
        self.assertFalse(
            self._items().filtered(lambda item: item.product_id == self.hook)
        )

    def test_a_rule_entered_by_hand_is_left_alone(self):
        hand = self.env["product.pricelist.item"].create(
            {
                "pricelist_id": self.list_fr.id,
                "applied_on": "0_product_variant",
                "product_id": self.blind.id,
                "compute_price": "fixed",
                "fixed_price": 10.0,
            }
        )
        self._read(base(("004383", 0, 49.9)))
        self.assertTrue(hand.exists())
        self.assertEqual(hand.fixed_price, 10.0)

    # -- R-G5 ----------------------------------------------------------------

    def test_a_refused_lot_changes_nothing_and_is_told(self):
        self._read(base(("004383", 0, 49.9)))
        site, refusals = self._read(
            FakeResponse(400, {"message": "Requested products don't exist: 005410"})
        )
        self.assertIn("005410", refusals[0])
        self.assertEqual(len(site.calls), 1)
        now = datetime(2026, 12, 23, 12)
        self.assertEqual(self._price(self.list_fr, self.hook, now), 49.9)

    # -- Review 1 ------------------------------------------------------------

    def test_q4_a_promotion_over_is_removed(self):
        with freeze_time("2027-01-20 12:00:00"):
            self._read(
                base(("004383", 0, 49.9)),
                special(
                    ("004383", 0, 39.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")
                ),
            )
        self.assertFalse(
            self._items().filtered(lambda item: item.magento_price_kind == "special")
        )

    def test_a_special_price_above_the_price_is_not_a_promotion(self):
        """Magento sells at the lower of the two."""
        self._read(
            base(("004383", 0, 49.9)),
            special(("004383", 0, 59.9, "2027-01-10 00:00:00", "2027-01-15 00:00:00")),
        )
        self.assertEqual(
            self._price(self.list_fr, self.hook, datetime(2027, 1, 12, 12)), 49.9
        )

    def test_the_rules_of_the_connector_are_not_copied_with_their_pricelist(self):
        self._read(base(("004383", 0, 49.9)))
        copy = self.list_fr.copy()
        self.assertTrue(copy.item_ids)
        self.assertFalse(copy.item_ids.filtered("magento_store_view_id"))
        self.assertFalse(copy.item_ids.filtered("magento_price_kind"))
