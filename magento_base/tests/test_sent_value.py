# pylint: disable=protected-access
"""Send the change only (R-G6): the last value accepted by the site is kept
and compared; a refused value is not tried again until it changes; « Resend
everything » sends everything again."""

from unittest import mock

from odoo import fields
from odoo.tests import tagged

from .common import MagentoCase

MODEL = "res.partner"
NOW = fields.Datetime.from_string("2027-01-11 10:00:00")
LATER = fields.Datetime.from_string("2027-01-11 10:30:00")


def at(moment):
    return mock.patch(
        "odoo.addons.magento_base.models.magento_backend.fields.Datetime.now",
        return_value=moment,
    )


@tagged("post_install", "-at_install")
class TestSentValue(MagentoCase):
    def _to_send(self, values):
        return self.backend._magento_values_to_send(MODEL, values)

    def test_a_value_never_sent_is_to_send(self):
        values = {(1, "stock"): {"qty": 3}, (2, "stock"): {"qty": 0}}
        self.assertEqual(self._to_send(values), values)

    def test_an_accepted_value_is_not_sent_again(self):
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.assertEqual(self._to_send({(1, "stock"): {"qty": 3}}), {})

    def test_the_comparison_does_not_depend_on_the_order_of_the_keys(self):
        self.backend._magento_record_accepted(
            MODEL, 1, "stock", {"qty": 3, "backorders": 1}
        )
        self.assertEqual(self._to_send({(1, "stock"): {"backorders": 1, "qty": 3}}), {})

    def test_a_changed_value_is_to_send(self):
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 2}}), {(1, "stock"): {"qty": 2}}
        )

    def test_each_key_of_a_record_is_compared_on_its_own(self):
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        values = {(1, "stock"): {"qty": 3}, (1, "attributes"): {"Stock_F": 3}}
        self.assertEqual(self._to_send(values), {(1, "attributes"): {"Stock_F": 3}})

    def test_the_values_of_another_site_do_not_count(self):
        other = self.env["magento.backend"].create(
            {"name": "Other site", "tech_name": "other_site"}
        )
        other._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 3}}), {(1, "stock"): {"qty": 3}}
        )

    def test_a_refused_value_is_not_tried_again(self):
        """T30: refused by a 400, it stays to send, but is not sent again."""
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.backend._magento_record_refused(
            MODEL, 1, "stock", {"qty": 2}, "HTTP 400: invalid qty"
        )
        self.assertEqual(self._to_send({(1, "stock"): {"qty": 2}}), {})
        row = self.backend._magento_sent_value(MODEL, 1, "stock")
        # Still to send: the value accepted by the site is the old one.
        self.assertEqual(row._accepted(), {"qty": 3})
        self.assertEqual(row.refused_message, "HTTP 400: invalid qty")

    def test_a_refused_value_that_changes_is_sent(self):
        self.backend._magento_record_refused(MODEL, 1, "stock", {"qty": 2}, "400")
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 1}}), {(1, "stock"): {"qty": 1}}
        )

    def test_an_accepted_value_forgets_the_refusal(self):
        self.backend._magento_record_refused(MODEL, 1, "stock", {"qty": 2}, "400")
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 1})
        row = self.backend._magento_sent_value(MODEL, 1, "stock")
        self.assertFalse(row.refused_values)
        self.assertFalse(row.refused_message)
        # Back to the refused value: it is a change, it is sent.
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 2}}), {(1, "stock"): {"qty": 2}}
        )

    def test_resend_everything_sends_the_accepted_and_the_refused_values(self):
        with at(NOW):
            self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
            self.backend._magento_record_refused(MODEL, 2, "stock", {"qty": 2}, "400")
        with at(LATER):
            self.backend.action_magento_resend_all()
        values = {(1, "stock"): {"qty": 3}, (2, "stock"): {"qty": 2}}
        self.assertEqual(self._to_send(values), values)
        self.assertEqual(self.backend.resend_all_from, LATER)

    def test_after_resend_everything_a_value_accepted_again_is_not_sent(self):
        with at(NOW):
            self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        with at(LATER):
            self.backend.action_magento_resend_all()
            self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.assertEqual(self._to_send({(1, "stock"): {"qty": 3}}), {})

    def test_resend_everything_does_not_write_the_sent_values(self):
        """The button writes on the site only: the passes that write the sent
        values are never in conflict with it."""
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        row = self.backend._magento_sent_value(MODEL, 1, "stock")
        with mock.patch.object(
            type(row), "write", autospec=True, side_effect=AssertionError
        ):
            self.backend.action_magento_resend_all()

    def test_one_row_per_record_and_key(self):
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 4})
        rows = self.env["magento.sent.value"].search(
            [("backend_id", "=", self.backend.id)]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows._accepted(), {"qty": 4})

    def test_reading_the_sent_values_is_one_query(self):
        """No query per record: a pass compares thousands of products. Three
        queries: the site, the rows, their values."""
        for res_id in range(1, 6):
            self.backend._magento_record_accepted(
                MODEL, res_id, "stock", {"qty": res_id}
            )
        self.env.invalidate_all()
        values = {(res_id, "stock"): {"qty": 0} for res_id in range(1, 40)}
        with self.assertQueryCount(3):
            self._to_send(values)

    def test_resend_everything_in_the_same_second_still_sends(self):
        """The press is counted, not dated: a value recorded in the same
        second as the press is sent again."""
        with at(NOW):
            self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
            self.backend.action_magento_resend_all()
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 3}}), {(1, "stock"): {"qty": 3}}
        )

    def test_a_refusal_after_resend_everything_forgets_the_old_acceptance(self):
        self.backend._magento_record_accepted(MODEL, 1, "stock", {"qty": 3})
        self.backend.action_magento_resend_all()
        self.backend._magento_record_refused(MODEL, 1, "stock", {"qty": 2}, "400")
        self.assertEqual(self._to_send({(1, "stock"): {"qty": 2}}), {})
        # Back to the value accepted before the press: sent again.
        self.assertEqual(
            self._to_send({(1, "stock"): {"qty": 3}}), {(1, "stock"): {"qty": 3}}
        )
