# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# pylint: disable=consider-merging-classes-inherited
"""Prices and promotions of the site, read per store view (R-P5, R-P6).

They are kept in the native pricelist of each store view, as rules of the
connector: one fixed price per article, one dated rule per promotion, and a
last rule « every article: 0 », so that an article without price on the site
of the view comes at 0, to enter, never at its sale price nor at the price of
another site. A promotion starts and ends at its dates, without waiting for
the next reading. Only the rules of the connector are written: a rule entered
by hand stays.

Odoo takes the newest rule of an article first (``product.pricelist.item``
``_order``): the rule of a promotion is always created after the rule of the
price of the same article.
"""

from datetime import date, datetime, time

import pytz

from odoo import fields, models
from odoo.tools import float_compare

from odoo.addons.base.models.res_partner import _tz_get

from ..client import MagentoDataError

# Products whose prices are read in one call.
PRICE_LOT = 200
# Magento: the prices of the default scope, valid for every store view of the
# websites of the product.
DEFAULT_STORE = 0


class MagentoBackend(models.Model):
    _inherit = "magento.backend"

    tz = fields.Selection(
        _tz_get,
        string="Time zone of the site",
        default="Europe/Paris",
        required=True,
        help="Time zone in which the site gives the dates of its promotions: "
        "a promotion from the 10th to the 15th runs from the 10th at 0:00 to "
        "the 15th at 23:59 of this zone.",
    )

    # --- Which views --------------------------------------------------------

    def _magento_price_views(self):
        """(active store views with a pricelist, active views without)."""
        self.ensure_one()
        views = self.sudo().store_view_ids.filtered("active")
        priced = views.filtered(lambda view: view._magento_pricelist())
        return priced, views - priced

    # --- Reading ------------------------------------------------------------

    def _magento_read_prices(self, skus):
        """The prices and the promotions of these references, every store
        view at once: two calls. Raise MagentoError."""
        base = self._magento_call(
            "POST", "products/base-prices-information", payload={"skus": skus}
        )
        special = self._magento_call(
            "POST", "products/special-price-information", payload={"skus": skus}
        )
        return (
            [row for row in base or [] if isinstance(row, dict)],
            [row for row in special or [] if isinstance(row, dict)],
        )

    def _magento_update_prices(self, site_products):
        """Read the prices of a lot of products of the site and write them in
        the pricelists of the views.

        :return: the lines of a refusal of the site, for an alert; the prices
            of the lot are then left as they were (R-G5)
        :raise MagentoError: access refused, passing failure
        """
        self.ensure_one()
        views, _without = self._magento_price_views()
        if not views:
            return []
        priced = site_products.filtered(
            lambda sp: sp.active and sp.product_id and sp.product_id.active
        )
        base, special = [], []
        if priced:
            skus = priced.mapped("sku")
            try:
                base, special = self._magento_read_prices(skus)
            except MagentoDataError as exc:
                return [f"{', '.join(skus)}: {exc.magento_message or exc}"]
        self._magento_apply_prices(site_products, priced, views, base, special)
        return []

    # --- Writing ------------------------------------------------------------

    def _magento_promotion_dates(self, start, end):
        """The rule dates of a promotion of the site: whole days in the time
        zone of the site, in UTC as Odoo keeps them."""
        zone = pytz.timezone(self.tz or "UTC")

        def utc(day, moment):
            local = zone.localize(datetime.combine(day, moment))
            return local.astimezone(pytz.utc).replace(tzinfo=None)

        def day(value):
            return date.fromisoformat(value[:10]) if value else None

        start_day, end_day = day(start), day(end)
        return (
            utc(start_day, time.min) if start_day else False,
            utc(end_day, time(23, 59, 59)) if end_day else False,
        )

    def _magento_wanted_prices(self, site_product, views, base, special):
        """{view: (price or None, (price, start, end) or None)} of one product
        of the site: the value of the view, else the one of the default scope
        if the product is on the website of the view (R-P6)."""
        websites = set((site_product.website_ids or "").split(","))
        now = fields.Datetime.now()
        wanted = {}
        for view in views:
            found = []
            for rows in (base, special):
                own = rows.get(view.magento_id)
                if own is None and str(view.website_id) in websites:
                    own = rows.get(DEFAULT_STORE)
                found.append(own)
            price, promotion = found
            if promotion is not None:
                promotion_price, _start, end = promotion
                if end and end < now:
                    promotion = None  # over: removed (Q4)
                elif price is not None and promotion_price >= price:
                    promotion = None  # Magento sells at the lower of the two
            wanted[view] = (price, promotion)
        return wanted

    def _magento_index_prices(self, base, special):
        """{sku: {store id: price}}, {sku: {store id: (price, start, end)}}."""
        base_by_sku, special_by_sku = {}, {}
        for row in base:
            prices = base_by_sku.setdefault(row.get("sku"), {})
            prices[row.get("store_id") or DEFAULT_STORE] = row.get("price")
        for row in special:
            dates = self._magento_promotion_dates(
                row.get("price_from"), row.get("price_to")
            )
            promotions = special_by_sku.setdefault(row.get("sku"), {})
            promotions[row.get("store_id") or DEFAULT_STORE] = (
                row.get("price"),
                *dates,
            )
        return base_by_sku, special_by_sku

    def _magento_apply_prices(self, site_products, priced, views, base, special):
        """Write the rules of the connector for a lot of products of the site:
        create, update or remove only what changed."""
        Item = self.env["product.pricelist.item"].sudo()
        base_by_sku, special_by_sku = self._magento_index_prices(base, special)
        existing = {}
        for item in Item.search(
            [
                ("magento_product_id", "in", site_products.ids),
                ("magento_price_kind", "in", ("base", "special")),
            ]
        ):
            key = (
                item.magento_product_id.id,
                item.magento_store_view_id.id,
                item.magento_price_kind,
            )
            existing[key] = item
        plan = {"unlink": Item.browse(), "base": [], "special": []}
        for site_product in site_products:
            wanted = {}
            if site_product in priced:
                wanted = self._magento_wanted_prices(
                    site_product,
                    views,
                    base_by_sku.get(site_product.sku, {}),
                    special_by_sku.get(site_product.sku, {}),
                )
            for view in views:
                self._magento_plan_view(
                    plan,
                    site_product,
                    view,
                    wanted.get(view, (None, None)),
                    existing.pop((site_product.id, view.id, "base"), Item),
                    existing.pop((site_product.id, view.id, "special"), Item),
                )
        for item in existing.values():
            # A store view that no longer has a pricelist, or no longer listed.
            plan["unlink"] |= item
        if plan["unlink"]:
            plan["unlink"].unlink()
        # The prices first: their rules come before the promotions.
        if plan["base"]:
            Item.create(plan["base"])
        if plan["special"]:
            Item.create(plan["special"])
        self._magento_ensure_empty_rules(views)

    def _magento_plan_view(
        self, plan, site_product, view, wanted, old_base, old_special
    ):
        """Plan the two rules of a product of the site in the pricelist of a
        store view: its price and its promotion."""
        price, promotion = wanted
        common = {
            "pricelist_id": view._magento_pricelist().id,
            "applied_on": "0_product_variant",
            "product_id": site_product.product_id.id,
            "product_tmpl_id": site_product.product_id.product_tmpl_id.id,
            "compute_price": "fixed",
            "magento_store_view_id": view.id,
            "magento_product_id": site_product.id,
        }
        created = self._magento_plan_item(
            plan, "base", old_base, price, common, {"fixed_price": price}
        )
        values = {}
        if promotion is not None:
            values = dict(
                zip(("fixed_price", "date_start", "date_end"), promotion, strict=False)
            )
        if created:
            # A new price rule would come before the promotion: the promotion
            # is created again after it.
            plan["unlink"] |= old_special
            old_special = old_special.browse()
        self._magento_plan_item(plan, "special", old_special, promotion, common, values)

    def _magento_plan_item(self, plan, kind, old, wanted, common, values):
        """Plan the rule of one kind: removed, written in place, or created.

        :return: whether the rule is created
        """
        if wanted is None:
            plan["unlink"] |= old
            return False
        vals = dict(common, magento_price_kind=kind, **values)
        if old and old.pricelist_id.id == vals["pricelist_id"]:
            changes = self._magento_item_changes(old, vals)
            if changes:
                old.write(changes)
            return False
        plan["unlink"] |= old
        plan[kind].append(vals)
        return True

    @staticmethod
    def _magento_item_changes(item, vals):
        changes = {}
        for name, value in vals.items():
            current = item[name]
            if isinstance(current, models.BaseModel):
                current = current.id
            if name == "fixed_price":
                if float_compare(current, value, precision_digits=6):
                    changes[name] = value
            elif (current or False) != (value or False):
                changes[name] = value
        return changes

    def _magento_ensure_empty_rules(self, views):
        """R-P6: in each pricelist of a view, the last rule « every article:
        0 », kept by the connector."""
        Item = self.env["product.pricelist.item"].sudo()
        pricelists = {}
        for view in views:
            pricelists.setdefault(view._magento_pricelist(), view)
        have = set(
            Item.search(
                [
                    ("pricelist_id", "in", [pricelist.id for pricelist in pricelists]),
                    ("magento_price_kind", "=", "empty"),
                ]
            ).mapped("pricelist_id")
        )
        missing = [
            {
                "pricelist_id": pricelist.id,
                "applied_on": "3_global",
                "compute_price": "fixed",
                "fixed_price": 0.0,
                "magento_store_view_id": view.id,
                "magento_price_kind": "empty",
            }
            for pricelist, view in pricelists.items()
            if pricelist not in have
        ]
        if missing:
            Item.create(missing)

    # --- Button -------------------------------------------------------------

    def action_magento_read_prices(self):
        """Read the prices of every product of the site now (R-P5). A module
        may plan it as tasks instead."""
        for backend in self:
            site_products = (
                backend.sudo().with_context(active_test=False).site_product_ids
            )
            for start in range(0, len(site_products), PRICE_LOT):
                backend._magento_update_prices(site_products[start : start + PRICE_LOT])
        return True
