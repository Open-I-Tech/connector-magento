# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Last value accepted by the site, per record and per kind of value.

Send the change only: a pass computes the values of its records, asks
``magento.backend._magento_values_to_send`` which ones differ from what the
site accepted, sends those, then records each answer. A value refused by the
site for its data is kept apart: it is not sent again until it changes, or
until « Resend everything » is pressed.

Rules for the code that records, as for the flows (see magento_flow): one
writer per kind of record (the pass of the flow that sends it), and a refusal
is recorded after the savepoint of the failed call is rolled back.
"""

import json

from odoo import fields, models


def dumps(values):
    """The stored form of a value: the comparison ignores the order of keys."""
    return json.dumps(values, sort_keys=True, default=str)


class MagentoSentValue(models.Model):
    _name = "magento.sent.value"
    _description = "Magento Sent Value"
    _order = "backend_id, res_model, res_id, key"

    backend_id = fields.Many2one(
        "magento.backend", string="Site", required=True, ondelete="cascade"
    )
    res_model = fields.Char(string="Model", required=True)
    res_id = fields.Integer(string="Record", required=True)
    key = fields.Char(
        required=True,
        help="Which values of the record: one record sends several kinds of "
        "values, compared each on its own (the stock, the attributes, a line).",
    )
    accepted_values = fields.Text(
        help="Last values the site accepted, as they were sent."
    )
    accepted_at = fields.Datetime(help="When the site accepted them.")
    refused_values = fields.Text(
        help="Values the site refused for their data. They are not sent again "
        "until they change, or until « Resend everything »."
    )
    refused_at = fields.Datetime(help="When the site refused them.")
    refused_message = fields.Char(help="What the site answered.")
    resend_count = fields.Integer(
        help="Number of « Resend everything » of the site when the value was "
        "recorded. Lower than the one of the site: the value is sent again."
    )

    _record_key_uniq = models.UniqueIndex(
        "(backend_id, res_model, res_id, key)",
        "A value of a record is kept once per site.",
    )

    def _accepted(self):
        self.ensure_one()
        return json.loads(self.accepted_values) if self.accepted_values else None
