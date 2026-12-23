# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Flows of a site: the last successful pass of each, and its silence alert.

A flow is a periodic exchange (catch-up of the orders, sending of the stock).
Rules for the code that records a pass, so that two transactions never write
the same row (a write conflict rolls back a whole task):

- **one writer per flow row**: the scheduled pass of the flow, which Odoo never
  runs twice at once. A task per order never records on a flow;
- record a **failure after** the savepoint or the transaction of the failed
  call is rolled back, never inside it: it would be rolled back with it.

The silence check never writes a flow row: the date of its alert is on a row
of its own (``magento.flow.alert``), which it alone writes.
"""

from datetime import timedelta

from odoo import api, fields, models


class MagentoFlow(models.Model):
    _name = "magento.flow"
    _description = "Magento Flow"
    _order = "backend_id, name"

    backend_id = fields.Many2one(
        "magento.backend", string="Site", required=True, ondelete="cascade"
    )
    code = fields.Char(
        required=True,
        readonly=True,
        help="Technical code of the flow, fixed by the module that runs it.",
    )
    name = fields.Char(
        required=True, help="Name of the flow, as it appears in the alerts."
    )
    silence_delay = fields.Integer(
        string="Silence alert after (hours)",
        help="Hours without a successful pass before the silence alert of this "
        "flow. 0: the delay set on the site. A flow that passes once a night "
        "has more than a day.",
    )
    monitor_silence = fields.Boolean(
        string="Alert on silence",
        default=True,
        help="Tell the managers when this flow has had no successful pass for "
        "the delay set on the site.",
    )
    last_success_at = fields.Datetime(
        string="Last successful pass",
        readonly=True,
        copy=False,
        help="End of the last pass of this flow that went through. Written by "
        "the pass itself.",
    )
    last_failure_at = fields.Datetime(
        string="Last failure",
        readonly=True,
        copy=False,
        help="Date of the last pass of this flow that failed. A later success "
        "does not empty it.",
    )
    last_failure_message = fields.Char(
        string="Last error",
        readonly=True,
        copy=False,
        help="What the last failed pass met, as the site or Odoo said it.",
    )
    note = fields.Char(
        string="Remark of the last pass",
        readonly=True,
        copy=False,
        help="What the last pass left aside without failing (for instance a "
        "store view without pricelist). Written by the pass itself.",
    )
    alert_ids = fields.One2many("magento.flow.alert", "flow_id")
    silence_alert_at = fields.Datetime(
        string="Silence alert sent",
        compute="_compute_silence_alert_at",
        help="Date of the last silence alert. A new alert is sent only after "
        "a successful pass followed by a new silence.",
    )

    _code_uniq = models.Constraint(
        "unique(backend_id, code)", "A flow of a site exists only once."
    )

    @api.depends("alert_ids.alerted_at")
    def _compute_silence_alert_at(self):
        for flow in self:
            flow.silence_alert_at = flow.sudo().alert_ids[:1].alerted_at

    def _record_success(self, note=None):
        """:param note: what the pass left aside without failing (False: none);
        None leaves the remark as the pass wrote it"""
        vals = {"last_success_at": fields.Datetime.now()}
        if note is not None:
            vals["note"] = note
        self.sudo().write(vals)

    def _record_failure(self, message):
        self.sudo().write(
            {
                "last_failure_at": fields.Datetime.now(),
                "last_failure_message": (message or "")[:250],
            }
        )

    def _silence_reference(self):
        """Start of the silence: the last success, or the creation."""
        self.ensure_one()
        return self.last_success_at or self.create_date

    def _last_success_label(self):
        self.ensure_one()
        if not self.last_success_at:
            return self.env._("never successful")
        return self.env._(
            "last success on %(date)s UTC",
            date=fields.Datetime.to_string(self.last_success_at),
        )

    def _last_failure_label(self):
        self.ensure_one()
        if not self.last_failure_at:
            return self.env._("No failure recorded.")
        return self.env._(
            "Last error on %(date)s UTC: %(error)s",
            date=fields.Datetime.to_string(self.last_failure_at),
            error=self.last_failure_message or "-",
        )

    def _check_silence(self):
        now = fields.Datetime.now()
        flows = self.sudo().search(
            [("monitor_silence", "=", True), ("backend_id.active", "=", True)]
        )
        due = self.browse()
        for flow in flows:
            delay = flow.silence_delay or flow.backend_id.silence_delay
            reference = flow._silence_reference()
            if not delay or not reference:
                continue
            if now - reference < timedelta(hours=delay):
                continue
            alerted = flow.silence_alert_at
            if alerted and alerted >= reference:
                continue  # already told for this outage
            due |= flow
        Alert = self.env["magento.flow.alert"].sudo()
        for flow in due:
            if flow.alert_ids:
                flow.alert_ids.sudo().alerted_at = now
            else:
                Alert.create({"flow_id": flow.id, "alerted_at": now})
        for backend in due.backend_id:
            backend._magento_notify_silence(
                due.filtered(lambda f, b=backend: f.backend_id == b)
            )


class MagentoFlowAlert(models.Model):
    """Date of the silence alert of a flow, written by the silence check only."""

    _name = "magento.flow.alert"
    _description = "Magento Flow Silence Alert"

    flow_id = fields.Many2one(
        "magento.flow", required=True, ondelete="cascade", index=True
    )
    alerted_at = fields.Datetime(required=True)

    _flow_uniq = models.Constraint(
        "unique(flow_id)", "A flow has one silence alert row only."
    )
