# pylint: disable=protected-access
"""Settings of the site (R-G2), guard of a copy (R-G8), store views, jobs."""

from unittest import mock

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.server_environment.tests.common import ServerEnvironmentCase

from ..client import (
    MagentoDataError,
    MagentoNotConfigured,
    MagentoTransientError,
    magento_job_errors,
)
from .common import LOCATION, FakeResponse, MagentoCase, fake_site

STORE_VIEWS = [
    {"id": 0, "code": "admin", "name": "Admin", "website_id": 0},
    {"id": 1, "code": "avosdim_fr", "name": "Avosdim FR", "website_id": 1},
    {"id": 5, "code": "avosdim_de", "name": "Avosdim DE", "website_id": 1},
]


@tagged("post_install", "-at_install")
class TestBackend(MagentoCase):
    def test_client_of_a_configured_site(self):
        with fake_site(FakeResponse(200, [])) as site:
            self.backend._magento_client().call("GET", "store/storeViews")
        self.assertEqual(
            site.calls[0]["url"], LOCATION + "/rest/all/V1/store/storeViews"
        )

    def test_no_call_without_address(self):
        self.backend.location = False
        with fake_site() as site:
            with self.assertRaises(MagentoNotConfigured):
                self.backend._magento_client()
        self.assertFalse(site.calls)

    def test_no_call_without_token(self):
        with mock.patch(
            "odoo.addons.magento_base.models.magento_backend.MagentoBackend"
            "._magento_token",
            return_value="",
        ):
            with self.assertRaises(MagentoNotConfigured):
                self.backend._magento_client()

    def test_no_call_from_a_neutralized_database(self):
        """R-G8: even with an address and a token, a copy calls nothing."""
        self.env["ir.config_parameter"].sudo().set_param(
            "database.is_neutralized", True
        )
        with self.assertRaises(MagentoNotConfigured):
            self.backend._magento_client()

    def test_address_must_be_https(self):
        with self.assertRaises(ValidationError):
            self.backend.location = "http://magento.example.test"

    def test_sync_store_views(self):
        """The store views are read from the site; admin is left aside."""
        self.backend.store_view_ids = [
            (0, 0, {"magento_id": 5, "code": "old_de", "name": "Old"})
        ]
        with fake_site(FakeResponse(200, STORE_VIEWS)):
            self.backend.action_sync_store_views()
        views = self.backend.store_view_ids.sorted("magento_id")
        self.assertEqual(views.mapped("code"), ["avosdim_fr", "avosdim_de"])
        self.assertEqual(views.mapped("magento_id"), [1, 5])
        # Read again: nothing duplicated.
        with fake_site(FakeResponse(200, STORE_VIEWS)):
            self.backend.action_sync_store_views()
        self.assertEqual(len(self.backend.store_view_ids), 2)

    def test_client_under_the_technical_user(self):
        """A task runs as the technical user, a plain user: the call goes."""
        robot = new_test_user(self.env, login="magento_robot", groups="base.group_user")
        with fake_site(FakeResponse(200, [])) as site:
            self.backend.with_user(robot)._magento_call("GET", "store/storeViews")
        self.assertEqual(len(site.calls), 1)

    def test_buttons_say_what_to_do(self):
        """No traceback, no English technical text, a way out (CLAUDE.md 7)."""
        self.backend.location = False
        with self.assertRaises(UserError) as caught:
            self.backend.action_sync_store_views()
        self.assertIn("Site address", str(caught.exception))
        self.backend.location = LOCATION
        with fake_site(FakeResponse(401, {"message": "x"})):
            with self.assertRaises(UserError) as caught:
                self.backend.action_sync_store_views()
        self.assertIn("refuses the access token", str(caught.exception))
        with mock.patch(
            "odoo.addons.magento_base.models.magento_backend.MagentoBackend"
            "._magento_token",
            return_value="",
        ):
            action = self.backend.action_test_connection()
        self.assertIn("[magento_backend.test_site]", action["params"]["message"])

    def test_constraints(self):
        for vals in ({"timeout": 0}, {"silence_delay": -1}):
            with self.subTest(vals=vals), self.assertRaises(ValidationError):
                self.backend.write(vals)
        robot = new_test_user(self.env, login="magento_robot", groups="base.group_user")
        self.backend.user_id = robot
        with self.assertRaises(ValidationError):
            self.env["magento.backend"].create(
                {"name": "Other", "tech_name": "other", "user_id": robot.id}
            )

    def test_test_connection_tells_the_result(self):
        with fake_site(FakeResponse(200, STORE_VIEWS)):
            action = self.backend.action_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        with fake_site(FakeResponse(401, {"message": "x"})):
            action = self.backend.action_test_connection()
        self.assertEqual(action["params"]["type"], "danger")


@tagged("post_install", "-at_install")
class TestJobErrors(MagentoCase):
    def test_transient_error_is_retried(self):
        with self.assertRaises(RetryableJobError):
            with magento_job_errors():
                raise MagentoTransientError("GET orders/1: timeout")

    def test_data_error_is_not_retried(self):
        with self.assertRaises(MagentoDataError):
            with magento_job_errors():
                raise MagentoDataError("GET orders/1: HTTP 404", status=404)


@tagged("post_install", "-at_install")
class TestToken(ServerEnvironmentCase):
    def setUp(self):
        super().setUp()
        self.backend = self.env["magento.backend"].create(
            {"name": "Site", "tech_name": "site_x", "location": LOCATION}
        )

    def test_token_is_read_from_the_server_configuration(self):
        with self.load_config(public="[magento_backend.site_x]\ntoken=from-conf\n"):
            self.backend.invalidate_recordset()
            self.assertEqual(self.backend._magento_token(), "from-conf")

    def test_without_configuration_there_is_no_token(self):
        with self.load_config(public=""):
            self.backend.invalidate_recordset()
            self.assertEqual(self.backend._magento_token(), "")

    def test_a_manager_never_reads_the_token(self):
        """The token is never given to a screen nor to a read (R-G2)."""
        manager = new_test_user(
            self.env,
            login="magento_manager",
            groups="base.group_user,magento_base.group_magento_manager",
        )
        conf = "[magento_backend.site_x]\ntoken=from-conf\n"
        with self.load_config(public=conf):
            backend = self.backend.with_user(manager)
            backend.invalidate_recordset()
            self.assertTrue(backend.token_configured)
            with self.assertRaises(AccessError):
                backend.read(["token"])
            data = backend.read()[0]
            self.assertNotIn("from-conf", str(data))
        with self.load_config(public=""):
            self.backend.invalidate_recordset()
            self.assertFalse(self.backend.token_configured)

    def test_token_cannot_be_stored_in_the_database(self):
        with self.load_config(public=""):
            with self.assertRaises(UserError):
                self.backend.write({"token": "typed-in-odoo"})
        self.env.cr.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'magento_backend' AND column_name LIKE 'token%%'"
        )
        self.assertFalse(self.env.cr.fetchall())
