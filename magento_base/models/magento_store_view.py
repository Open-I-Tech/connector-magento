# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class MagentoStoreView(models.Model):
    _name = "magento.store.view"
    _description = "Magento Store View"
    _order = "backend_id, magento_id"

    backend_id = fields.Many2one(
        "magento.backend", string="Site", required=True, ondelete="cascade"
    )
    magento_id = fields.Integer(
        string="Identifier on the site",
        required=True,
        help="Number of the store view in Magento (store_id).",
    )
    code = fields.Char(
        required=True,
        help="Code of the store view in Magento; it is also in the address of "
        "the calls made for this view.",
    )
    name = fields.Char(help="Name of the store view on the site, read from it.")
    website_id = fields.Integer(
        string="Website identifier",
        help="Number of the Magento website the store view belongs to.",
    )
    pricelist_id = fields.Many2one(
        "product.pricelist",
        string="Pricelist",
        ondelete="set null",
        help="Native pricelist that receives the prices and the promotions of "
        "this store view, at each reading of the prices of the site. Empty: "
        "the prices of this view are not read.",
    )
    active = fields.Boolean(
        default=True,
        help="Not ticked: the store view stays listed but is no longer used.",
    )

    _magento_uniq = models.Constraint(
        "unique(backend_id, magento_id)",
        "A store view of a site is listed only once.",
    )

    def _magento_pricelist(self):
        """The pricelist that receives the prices of this view (R-P5); a
        module may take it elsewhere (the sales channel of the view)."""
        self.ensure_one()
        return self.pricelist_id
