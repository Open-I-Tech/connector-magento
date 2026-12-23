# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# pylint: disable=consider-merging-classes-inherited
"""Main image of the products of the site (R-P7).

The reading of the products of the site keeps the file of the main image of
each product (``image_file_site``). A task downloads the images whose file
changed and puts them on the article; it is the only writer of
``image_file``. The image is never sent back to the site, and the
description of the site is never read.
"""

import base64
import logging

from odoo import models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL
from odoo.tools.image import ImageProcess
from odoo.tools.mimetypes import guess_mimetype

from odoo.addons.queue_job.exception import RetryableJobError

from ..client import (
    MagentoAuthError,
    MagentoDataError,
    MagentoNotConfigured,
    MagentoTransientError,
)

_logger = logging.getLogger(__name__)

# Images downloaded by one task; the next ones by the next task.
IMAGE_BUDGET = 50


class MagentoBackend(models.Model):
    _inherit = "magento.backend"

    def _magento_main_image(self, entries):
        """The file of the main image in a gallery of the site: the entry
        marked « image », not disabled; False without one."""
        for entry in entries or []:
            if not isinstance(entry, dict) or entry.get("disabled"):
                continue
            if "image" in (entry.get("types") or []) and entry.get("file"):
                return entry["file"]
        return False

    def _magento_pending_image_ids(self, limit):
        """Products of the site, linked to an article, whose main image on the
        site is not the one last read."""
        self.ensure_one()
        self.env["magento.product"].flush_model(
            ["backend_id", "active", "product_id", "image_file_site", "image_file"]
        )
        self.env.cr.execute(
            SQL(
                """
                SELECT id FROM magento_product
                 WHERE backend_id = %s
                   AND active
                   AND product_id IS NOT NULL
                   AND image_file_site IS NOT NULL
                   AND image_file_site IS DISTINCT FROM image_file
                 ORDER BY id
                 LIMIT %s
                """,
                self.id,
                limit,
            )
        )
        return [row[0] for row in self.env.cr.fetchall()]

    def _magento_plan_image_reading(self):
        """Plan the task of the images if one waits to be read."""
        self.ensure_one()
        if not self._magento_pending_image_ids(1):
            return False
        user = self.sudo().user_id or self.env.user
        return (
            self.with_user(user)
            .with_delay(
                identity_key=f"magento_images:{self.id}",
                description=f"Magento site {self.id}: main images",
            )
            ._magento_read_images()
        )

    def _magento_image_url(self, file):
        self.ensure_one()
        location = (self.sudo().location or "").rstrip("/")
        return f"{location}/media/catalog/product/{file.lstrip('/')}"

    def _magento_read_images(self):
        """Task: download the main images that changed, a lot at a time.

        Runs under the technical user of the site: reads and writes the
        products of the site and the articles as superuser. An image the site
        cannot give (not found, not an image) is told once and not tried again
        until its file changes (R-G5); a passing failure tries the task again.
        """
        backend = self.sudo()
        budget = self.env.context.get("magento_image_budget") or IMAGE_BUDGET
        ids = backend._magento_pending_image_ids(budget + 1)
        if not ids:
            return True
        try:
            client = backend._magento_client()
        except MagentoNotConfigured as exc:
            _logger.info("Magento site %s: images not read: %s", backend.id, exc)
            return False
        failures = []
        for site_product in backend.env["magento.product"].browse(ids[:budget]):
            file = site_product.image_file_site
            try:
                content = client.download(backend._magento_image_url(file))
            except MagentoTransientError as exc:
                raise RetryableJobError(str(exc), seconds=600) from exc
            except (MagentoAuthError, MagentoDataError) as exc:
                failures.append(f"{site_product.sku}: {exc}")
                site_product.image_file = file
                continue
            try:
                # Odoo keeps any content in an image field: check it is an
                # image, and not a page of the site nor an SVG (which may
                # carry a script).
                mimetype = guess_mimetype(content or b"")
                if not mimetype.startswith("image/") or "svg" in mimetype:
                    raise UserError(
                        self.env._("not an image (%(type)s)", type=mimetype)
                    )
                ImageProcess(content)
                with self.env.cr.savepoint():
                    site_product.product_id.image_1920 = base64.b64encode(content)
            except AccessError:
                raise
            except (UserError, ValueError) as exc:
                failures.append(f"{site_product.sku}: {exc}")
            site_product.image_file = file
        if len(ids) > budget:
            backend._magento_plan_image_reading()
        if failures:
            # Last: written in a transaction of its own.
            backend._magento_alert(
                self.env._("Main images of the products"),
                failures,
                intro=self.env._(
                    "The site %(site)s could not give the main image of these "
                    "products. Check the image of each on the site; it is read "
                    "again when its file changes.",
                    site=backend.name,
                ),
            )
        return True
