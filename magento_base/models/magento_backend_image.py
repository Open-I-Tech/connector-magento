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

from odoo import fields, models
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
# Images not found in a row at the start of a task: the path of the media is
# wrong, not the images.
MEDIA_PATH_CHECK = 3


class MagentoBackend(models.Model):
    _inherit = "magento.backend"

    media_path = fields.Char(
        string="Path of the media",
        default="/media/catalog/product",
        required=True,
        help="Path, after the address of the site, of the images of the "
        "catalogue: the main image of a product is read at this path followed "
        "by the file the site gives. Given by the Magento team.",
    )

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
        backend = self.sudo()
        location = (backend.location or "").rstrip("/")
        path = (backend.media_path or "").strip("/")
        return f"{location}/{path}/{file.lstrip('/')}"

    def _magento_lock_images(self):
        """One task of the images at a time per site (pitfall 254.3)."""
        self.env.cr.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
            (f"magento_images:{self.id}",),
        )
        if not self.env.cr.fetchone()[0]:
            raise RetryableJobError(
                f"Magento images of site {self.id}: another task reads them",
                seconds=60,
                ignore_retry=True,
            )

    def _magento_read_images(self):
        """Task: download the main images that changed, a lot at a time.

        Runs under the technical user of the site: reads and writes the
        products of the site and the articles as superuser. An image the site
        cannot give (not found, not an image) is told once and not tried again
        until its file changes (R-G5). An access refused, or a path of the
        media that finds no image, stops the task and marks nothing: told at
        once. A passing failure tries the task again, and is told at the last
        try.
        """
        backend = self.sudo()
        lang = backend._magento_people_lang()
        if lang:
            backend = backend.with_context(lang=lang)
        backend._magento_lock_images()
        budget = self.env.context.get("magento_image_budget") or IMAGE_BUDGET
        ids = backend._magento_pending_image_ids(budget + 1)
        if not ids:
            return True
        try:
            client = backend._magento_client()
        except MagentoNotConfigured as exc:
            _logger.info("Magento site %s: images not read: %s", backend.id, exc)
            return False
        title = backend.env._("Main images of the products")
        failures = []
        read = backend.env["magento.product"]
        not_found = 0
        for site_product in backend.env["magento.product"].browse(ids[:budget]):
            file = site_product.image_file_site
            try:
                content = client.download(backend._magento_image_url(file))
            except MagentoTransientError as exc:
                if backend._magento_last_try():
                    backend._magento_alert(
                        title,
                        [str(exc)],
                        intro=backend.env._(
                            "The site %(site)s is not available: the main images "
                            "of the products are not read. They are read again "
                            "after the next reading of the products of the site.",
                            site=backend.name,
                        ),
                    )
                raise RetryableJobError(str(exc), seconds=600) from exc
            except MagentoAuthError as exc:
                backend._magento_alert(
                    title,
                    [str(exc)],
                    intro=backend.env._(
                        "The site %(site)s refuses its images to Odoo: no main "
                        "image is read. Ask the Magento team to let the server "
                        "of Odoo read the media; they are read again after the "
                        "next reading of the products of the site.",
                        site=backend.name,
                    ),
                )
                return False
            except MagentoDataError as exc:
                failures.append(f"{site_product.sku}: {exc}")
                read |= site_product
                if exc.status == 404 and not_found is not None:
                    not_found += 1
                    if not_found >= MEDIA_PATH_CHECK:
                        backend._magento_alert(
                            title,
                            failures,
                            intro=backend.env._(
                                "The site %(site)s finds none of the first main "
                                "images asked: the path of the media is probably "
                                "wrong. Check « Path of the media » on the site; "
                                "no image was marked as read.",
                                site=backend.name,
                            ),
                        )
                        return False
                continue
            not_found = None  # an image was found: the path is right
            failure = backend._magento_put_image(site_product, content)
            if failure:
                failures.append(f"{site_product.sku}: {failure}")
            read |= site_product
        for site_product in read:
            site_product.image_file = site_product.image_file_site
        if len(ids) > budget:
            backend._magento_plan_image_reading()
        if failures:
            # Last: written in a transaction of its own.
            backend._magento_alert(
                title,
                failures,
                intro=backend.env._(
                    "The site %(site)s could not give the main image of these "
                    "products. Check the image of each on the site; it is read "
                    "again when its file changes.",
                    site=backend.name,
                ),
            )
        return True

    def _magento_put_image(self, site_product, content):
        """Put a downloaded image on the article; return why it is not one,
        or None."""
        try:
            # Odoo keeps any content in an image field: check it is an image,
            # and not a page of the site nor an SVG (which may carry a script).
            mimetype = guess_mimetype(content or b"")
            if not mimetype.startswith("image/") or "svg" in mimetype:
                raise UserError(self.env._("not an image (%(type)s)", type=mimetype))
            ImageProcess(content)
            with self.env.cr.savepoint():
                site_product.product_id.image_1920 = base64.b64encode(content)
        except AccessError:
            raise
        except (UserError, ValueError) as exc:
            return str(exc)
        return None
