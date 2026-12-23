# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# pylint: disable=protected-access
"""Reading the orders of the site, its customers, and the invoice of a paid
order: the calls only, without any rule of an integrator."""

from datetime import datetime

from ..client import MagentoDataError
from .common import FakeResponse, MagentoCase, fake_site


class TestOrders(MagentoCase):
    def test_read_an_order_by_its_internal_number(self):
        with fake_site(
            FakeResponse(200, {"entity_id": 12, "increment_id": "A1"})
        ) as site:
            order = self.backend._magento_read_order(12)
        self.assertEqual(order["increment_id"], "A1")
        self.assertEqual(site.calls[0]["method"], "GET")
        self.assertTrue(site.calls[0]["url"].endswith("/rest/all/V1/orders/12"))

    def test_find_an_order_by_its_number(self):
        with fake_site(
            FakeResponse(
                200,
                {"items": [{"entity_id": 12, "increment_id": "A1"}], "total_count": 1},
            ),
        ) as site:
            order = self.backend._magento_find_order("A1")
        self.assertEqual(order["entity_id"], 12)
        params = site.calls[0]["params"]
        self.assertEqual(
            params["searchCriteria[filterGroups][0][filters][0][field]"],
            "increment_id",
        )
        self.assertEqual(
            params["searchCriteria[filterGroups][0][filters][0][value]"], "A1"
        )
        self.assertEqual(
            params["searchCriteria[filterGroups][0][filters][0][conditionType]"], "eq"
        )

    def test_an_order_not_found_by_its_number_is_none(self):
        with fake_site(FakeResponse(200, {"items": [], "total_count": 0})):
            self.assertIsNone(self.backend._magento_find_order("A1"))

    def test_an_unreadable_list_is_a_data_error(self):
        with fake_site(FakeResponse(200, {"nothing": True})):
            with self.assertRaises(MagentoDataError):
                self.backend._magento_find_order("A1")

    def test_search_the_orders_changed_since_a_moment_one_page_at_a_time(self):
        page = {
            "items": [{"entity_id": 1, "increment_id": "A1", "status": "pending"}],
            "total_count": 250,
        }
        with fake_site(FakeResponse(200, page)) as site:
            items, total = self.backend._magento_search_orders(
                [("updated_at", datetime(2026, 12, 23, 9, 30), "gteq")],
                page=2,
                page_size=100,
                fields="entity_id,increment_id,status",
            )
        self.assertEqual(total, 250)
        self.assertEqual(items[0]["increment_id"], "A1")
        params = site.calls[0]["params"]
        self.assertEqual(
            params["searchCriteria[filterGroups][0][filters][0][value]"],
            "2026-12-23 09:30:00",
        )
        self.assertEqual(params["searchCriteria[currentPage]"], 2)
        self.assertEqual(params["searchCriteria[pageSize]"], 100)
        self.assertEqual(params["searchCriteria[sortOrders][0][field]"], "updated_at")
        self.assertEqual(params["searchCriteria[sortOrders][1][field]"], "entity_id")
        self.assertEqual(
            params["fields"],
            "items[entity_id,increment_id,status],total_count",
        )

    def test_two_conditions_are_both_required(self):
        with fake_site(FakeResponse(200, {"items": [], "total_count": 0})) as site:
            self.backend._magento_search_orders(
                [
                    ("created_at", datetime(2026, 12, 16), "gteq"),
                    ("status", "processing,complete", "in"),
                ],
            )
        params = site.calls[0]["params"]
        self.assertEqual(
            params["searchCriteria[filterGroups][1][filters][0][field]"], "status"
        )
        self.assertEqual(
            params["searchCriteria[filterGroups][1][filters][0][conditionType]"], "in"
        )

    def test_read_a_customer(self):
        with fake_site(FakeResponse(200, {"id": 5, "custom_attributes": []})) as site:
            customer = self.backend._magento_read_customer(5)
        self.assertEqual(customer["id"], 5)
        self.assertTrue(site.calls[0]["url"].endswith("/V1/customers/5"))

    def test_invoice_an_order_without_mail(self):
        with fake_site(FakeResponse(200, "77")) as site:
            self.backend._magento_invoice_order(12)
        call = site.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertTrue(call["url"].endswith("/V1/order/12/invoice"))
        self.assertEqual(call["json"], {"capture": True, "notify": False})
