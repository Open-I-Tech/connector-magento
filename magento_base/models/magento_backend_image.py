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
# Images read before that are asked again to tell a wrong path of the media
# from images missing on the site.
MEDIA_REFERENCES = 3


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
        failed = set()
        found = False
        for site_product in backend.env["magento.product"].browse(ids[:budget]):
            try:
                content = client.download(
                    backend._magento_image_url(site_product.image_file_site)
                )
            except MagentoTransientError as exc:
                backend._magento_images_unavailable(title, exc)
                raise RetryableJobError(str(exc), seconds=600) from exc
            except (MagentoAuthError, MagentoDataError) as exc:
                # An image the site cannot give: the error of this product,
                # unless no image at all can be read (decided below).
                failures.append(f"{site_product.sku}: {exc}")
                failed.add(site_product.id)
                read |= site_product
                continue
            failure = backend._magento_put_image(site_product, content)
            if failure:
                failures.append(f"{site_product.sku}: {failure}")
                failed.add(site_product.id)
            else:
                found = True
            read |= site_product
        readable = found or not failures
        if not readable:
            try:
                readable = backend._magento_media_readable(client, read)
            except MagentoTransientError as exc:
                # M2 of the review 3: as in the loop above.
                backend._magento_images_unavailable(title, exc)
                raise RetryableJobError(str(exc), seconds=600) from exc
        if not readable:
            # N2 of the review 2: no image of the task, nor one read before,
            # can be read: the access or the path of the media is wrong, not
            # the images. Nothing is marked; told once per task.
            backend._magento_alert(
                title,
                failures,
                intro=backend.env._(
                    "The site %(site)s gives none of the main images asked, nor "
                    "one read before: Odoo is refused the media, or « Path of "
                    "the media » on the site is wrong. Ask the Magento team; no "
                    "image was marked as read, they are read again after the "
                    "next reading of the products of the site.",
                    site=backend.name,
                ),
            )
            return False
        for site_product in read:
            site_product.write(
                {
                    "image_file": site_product.image_file_site,
                    "image_read_ok": site_product.id not in failed,
                }
            )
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

    def _magento_images_unavailable(self, title, exc):
        """A passing failure: told at the last try of the task only."""
        if self._magento_last_try():
            self._magento_alert(
                title,
                [str(exc)],
                intro=self.env._(
                    "The site %(site)s is not available: the main images of the "
                    "products are not read. They are read again after the next "
                    "reading of the products of the site.",
                    site=self.name,
                ),
            )

    def _magento_media_readable(self, client, tried):
        """Whether the media of the site can be read: up to three images read
        before with success, and still the image of their product on the
        site, are asked again. A reference the site no longer gives is no
        longer one. Without any, the media are taken as not readable.

        :raise MagentoTransientError: the site does not answer
        """
        self.ensure_one()
        self.env["magento.product"].flush_model(
            ["backend_id", "image_read_ok", "image_file", "image_file_site"]
        )
        self.env.cr.execute(
            SQL(
                """
                SELECT id FROM magento_product
                 WHERE backend_id = %s
                   AND image_read_ok
                   AND image_file IS NOT NULL
                   AND image_file = image_file_site
                   AND NOT (id = ANY(%s))
                 ORDER BY id
                 LIMIT %s
                """,
                self.id,
                tried.ids or [0],
                MEDIA_REFERENCES,
            )
        )
        references = self.env["magento.product"].browse(
            [row[0] for row in self.env.cr.fetchall()]
        )
        for reference in references:
            try:
                content = client.download(self._magento_image_url(reference.image_file))
            except (MagentoAuthError, MagentoDataError):
                # M1 of the review 3: gone on the site, no longer a reference.
                reference.image_read_ok = False
                continue
            if guess_mimetype(content or b"").startswith("image/"):
                return True
            reference.image_read_ok = False
        return False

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
