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
    active = fields.Boolean(
        default=True,
        help="Not ticked: the store view stays listed but is no longer used.",
    )

    _magento_uniq = models.Constraint(
        "unique(backend_id, magento_id)",
        "A store view of a site is listed only once.",
    )
