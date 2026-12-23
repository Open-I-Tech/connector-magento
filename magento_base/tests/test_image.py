# pylint: disable=protected-access
"""R-P7: the main image of a product is read from the site, updated when it
changes, never sent back; the description is never read."""

import base64
from unittest import mock

from odoo.tests import tagged

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.tests.common import trap_jobs

from .common import FakeResponse, MagentoCase, fake_site

# A valid image of one pixel, in PNG.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg=="
)
OTHER_PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGA"
    "WjR9awAAAABJRU5ErkJggg=="
)


class ImageResponse(FakeResponse):
    def __init__(self, content):
        super().__init__(200, text="")
        self.content = content


def item(magento_id, sku, media=None, websites=None):
    data = {"id": magento_id, "sku": sku, "type_id": "simple"}
    extension = {}
    if websites is not None:
        extension["website_ids"] = websites
    if extension:
        data["extension_attributes"] = extension
    if media is not None:
        data["media_gallery_entries"] = media
    return data


def page(items):
    return FakeResponse(200, {"items": items, "total_count": len(items)})


def entry(file, types=("image", "small_image", "thumbnail"), disabled=False):
    return {"file": file, "types": list(types), "disabled": disabled}


@tagged("post_install", "-at_install")
class TestImage(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.hook = cls.env["product.product"].create(
            {"name": "Hook", "default_code": "004383"}
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Magento manager (image)",
                "login": "magento_image_manager",
                "group_ids": [
                    (4, cls.env.ref("magento_base.group_magento_manager").id)
                ],
            }
        )

    def _read_products(self, *items):
        with trap_jobs() as trap, fake_site(page(list(items))):
            self.backend.action_magento_read_site_products()
        return trap

    def _link(self):
        return self.env["magento.product"].search(
            [("backend_id", "=", self.backend.id), ("sku", "=", "004383")]
        )

    def _read_images(self, *answers):
        with fake_site(*answers) as site:
            self.backend._magento_read_images()
        return site

    # -- the reading of the products ------------------------------------------

    def test_the_reading_asks_the_gallery_and_the_websites(self):
        with trap_jobs(), fake_site(page([])) as site:
            self.backend.action_magento_read_site_products()
        fields = site.calls[0]["params"]["fields"]
        self.assertIn("media_gallery_entries[file,types,disabled]", fields)
        self.assertIn("website_ids", fields)
        self.assertNotIn("description", fields)

    def test_the_reading_keeps_the_websites_and_the_main_image(self):
        trap = self._read_products(
            item(
                7837,
                "004383",
                media=[
                    entry("/a/b/other.jpg", types=("thumbnail",)),
                    entry("/s/t/store.jpg"),
                ],
                websites=[1, 3],
            )
        )
        link = self._link()
        self.assertEqual(link.website_ids, "1,3")
        self.assertEqual(link.image_file_site, "/s/t/store.jpg")
        self.assertFalse(link.image_file)
        trap.assert_jobs_count(1, only=self.backend._magento_read_images)

    def test_a_disabled_image_is_not_the_main_image(self):
        self._read_products(
            item(7837, "004383", media=[entry("/s/t/store.jpg", disabled=True)])
        )
        self.assertFalse(self._link().image_file_site)

    # -- R-P7: the download --------------------------------------------------

    def test_r_p7_a_new_image_is_downloaded_and_put_on_the_article(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        site = self._read_images(ImageResponse(PIXEL))
        self.assertEqual(len(site.calls), 1)
        call = site.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            "https://magento.example.test/media/catalog/product/s/t/store.jpg",
        )
        self.assertNotIn("Authorization", call.get("headers") or {})
        self.assertTrue(self.hook.image_1920)
        self.assertEqual(self._link().image_file, "/s/t/store.jpg")

    def test_r_p7_the_same_image_is_not_downloaded_again(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self._read_images(ImageResponse(PIXEL))
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        site = self._read_images()
        self.assertFalse(site.calls)

    def test_r_p7_a_changed_image_replaces_the_one_of_the_article(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self._read_images(ImageResponse(PIXEL))
        first = self.hook.image_1920
        self._read_products(item(7837, "004383", media=[entry("/s/t/store_1.jpg")]))
        self._read_images(ImageResponse(OTHER_PIXEL))
        self.assertNotEqual(self.hook.image_1920, first)
        self.assertEqual(self._link().image_file, "/s/t/store_1.jpg")

    def test_q5_an_image_gone_from_the_site_stays_on_the_article(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self._read_images(ImageResponse(PIXEL))
        self._read_products(item(7837, "004383", media=[]))
        site = self._read_images()
        self.assertFalse(site.calls)
        self.assertTrue(self.hook.image_1920)

    def _reference(self, sku="REF"):
        """A product whose image was read before: it proves the path."""
        product = self.env["product.product"].create(
            {"name": f"Reference {sku}", "default_code": sku}
        )
        return self.env["magento.product"].create(
            {
                "backend_id": self.backend.id,
                "sku": sku,
                "product_id": product.id,
                "image_file_site": f"/r/{sku}.jpg",
                "image_file": f"/r/{sku}.jpg",
                "image_read_ok": True,
            }
        )

    def test_r_g5_an_image_not_found_is_told_once(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        # After the reading, which archives the products it does not read.
        self._reference()
        self.registry_enter_test_mode()
        site = self._read_images(FakeResponse(404, {}), ImageResponse(PIXEL))
        self.assertTrue(site.calls[1]["url"].endswith("/r/REF.jpg"))
        self.assertFalse(self.hook.image_1920)
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertIn("004383", alerts[0].body)
        # Not tried again until the file changes.
        self.assertFalse(self._read_images().calls)

    def test_an_unreadable_image_is_not_put_on_the_article(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self.registry_enter_test_mode()
        self._read_images(ImageResponse(b"<html>not an image</html>"))
        self.assertFalse(self.hook.image_1920)

    def test_the_images_are_read_by_lots(self):
        Product = self.env["product.product"]
        items = []
        for index in range(3):
            Product.create({"name": f"P{index}", "default_code": f"P{index}"})
            items.append(
                item(100 + index, f"P{index}", media=[entry(f"/p/{index}.jpg")])
            )
        self._read_products(*items)
        with (
            trap_jobs() as trap,
            fake_site(*[ImageResponse(PIXEL)] * 2) as site,
        ):
            self.backend.with_context(magento_image_budget=2)._magento_read_images()
        self.assertEqual(len(site.calls), 2)
        trap.assert_jobs_count(1, only=self.backend._magento_read_images)

    # -- Review 1 ------------------------------------------------------------

    def _robot(self):
        robot = self.env["res.users"].create(
            {"name": "Magento robot (image)", "login": "magento_image_robot"}
        )
        self.backend.user_id = robot
        return robot

    def test_the_task_runs_under_the_technical_user(self):
        """Pitfall 256.2: the technical user reads nothing of Odoo."""
        robot = self._robot()
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self.env.flush_all()
        with fake_site(ImageResponse(PIXEL)):
            self.backend.with_user(robot)._magento_read_images()
        self.assertTrue(self.hook.image_1920)

    def test_r_g5_an_access_refused_stops_and_marks_nothing(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self.registry_enter_test_mode()
        site = self._read_images(FakeResponse(403, {}))
        self.assertEqual(len(site.calls), 1)
        self.assertFalse(self._link().image_file)
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertEqual(len(alerts), 1)
        self.assertIn("403", alerts[0].body)

    def test_a_wrong_path_of_the_media_marks_nothing(self):
        """No image of the task found, and no image read before to prove the
        path: the path of the media is wrong, not the images."""
        Product = self.env["product.product"]
        items = []
        for index in range(4):
            Product.create({"name": f"P{index}", "default_code": f"P{index}"})
            items.append(
                item(100 + index, f"P{index}", media=[entry(f"/p/{index}.jpg")])
            )
        self._read_products(*items)
        self.registry_enter_test_mode()
        site = self._read_images(*[FakeResponse(404, {})] * 4)
        self.assertEqual(len(site.calls), 4)
        links = self.env["magento.product"].search(
            [("sku", "in", ["P0", "P1", "P2", "P3"])]
        )
        self.assertFalse(any(links.mapped("image_file")))
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertEqual(len(alerts), 1)
        self.assertIn("media", alerts[0].body)

    def test_the_path_of_the_media_is_a_setting(self):
        self.backend.media_path = "/pub/media/catalog/product"
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        site = self._read_images(ImageResponse(PIXEL))
        self.assertEqual(
            site.calls[0]["url"],
            "https://magento.example.test/pub/media/catalog/product/s/t/store.jpg",
        )

    def test_after_the_last_try_a_passing_failure_is_told(self):
        self._read_products(item(7837, "004383", media=[entry("/s/t/store.jpg")]))
        self.registry_enter_test_mode()
        delayed = self.backend.with_delay(max_retries=3)._magento_read_images()
        job = self.env["queue.job"].search([("uuid", "=", delayed.uuid)])
        job.retry = 2
        try:
            with fake_site(FakeResponse(503, {})):
                self.backend.with_context(job_uuid=job.uuid)._magento_read_images()
        except RetryableJobError as exc:
            self.assertIn("503", str(exc))
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertIn("not available", alerts[0].body)

    def test_the_reading_of_the_products_calls_the_hook_of_a_module(self):
        Backend = type(self.backend)
        with mock.patch.object(
            Backend, "_magento_site_products_read", autospec=True
        ) as hook:
            self._read_products(item(7837, "004383"))
            with fake_site(FakeResponse(200, {"items": [], "total_count": 0})):
                self.env["magento.backend"]._cron_magento_read_site_products()
        self.assertEqual(hook.call_count, 2)

    # -- Review 2 (N2): images missing on the site do not block the others ---

    def _four(self):
        Product = self.env["product.product"]
        items = []
        for index in range(4):
            Product.create({"name": f"P{index}", "default_code": f"P{index}"})
            items.append(
                item(100 + index, f"P{index}", media=[entry(f"/p/{index}.jpg")])
            )
        self._read_products(*items)
        return self.env["magento.product"].search(
            [("sku", "in", ["P0", "P1", "P2", "P3"])], order="id"
        )

    def test_n2_three_images_missing_then_one_found_go_on(self):
        links = self._four()
        self.registry_enter_test_mode()
        site = self._read_images(
            FakeResponse(404, {}),
            FakeResponse(404, {}),
            FakeResponse(404, {}),
            ImageResponse(PIXEL),
        )
        self.assertEqual(len(site.calls), 4)
        self.assertEqual(links.mapped("image_file"), [f"/p/{i}.jpg" for i in range(4)])
        self.assertTrue(links[3].product_id.image_1920)
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertEqual(len(alerts), 1)
        self.assertIn("P0", alerts[0].body)
        self.assertNotIn("P3", alerts[0].body)
        # The queue goes on: nothing is asked again.
        self.assertFalse(self._read_images().calls)

    def test_n2_one_image_refused_then_one_found_go_on(self):
        Product = self.env["product.product"]
        for code in ("P0", "P9"):
            Product.create({"name": code, "default_code": code})
        self._read_products(
            item(100, "P0", media=[entry("/p/0.jpg")]),
            item(109, "P9", media=[entry("/p/9.jpg")]),
        )
        self.registry_enter_test_mode()
        self._read_images(FakeResponse(403, {}), ImageResponse(PIXEL))
        p0 = self.env["magento.product"].search([("sku", "=", "P0")])
        p9 = self.env["magento.product"].search([("sku", "=", "P9")])
        self.assertEqual((p0.image_file, p9.image_file), ("/p/0.jpg", "/p/9.jpg"))

    def test_n2_all_missing_and_the_reference_found_are_errors_of_products(self):
        links = self._four()
        self._reference()
        self.registry_enter_test_mode()
        self._read_images(*[FakeResponse(404, {})] * 4, ImageResponse(PIXEL))
        self.assertEqual(links.mapped("image_file"), [f"/p/{i}.jpg" for i in range(4)])

    def test_n2_all_missing_and_the_reference_missing_marks_nothing(self):
        links = self._four()
        self._reference()
        self.registry_enter_test_mode()
        self._read_images(*[FakeResponse(404, {})] * 5)
        self.assertFalse(any(links.mapped("image_file")))

    # -- Review 3 --------------------------------------------------------------

    def test_r3_a_dead_reference_gives_way_to_another(self):
        """M1 of the review 3: a reference whose file is gone on the site is
        not one; the next one decides."""
        links = self._four()
        dead = self._reference("AAA")
        self._reference("ZZZ")
        self.registry_enter_test_mode()
        self._read_images(
            *[FakeResponse(404, {})] * 4,
            FakeResponse(404, {}),
            ImageResponse(PIXEL),
        )
        self.assertEqual(links.mapped("image_file"), [f"/p/{i}.jpg" for i in range(4)])
        self.assertFalse(dead.image_read_ok)

    def test_r3_a_reference_whose_image_changed_is_not_one(self):
        links = self._four()
        moved = self._reference("AAA")
        moved.image_file_site = "/r/AAA_new.jpg"
        self._reference("ZZZ")
        self.registry_enter_test_mode()
        # The product AAA is to read again (its image changed): it is read in
        # the lot, not taken as a reference with its old file.
        site = self._read_images(*[FakeResponse(404, {})] * 5, ImageResponse(PIXEL))
        urls = [call["url"] for call in site.calls]
        self.assertFalse([url for url in urls if url.endswith("/r/AAA.jpg")])
        self.assertTrue(urls[-1].endswith("/r/ZZZ.jpg"))
        self.assertEqual(links[0].image_file, "/p/0.jpg")

    def test_r3_a_passing_failure_on_the_reference_tries_again(self):
        self._four()
        self._reference()
        self.registry_enter_test_mode()
        with self.assertRaises(RetryableJobError):
            self._read_images(*[FakeResponse(404, {})] * 4, FakeResponse(503, {}))
