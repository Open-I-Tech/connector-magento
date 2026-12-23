# pylint: disable=protected-access
"""R-D1 (last successful pass of each flow) and R-D3 (silence alert)."""

from datetime import timedelta
from unittest import mock

from odoo import fields
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import MagentoCase

NOW = fields.Datetime.from_string("2027-01-11 10:00:00")


@tagged("post_install", "-at_install")
class TestFlow(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dev = new_test_user(
            cls.env,
            login="magento_dev",
            groups="base.group_user,magento_base.group_magento_manager",
        )

    def setUp(self):
        super().setUp()
        self.flow = self.backend._magento_flow("orders", "Order import")
        self.flow.last_success_at = NOW - timedelta(minutes=10)

    @mute_logger("odoo.addons.magento_base.models.magento_backend")
    def _check_at(self, when):
        with mock.patch(
            "odoo.addons.magento_base.models.magento_flow.fields.Datetime.now",
            return_value=when,
        ):
            self.env["magento.backend"]._cron_check_silence()

    def _alerts(self):
        return self.backend.message_ids.filtered(
            lambda m: self.dev.partner_id in m.partner_ids
        )

    def test_flow_is_created_once(self):
        self.assertEqual(self.backend._magento_flow("orders", "x"), self.flow)
        self.assertEqual(len(self.backend.flow_ids), 1)

    def test_success_and_failure_are_recorded(self):
        with mock.patch(
            "odoo.addons.magento_base.models.magento_flow.fields.Datetime.now",
            return_value=NOW,
        ):
            self.flow._record_failure("GET orders: HTTP 503")
            self.assertEqual(self.flow.last_failure_at, NOW)
            self.assertEqual(self.flow.last_failure_message, "GET orders: HTTP 503")
            self.flow._record_success()
        self.assertEqual(self.flow.last_success_at, NOW)

    def test_no_alert_within_two_hours(self):
        self._check_at(NOW + timedelta(hours=1, minutes=45))
        self.assertFalse(self._alerts())

    def test_one_alert_per_outage(self):
        """T42: two hours without a successful pass: one alert, only one."""
        self._check_at(NOW + timedelta(hours=2, minutes=1))
        self.assertEqual(len(self._alerts()), 1)
        self.assertIn("Order import", self._alerts().body)
        self._check_at(NOW + timedelta(hours=5))
        self.assertEqual(len(self._alerts()), 1)

    def test_a_new_outage_alerts_again(self):
        self._check_at(NOW + timedelta(hours=3))
        self.flow.last_success_at = NOW + timedelta(hours=4)
        self._check_at(NOW + timedelta(hours=5))
        self.assertEqual(len(self._alerts()), 1)
        self._check_at(NOW + timedelta(hours=6, minutes=5))
        self.assertEqual(len(self._alerts()), 2)

    def test_a_flow_never_successful_counts_from_its_creation(self):
        self.flow.last_success_at = False
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE magento_flow SET create_date = %s WHERE id = %s",
            (NOW, self.flow.id),
        )
        self.flow.invalidate_recordset()
        self._check_at(NOW + timedelta(hours=1))
        self.assertFalse(self._alerts())
        self._check_at(NOW + timedelta(hours=3))
        self.assertEqual(len(self._alerts()), 1)

    def test_the_alert_gives_the_last_error(self):
        self.flow.write(
            {"last_failure_at": NOW, "last_failure_message": "GET orders: HTTP 503"}
        )
        self._check_at(NOW + timedelta(hours=3))
        self.assertIn("GET orders: HTTP 503", self._alerts().body)

    def test_without_manager_the_administrators_are_told(self):
        """An alert never reaches nobody (pitfall 148.5)."""
        group = self.env.ref("magento_base.group_magento_manager")
        group.user_ids = [(5, 0, 0)]
        self.assertFalse(group.all_user_ids)
        admin = new_test_user(
            self.env, login="magento_admin", groups="base.group_system"
        )
        self._check_at(NOW + timedelta(hours=3))
        alert = self.backend.message_ids.filtered(
            lambda m: admin.partner_id in m.partner_ids
        )
        self.assertEqual(len(alert), 1)

    def test_the_alert_is_in_the_language_of_the_managers(self):
        """The scheduled action runs without language: the alert must not be
        left in English for a French team (CLAUDE.md 7)."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["magento_base"], ["fr_FR"])
        self.dev.lang = "fr_FR"
        self._check_at(NOW + timedelta(hours=3))
        body = self._alerts().body
        self.assertIn("Aucun passage réussi", body)
        self.assertIn("dernier succès le", body)
        self.assertNotIn("No successful pass", body)

    def test_the_check_does_not_write_the_flow_row(self):
        """The flow row has one writer, its pass (pitfall 148.2)."""
        with mock.patch.object(
            type(self.flow), "write", autospec=True, side_effect=AssertionError
        ):
            self._check_at(NOW + timedelta(hours=3))
        self.assertEqual(len(self._alerts()), 1)
        self.assertEqual(self.flow.silence_alert_at, NOW + timedelta(hours=3))

    def test_a_pass_under_the_technical_user(self):
        """A pass runs as a plain user: it finds and records its flow."""
        robot = new_test_user(self.env, login="magento_robot", groups="base.group_user")
        backend = self.backend.with_user(robot)
        flow = backend._magento_flow("stock", "Stock")
        flow._record_success()
        flow._record_failure("x")
        self.assertEqual(backend._magento_flow("stock", "Stock"), flow)

    def test_unmonitored_and_archived_sites_do_not_alert(self):
        self.flow.monitor_silence = False
        self._check_at(NOW + timedelta(hours=3))
        self.assertFalse(self._alerts())
        self.flow.monitor_silence = True
        self.backend.active = False
        self._check_at(NOW + timedelta(hours=3))
        self.assertFalse(self._alerts())

    def test_the_delay_is_a_setting(self):
        self.backend.silence_delay = 1
        self._check_at(NOW + timedelta(hours=1, minutes=11))
        self.assertEqual(len(self._alerts()), 1)

    # -- Lot 5: a flow that passes once a night ------------------------------

    def test_a_flow_of_its_own_delay_is_silent_after_it_only(self):
        """M1 of the review: a nightly flow must not alert two hours after
        its pass, every day."""
        nightly = self.backend._magento_flow("nightly", "Nightly", silence_delay=26)
        self.assertEqual(nightly.silence_delay, 26)
        nightly.last_success_at = NOW - timedelta(minutes=10)
        self._check_at(NOW + timedelta(hours=3))
        self.assertIn("Order import", self._alerts()[0].body)
        self.assertNotIn("Nightly", self._alerts()[0].body)
        self._check_at(NOW + timedelta(hours=27))
        self.assertIn("Nightly", self._alerts()[0].body)

    def test_the_delay_of_a_flow_is_given_at_its_creation_only(self):
        self.assertFalse(self.flow.silence_delay)
        self.assertEqual(
            self.backend._magento_flow("orders", "x", silence_delay=26), self.flow
        )
        self.assertFalse(self.flow.silence_delay)
