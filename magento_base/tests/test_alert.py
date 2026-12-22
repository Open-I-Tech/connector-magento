# pylint: disable=protected-access
"""Alerts of a pass (R-G5): told to the managers, written in a transaction of
their own, so that the rollback of the pass does not take them away."""

from unittest import mock

from odoo.tests import new_test_user, tagged

from .common import MagentoCase


@tagged("post_install", "-at_install")
class TestAlert(MagentoCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dev = new_test_user(
            cls.env,
            login="magento_dev_alert",
            groups="base.group_user,magento_base.group_magento_manager",
        )

    def setUp(self):
        super().setUp()
        # registry.cursor() gives a cursor on the transaction of the test.
        self.registry_enter_test_mode()

    def _alerts(self):
        self.backend.invalidate_recordset(["message_ids"])
        return self.backend.message_ids.filtered(
            lambda m: self.dev.partner_id in m.partner_ids
        )

    def test_the_alert_goes_to_the_managers(self):
        self.backend._magento_alert("Stock of the products", ["004383: HTTP 400"])
        alert = self._alerts()
        self.assertEqual(len(alert), 1)
        self.assertIn("004383: HTTP 400", alert.body)
        self.assertIn("Stock of the products", alert.body)

    def test_the_alert_has_its_own_transaction(self):
        with mock.patch.object(
            self.registry, "cursor", wraps=self.registry.cursor
        ) as cursor:
            self.backend._magento_alert("Stock of the products", ["x"])
        self.assertEqual(cursor.call_count, 1)
        self.assertEqual(len(self._alerts()), 1)

    def test_the_alert_is_not_written_by_the_cursor_of_the_pass(self):
        """The cursor of the pass may be rolled back: the alert is posted by
        another one."""
        cursors = []
        thread = type(self.backend)
        original = thread.message_post

        def spy(record, **kwargs):
            cursors.append(record.env.cr)
            return original(record, **kwargs)

        with mock.patch.object(thread, "message_post", spy):
            self.backend._magento_alert("Stock of the products", ["x"])
        self.assertEqual(len(cursors), 1)
        self.assertIsNot(cursors[0], self.env.cr)

    def test_the_alert_works_for_the_technical_user(self):
        robot = new_test_user(
            self.env, login="magento_robot2", groups="base.group_user"
        )
        self.backend.with_user(robot)._magento_alert("Orders", ["x"])
        self.assertEqual(len(self._alerts()), 1)

    def test_a_long_list_is_cut(self):
        lines = [f"line {n}" for n in range(500)]
        self.backend._magento_alert("Orders", lines)
        body = self._alerts().body
        self.assertIn("line 0", body)
        self.assertNotIn("line 499", body)
        self.assertIn("450", body)  # the number of lines left out
