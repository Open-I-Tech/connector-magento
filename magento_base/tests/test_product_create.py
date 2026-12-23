# pylint: disable=protected-access
"""« Create on Magento »: a disabled product, or a link to the product of the
same reference already on the site, nothing overwritten."""

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.tests.common import trap_jobs

from .common import FakeResponse, MagentoCase, fake_site

NOT_FOUND = FakeResponse(
    404, {"message": "The product that was requested doesn't exist."}
)


def created(magento_id, sku, stock_item_id=None):
    data = {"id": magento_id, "sku": sku, "type_id": "simple", "status": 2}
    if stock_item_id:
        data["extension_attributes"] = {"stock_item": {"item_id": stock_item_id}}
    return FakeResponse(200, data)


@tagged("post_install", "-at_install")
class TestProductCreate(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.backend.product_attribute_set_id = 12
        cls.product = cls.env["product.product"].create(
            {
                "name": "Store banne coffre « Été »",
                "default_code": "004383",
                "weight": 12.5,
            }
        )
        cls.manager = new_test_user(
            cls.env,
            login="magento_product_manager",
            groups="base.group_user,magento_base.group_magento_manager",
        )
        cls.article_keeper = new_test_user(
            cls.env,
            login="magento_article_keeper",
            groups="base.group_user,product.group_product_manager",
        )
        cls.seller = new_test_user(
            cls.env, login="magento_seller", groups="base.group_user"
        )

    def setUp(self):
        super().setUp()
        # The alerts are written by registry.cursor(): on the transaction of
        # the test.
        self.registry_enter_test_mode()

    def _links(self):
        return self.env["magento.product"].search(
            [("backend_id", "=", self.backend.id), ("sku", "=", "004383")]
        )

    def _create(self, *answers, product=None):
        with fake_site(*answers) as site:
            result = self.backend._magento_create_product((product or self.product).id)
        return site, result

    def _messages(self, product=None):
        template = (product or self.product).product_tmpl_id
        template.invalidate_recordset(["message_ids"])
        return template.message_ids

    # -- R-P2: the address of the page --------------------------------------

    def test_r_p2_url_key_is_the_name_then_the_reference(self):
        self.assertEqual(
            self.backend._magento_url_key("Store banne coffre « Été »", "004383"),
            "store-banne-coffre-ete-004383",
        )
        self.assertEqual(
            self.backend._magento_url_key("Moteur  RS100/IO", "OTV_V19"),
            "moteur-rs100-io-otv_v19",
        )

    # -- T35, R-P1 ----------------------------------------------------------

    def test_t35_an_unknown_reference_is_created_disabled(self):
        site, result = self._create(NOT_FOUND, created(9100, "004383", 140001))
        self.assertEqual(result, "created")
        self.assertEqual([call["method"] for call in site.calls], ["GET", "POST"])
        self.assertTrue(site.calls[0]["url"].endswith("/V1/products/004383"))
        self.assertTrue(site.calls[1]["url"].endswith("/rest/all/V1/products"))
        product = site.calls[1]["json"]["product"]
        self.assertEqual(product["sku"], "004383")
        self.assertEqual(product["name"], "Store banne coffre « Été »")
        self.assertEqual(product["status"], 2, "disabled")
        self.assertEqual(product["type_id"], "simple")
        self.assertEqual(product["attribute_set_id"], 12)
        self.assertEqual(product["weight"], 12.5)
        # Q10: the price is required by the site at the creation only; the
        # product is disabled and the Magento team sets it.
        self.assertEqual(product["price"], 0)
        attributes = {
            attribute["attribute_code"]: attribute["value"]
            for attribute in product["custom_attributes"]
        }
        self.assertEqual(attributes["url_key"], "store-banne-coffre-ete-004383")
        self.assertNotIn("description", attributes)
        link = self._links()
        self.assertEqual(
            (link.product_id, link.magento_id, link.stock_item_id, link.active),
            (self.product, 9100, 140001, True),
        )
        self.assertIn("disabled", self._messages()[0].body)

    def test_t35_second_click_links_and_overwrites_nothing(self):
        self._create(NOT_FOUND, created(9100, "004383"))
        self._links().unlink()
        site, result = self._create(created(9100, "004383", 140001))
        self.assertEqual(result, "linked")
        self.assertEqual([call["method"] for call in site.calls], ["GET"])
        link = self._links()
        self.assertEqual((link.product_id, link.magento_id), (self.product, 9100))
        self.assertIn("nothing was written", self._messages()[0].body)

    def test_r_p1_an_existing_link_is_updated_not_doubled(self):
        self.env["magento.product"].create(
            {
                "backend_id": self.backend.id,
                "sku": "004383",
                "magento_id": 1,
                "active": False,
            }
        )
        self._create(created(9100, "004383", 140001))
        link = self._links().with_context(active_test=False)
        self.assertEqual(len(link), 1)
        self.assertEqual(
            (link.product_id, link.magento_id, link.active),
            (self.product, 9100, True),
        )

    # -- R-G5: errors --------------------------------------------------------

    def test_a_refusal_of_the_site_is_told_and_not_tried_again(self):
        site, result = self._create(
            NOT_FOUND,
            FakeResponse(
                400, {"message": "URL key for specified store already exists."}
            ),
        )
        self.assertEqual(result, "refused")
        self.assertFalse(self._links())
        body = self._messages()[0].body
        self.assertIn("URL key for specified store already exists.", body)
        alerts = self.backend.message_ids.filtered(
            lambda m: self.manager.partner_id in m.partner_ids
        )
        self.assertIn("004383", alerts[0].body)

    def test_a_passing_failure_is_tried_again(self):
        with self.assertRaises(RetryableJobError):
            self._create(FakeResponse(503, {}))
        self.assertFalse(self._links())

    def test_after_the_last_try_a_passing_failure_is_told(self):
        delayed = self.backend.with_delay(max_retries=5)._magento_create_product(
            self.product.id
        )
        job = self.env["queue.job"].search([("uuid", "=", delayed.uuid)])
        job.retry = 4
        try:
            with fake_site(FakeResponse(503, {})):
                self.backend.with_context(job_uuid=job.uuid)._magento_create_product(
                    self.product.id
                )
        except RetryableJobError as exc:
            self.assertIn("HTTP 503", str(exc))
        self.assertIn("not available", self._messages()[0].body)

    def test_an_access_refused_is_told_at_once(self):
        site, result = self._create(FakeResponse(401, {"message": "Unauthorized"}))
        self.assertEqual(result, "refused")
        self.assertIn("refuses the access token", self._messages()[0].body)

    # -- the button ----------------------------------------------------------

    def test_the_button_plans_one_task_per_site(self):
        other = self.env["magento.backend"].create(
            {"name": "Other", "tech_name": "other_site", "location": False}
        )
        with trap_jobs() as trap:
            self.product.with_user(self.article_keeper).action_magento_create()
            self.product.with_user(self.article_keeper).action_magento_create()
        trap.assert_jobs_count(1, only=self.backend._magento_create_product)
        self.assertEqual(trap.enqueued_jobs[0].recordset, self.backend)
        self.assertNotIn(other, [job.recordset for job in trap.enqueued_jobs])

    def test_the_button_of_the_sheet_works_on_its_only_variant(self):
        with trap_jobs() as trap:
            self.product.product_tmpl_id.with_user(
                self.article_keeper
            ).action_magento_create()
        trap.assert_jobs_count(1)
        self.assertEqual(trap.enqueued_jobs[0].args, (self.product.id,))

    def test_the_button_is_for_the_people_who_keep_the_articles(self):
        with self.assertRaises(AccessError):
            self.product.with_user(self.seller).action_magento_create()

    def test_the_button_asks_for_a_reference_and_a_site(self):
        self.product.default_code = False
        with self.assertRaisesRegex(UserError, "reference"):
            self.product.with_user(self.article_keeper).action_magento_create()
        self.product.default_code = "004383"
        self.backend.location = False
        with self.assertRaisesRegex(UserError, "address"):
            self.product.with_user(self.article_keeper).action_magento_create()

    def test_a_reference_emptied_after_the_click_is_told_on_the_article(self):
        self.product.default_code = False
        site, result = self._create()
        self.assertEqual(result, "refused")
        self.assertFalse(site.calls)
        self.assertIn("internal reference", self._messages()[0].body)
