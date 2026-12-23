# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Orders of the site: reading one, searching them, reading their customer,
and invoicing a paid order. Only the calls: which orders are imported, and
how, is the business of the module of the integrator."""

from datetime import date, datetime

from odoo import models

from ..client import MagentoDataError

ORDER_SORT = ("updated_at", "entity_id")


def _value(value):
    """A value of a search criterion, as Magento compares it."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)


class MagentoBackend(models.Model):
    _inherit = "magento.backend"

    def _magento_read_order(self, entity_id):
        """The whole order, by its internal number on the site."""
        self.ensure_one()
        order = self._magento_call("GET", f"orders/{int(entity_id)}")
        if not isinstance(order, dict) or not order.get("increment_id"):
            raise MagentoDataError(f"GET orders/{int(entity_id)}: unreadable order")
        return order

    def _magento_search_orders(  # pylint: disable=too-many-arguments
        self,
        conditions,
        page=1,
        page_size=100,
        fields=None,
        sort=ORDER_SORT,
    ):
        """One page of the orders that meet every condition.

        :param conditions: (field, value, condition type) tuples, all required
        :param fields: the fields of each order to read (comma separated), all
            of them when empty
        :return: (orders of the page, number of orders found)
        """
        self.ensure_one()
        params = {
            "searchCriteria[currentPage]": page,
            "searchCriteria[pageSize]": page_size,
        }
        for index, (field, value, condition) in enumerate(conditions):
            prefix = f"searchCriteria[filterGroups][{index}][filters][0]"
            params[f"{prefix}[field]"] = field
            params[f"{prefix}[value]"] = _value(value)
            params[f"{prefix}[conditionType]"] = condition
        for index, field in enumerate(sort):
            params[f"searchCriteria[sortOrders][{index}][field]"] = field
            params[f"searchCriteria[sortOrders][{index}][direction]"] = "ASC"
        if fields:
            params["fields"] = f"items[{fields}],total_count"
        answer = self._magento_call("GET", "orders", params=params)
        if (
            not isinstance(answer, dict)
            or not isinstance(answer.get("items", []), list)
            or "total_count" not in answer
        ):
            raise MagentoDataError("GET orders: unreadable list of orders")
        items = [item for item in answer.get("items") or [] if isinstance(item, dict)]
        return items, int(answer.get("total_count") or 0)

    def _magento_find_order(self, increment_id):
        """The whole order of this number, or None when the site has none."""
        items, _total = self._magento_search_orders(
            [("increment_id", increment_id, "eq")],
            page_size=1,
        )
        for item in items:
            if item.get("increment_id") == increment_id:
                return item
        return None

    def _magento_read_customer(self, customer_id):
        """The account of a customer of the site."""
        self.ensure_one()
        customer = self._magento_call("GET", f"customers/{int(customer_id)}")
        if not isinstance(customer, dict):
            raise MagentoDataError(f"GET customers/{int(customer_id)}: unreadable")
        return customer

    def _magento_invoice_order(self, entity_id):
        """Invoice the whole order on the site, the payment captured, without
        any mail to the customer. Returns the number of the invoice."""
        self.ensure_one()
        return self._magento_call(
            "POST",
            f"order/{int(entity_id)}/invoice",
            payload={"capture": True, "notify": False},
        )
