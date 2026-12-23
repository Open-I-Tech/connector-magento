# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# pylint: disable=consider-merging-classes-inherited
"""« Create on Magento »: a disabled product on the site, or a link to the
product of the same reference that the site already has.

Odoo is the master of the physical data of an article (reference, weight);
the site completes and publishes the commercial data (texts, images, prices).
The creation sends a skeleton, disabled, and never overwrites a product that
exists: a reference already on the site is only linked.
"""

import logging
import re
import unicodedata
from urllib.parse import quote

from markupsafe import Markup

from odoo import api, fields, models

from odoo.addons.queue_job.exception import RetryableJobError

from ..client import (
    MagentoAuthError,
    MagentoDataError,
    MagentoNotConfigured,
    MagentoTransientError,
)

_logger = logging.getLogger(__name__)

# Status of a product disabled on the site (Magento: 1 enabled, 2 disabled).
DISABLED = 2


class MagentoBackend(models.Model):
    _inherit = "magento.backend"

    product_attribute_set_id = fields.Integer(
        string="Attribute set of the created products",
        default=4,
        help="Number of the attribute set (attribute_set_id) given on the site "
        "to a product created by « Create on Magento ». Given by the Magento "
        "team; 4 is the default set of Magento.",
    )

    # --- The address of the page (R-P2) -------------------------------------

    @api.model
    def _magento_url_key(self, name, sku):
        """The name then the reference, without accent nor punctuation, in
        lower case, joined by dashes: unique on the site, as the reference."""
        text = unicodedata.normalize("NFKD", f"{name or ''} {sku or ''}")
        text = text.encode("ascii", "ignore").decode().lower()
        return re.sub(r"[^a-z0-9_]+", "-", text).strip("-")

    # --- What a creation sends ----------------------------------------------

    def _magento_product_create_values(self, product):
        """The product sent to the site: a disabled skeleton (R-P1).

        The price is 0: the site asks one to create a product; the Magento
        team sets it before publishing, and Odoo never sends it after (Q10).
        """
        self.ensure_one()
        attributes = {
            "url_key": self._magento_url_key(product.name, product.default_code)
        }
        attributes.update(self._magento_product_create_attributes(product))
        values = {
            "sku": product.default_code,
            "name": product.name,
            "type_id": "simple",
            "status": DISABLED,
            "attribute_set_id": self.product_attribute_set_id,
            "price": 0,
            "custom_attributes": [
                {"attribute_code": code, "value": value}
                for code, value in sorted(attributes.items())
            ],
        }
        if product.weight > 0:
            values["weight"] = product.weight
        return values

    def _magento_product_create_attributes(self, product):
        """Attributes of the site sent at the creation, {code: value}; a module
        adds its own (bar code, warranties, eligibility)."""
        return {}

    def _magento_product_created(self, site_product, values):
        """Hook called after the site created the product with these values."""

    # --- The task -----------------------------------------------------------

    def _magento_plan_product_creation(self, product):
        """One task per site and article: a second click while the first task
        waits plans nothing (R-G4)."""
        self.ensure_one()
        user = self.sudo().user_id or self.env.user
        return (
            self.with_user(user)
            .with_delay(
                identity_key=f"magento_product_create:{self.id}:{product.id}",
                description=f"Magento site {self.id}: create {product.default_code}",
            )
            ._magento_create_product(product.id)
        )

    def _magento_lock_product(self, product):
        """One task at a time per site and article (pitfall 254.3)."""
        self.env.cr.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
            (f"magento_product:{self.id}:{product.id}",),
        )
        if not self.env.cr.fetchone()[0]:
            raise RetryableJobError(
                f"Magento product {product.id}: another task works on it",
                seconds=30,
                ignore_retry=True,
            )

    def _magento_last_try(self):
        """Whether the running task is at its last try: a passing failure is
        then told, the task will not try again."""
        uuid = self.env.context.get("job_uuid")
        if not uuid:
            return False
        job = self.env["queue.job"].sudo().search([("uuid", "=", uuid)], limit=1)
        return bool(job.max_retries) and job.retry + 1 >= job.max_retries

    def _magento_create_product(self, product_id):
        """Task of « Create on Magento » (R-P1).

        Runs under the technical user of the site, which reads nothing of
        Odoo: the site, the article and the links are read as superuser.

        :return: ``created``, ``linked``, ``refused``, or ``gone`` when the
            article no longer exists
        """
        backend = self.sudo()
        product = backend.env["product.product"].browse(product_id).exists()
        if not product:
            return "gone"
        lang = backend._magento_people_lang()
        if lang:
            backend = backend.with_context(lang=lang)
            product = product.with_context(lang=lang)
        backend._magento_lock_product(product)
        sku = product.default_code
        if not sku:
            backend._magento_tell_product(
                product,
                backend.env._(
                    "The article %(name)s has no internal reference: the site "
                    "finds a product by it. Fill it in, then click « Create on "
                    "Magento » again.",
                    name=product.display_name,
                ),
            )
            return "refused"
        try:
            found = backend._magento_find_product(sku)
            if found:
                backend._magento_link_product(product, found)
                backend._magento_tell_product(
                    product,
                    backend.env._(
                        "The reference %(sku)s already exists on the site "
                        "%(site)s: the article is linked to it, nothing was "
                        "written on the site.",
                        sku=sku,
                        site=backend.name,
                    ),
                )
                return "linked"
            values = backend._magento_product_create_values(product)
            answer = backend._magento_call(
                "POST", "products", payload={"product": values}
            )
            site_product = backend._magento_link_product(
                product, answer if isinstance(answer, dict) else {}
            )
            backend._magento_product_created(site_product, values)
        except MagentoTransientError as exc:
            if backend._magento_last_try():
                backend._magento_tell_product(
                    product,
                    backend.env._(
                        "The site %(site)s is not available: the article "
                        "%(sku)s is not created. Click « Create on Magento » "
                        "again later.",
                        site=backend.name,
                        sku=sku,
                    ),
                    alert=True,
                    apart=True,
                )
            raise RetryableJobError(str(exc)) from exc
        except (MagentoAuthError, MagentoNotConfigured) as exc:
            backend._magento_tell_product(
                product, backend._magento_error_text(exc), alert=True
            )
            return "refused"
        except MagentoDataError as exc:
            backend._magento_tell_product(
                product,
                backend.env._(
                    "The site %(site)s refused to create the article %(sku)s: "
                    "%(error)s. Correct the article or the site, then click "
                    "« Create on Magento » again.",
                    site=backend.name,
                    sku=sku,
                    error=exc.magento_message or str(exc),
                ),
                alert=True,
            )
            return "refused"
        backend._magento_tell_product(
            product,
            backend.env._(
                "The article %(sku)s is created on the site %(site)s, disabled: "
                "the Magento team completes and publishes it.",
                sku=sku,
                site=backend.name,
            ),
        )
        return "created"

    def _magento_find_product(self, sku):
        """The product of this reference on the site, or None."""
        try:
            answer = self._magento_call("GET", f"products/{quote(sku, safe='')}")
        except MagentoDataError as exc:
            if exc.status == 404:
                return None
            raise
        return answer if isinstance(answer, dict) and answer.get("sku") else None

    def _magento_link_product(self, product, item):
        """Create or update the product of the site of this reference."""
        self.ensure_one()
        SiteProduct = self.env["magento.product"].sudo().with_context(active_test=False)
        link = SiteProduct.search(
            [("backend_id", "=", self.id), ("sku", "=", product.default_code)],
            limit=1,
        )
        extension = item.get("extension_attributes") or {}
        vals = {
            "product_id": product.id,
            "magento_id": item.get("id") or link.magento_id or 0,
            "type_id": item.get("type_id") or link.type_id or "simple",
            "active": True,
        }
        stock_item = (extension.get("stock_item") or {}).get("item_id")
        if stock_item:
            vals["stock_item_id"] = stock_item
        vals.update(self._magento_site_product_extra_vals(item, extension))
        if link:
            link.write(vals)
            return link
        return SiteProduct.create(
            dict(vals, backend_id=self.id, sku=product.default_code)
        )

    def _magento_tell_product(self, product, text, alert=False, apart=False):
        """Write the outcome on the article; on a failure, tell the managers.

        :param apart: write in a transaction of its own, for a task about to
            fail (its transaction is rolled back)
        """
        self.ensure_one()
        if apart:
            product_id = product.id
            with self.env.registry.cursor() as cr:
                env = api.Environment(cr, self.env.uid, self.env.context, su=True)
                env["product.product"].browse(product_id).product_tmpl_id.message_post(
                    body=text
                )
        else:
            product.sudo().product_tmpl_id.message_post(body=text)
        if alert:
            self._magento_alert(
                self.env._("Creation of the articles"),
                [Markup("%s: %s") % (product.default_code, text)],
                intro=self.env._(
                    "The creation of an article on the site %(site)s failed. "
                    "The article says why and what to do.",
                    site=self.name,
                ),
            )
