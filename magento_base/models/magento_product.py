# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class MagentoProduct(models.Model):
    """A product of the site, linked to the article of Odoo of the same
    reference. Filled by « Read the products of the site »."""

    _name = "magento.product"
    _description = "Magento Product"
    _order = "backend_id, sku"
    _rec_name = "sku"

    backend_id = fields.Many2one(
        "magento.backend", string="Site", required=True, ondelete="cascade"
    )
    sku = fields.Char(
        string="Reference on the site",
        required=True,
        help="Reference (SKU) of the product on the site, as read from it.",
    )
    product_id = fields.Many2one(
        "product.product",
        string="Article",
        ondelete="set null",
        index=True,
        help="Article of Odoo whose reference is exactly the one of the site. "
        "Empty: no article has this reference, or two articles have it; Odoo "
        "sends nothing for this product. Found again at each reading of the "
        "products of the site.",
    )
    magento_id = fields.Integer(
        string="Identifier on the site", help="Number of the product in Magento."
    )
    type_id = fields.Char(
        string="Type on the site", help="Type of the product in Magento."
    )
    stock_item_id = fields.Integer(
        string="Stock item on the site",
        help="Number of the stock line of the product in Magento, needed to "
        "write its stock. Empty: Odoo reads it from the site before writing.",
    )
    website_ids = fields.Char(
        string="Websites on the site",
        help="Numbers of the Magento websites that sell the product, read "
        "with the products of the site. A store view of another website has "
        "no price for it: the pricelist of that view leaves it at 0, to enter.",
    )
    image_file_site = fields.Char(
        string="Main image on the site",
        help="File of the main image of the product on the site, read with "
        "the products of the site. Empty: the site has no main image; the "
        "image of the article stays as it is.",
    )
    image_file = fields.Char(
        string="Main image read",
        help="File of the main image last put on the article, or last tried "
        "if the site could not give it. When the image of the site changes, "
        "it is read again.",
    )
    image_read_ok = fields.Boolean(
        string="Main image put on the article",
        help="Ticked when the last main image read was put on the article; "
        "not ticked when the site could not give it.",
    )
    active = fields.Boolean(
        default=True,
        help="Not ticked: the product was not found on the site at the last "
        "reading; Odoo sends nothing for it.",
    )

    _sku_uniq = models.Constraint(
        "unique(backend_id, sku)", "A reference of a site is listed only once."
    )
