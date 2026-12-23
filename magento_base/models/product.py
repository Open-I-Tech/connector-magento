# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models
from odoo.exceptions import AccessError, UserError


class ProductProduct(models.Model):
    _inherit = "product.product"

    def action_magento_create(self):
        """« Create on Magento » (R-P1): one task per article and per site
        with an address; the outcome is written on the article."""
        if not (
            self.env.su or self.env.user.has_group("product.group_product_manager")
        ):
            raise AccessError(
                self.env._(
                    "Only the people who keep the articles (group « Products / "
                    "Create ») may create an article on Magento."
                )
            )
        backends = (
            self.env["magento.backend"]
            .sudo()
            .search([("active", "=", True), ("location", "!=", False)])
        )
        if not backends:
            raise UserError(
                self.env._(
                    "No Magento site has an address: nothing can be created. Ask "
                    "the dev service to fill in « Site address » on the site."
                )
            )
        for product in self:
            if not product.default_code or not product.name:
                raise UserError(
                    self.env._(
                        "The article %(name)s has no internal reference: the "
                        "site finds a product by it. Fill it in, then click "
                        "« Create on Magento » again.",
                        name=product.display_name,
                    )
                )
        self._magento_before_create()
        for product in self:
            for backend in backends:
                backend._magento_plan_product_creation(product)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "message": self.env._(
                    "The creation on Magento is planned: its outcome will be "
                    "written on the article within a few minutes."
                ),
                "sticky": False,
            },
        }

    def _magento_before_create(self):
        """Hook called at the click, before the tasks are planned, as the user
        who clicked."""


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def action_magento_create(self):
        """The button of the sheet works on its only variant; an article with
        variants is created from each variant."""
        self.ensure_one()
        if self.product_variant_count != 1:
            raise UserError(
                self.env._(
                    "The article %(name)s has several variants: open the "
                    "variant to create, then click « Create on Magento » on it.",
                    name=self.display_name,
                )
            )
        return self.product_variant_id.action_magento_create()


class ProductPricelistItem(models.Model):
    _inherit = "product.pricelist.item"

    magento_store_view_id = fields.Many2one(
        "magento.store.view",
        string="Read from the Magento view",
        ondelete="cascade",
        readonly=True,
        copy=False,
        index="btree_not_null",
        help="Store view of the Magento site whose price this rule holds. "
        "Written by the reading of the prices of the site: a change made here "
        "is overwritten at the next reading. Empty: a rule "
        "entered by hand, which the reading leaves alone.",
    )
    magento_product_id = fields.Many2one(
        "magento.product",
        string="Product of the site",
        ondelete="cascade",
        readonly=True,
        copy=False,
        index="btree_not_null",
        help="Product of the Magento site whose price this rule holds.",
    )
    magento_price_kind = fields.Selection(
        [
            ("base", "Price of the site"),
            ("special", "Promotion of the site"),
            ("empty", "Without price on the site: 0, to enter"),
        ],
        string="Kind of rule of the site",
        readonly=True,
        copy=False,
        help="Price of the site: the price of the article on the site. "
        "Promotion of the site: the promotion, between its dates. Without "
        "price on the site: the last rule of the pricelist, which leaves at 0 "
        "an article that the site of the view does not sell.",
    )
