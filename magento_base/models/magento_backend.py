# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging

from markupsafe import Markup

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import str2bool

from ..client import (
    MagentoAuthError,
    MagentoClient,
    MagentoError,
    MagentoNotConfigured,
)

_logger = logging.getLogger(__name__)


class MagentoBackend(models.Model):
    """A Magento site.

    The address is a setting of the database; the token is read from the
    configuration of the server (section ``[magento_backend.<tech_name>]``,
    key ``token``), never from the database nor from a repository, and never
    shown on a screen nor returned by a read.
    """

    _name = "magento.backend"
    _description = "Magento Site"
    _inherit = ["mail.thread", "server.env.techname.mixin", "server.env.mixin"]
    _order = "name"

    name = fields.Char(
        required=True,
        help="Name of the site, as the users know it. It names the site in the "
        "alerts and in the tasks.",
    )
    active = fields.Boolean(default=True)
    location = fields.Char(
        string="Site address",
        tracking=True,
        help="Address of the Magento site, for instance https://www.example.com. "
        "Empty: Odoo calls nothing on this site. A copy of the database is "
        "emptied of it.",
    )
    # Read from the server configuration only; readable by the system
    # administrators only, never put on a view. The screens show
    # token_configured instead.
    token = fields.Char(
        string="Access token",
        groups="base.group_system",
        help="Read from the configuration of the server, never stored in "
        "the database. Empty: Odoo calls nothing on this site.",
    )
    token_configured = fields.Boolean(
        string="Token set on the server",
        compute="_compute_token_configured",
        help="Ticked when the configuration of the server gives an access "
        "token for this site (section [magento_backend.<technical name>], key "
        "token). The token itself is never shown. Not ticked: Odoo calls "
        "nothing on this site; ask the administrator of the server.",
    )
    timeout = fields.Integer(
        string="Wait for an answer (seconds)",
        default=30,
        help="Longest wait for an answer of the site to one call. Past it, the "
        "call is a passing failure and is tried again later.",
    )
    user_id = fields.Many2one(
        "res.users",
        string="Technical user",
        help="Account under which Odoo works for this site: it receives the "
        "signals of the site and runs the tasks. Never a person. One active "
        "site per technical user.",
    )
    silence_delay = fields.Integer(
        string="Silence alert after (hours)",
        default=2,
        help="When a watched flow has had no successful pass for this number "
        "of hours, the managers of Magento are told, once per outage. 0: no "
        "alert.",
    )
    store_view_ids = fields.One2many(
        "magento.store.view", "backend_id", string="Store views"
    )
    flow_ids = fields.One2many("magento.flow", "backend_id", string="Flows")

    @property
    def _server_env_fields(self):
        base_fields = super()._server_env_fields
        base_fields["token"] = {
            "no_default_field": True,
            "compute_default": "_compute_token_no_default",
            "inverse_default": "_inverse_token_no_default",
        }
        return base_fields

    def _compute_token_no_default(self):
        for backend in self:
            backend.token = False

    def _inverse_token_no_default(self):
        raise UserError(
            self.env._(
                "The access token of a Magento site is set in the configuration "
                "file of the server, not in Odoo. Ask the administrator of the "
                "server."
            )
        )

    def _compute_token_configured(self):
        for backend in self:
            backend.token_configured = bool(backend._magento_token())

    @api.constrains("location")
    def _check_location(self):
        for backend in self:
            if backend.location and not backend.location.startswith("https://"):
                raise ValidationError(
                    self.env._(
                        "The address of the Magento site %(site)s must start with "
                        "https://: the token would otherwise travel in clear.",
                        site=backend.name,
                    )
                )

    @api.constrains("timeout", "silence_delay")
    def _check_delays(self):
        for backend in self:
            if backend.timeout <= 0 or backend.silence_delay < 0:
                raise ValidationError(
                    self.env._(
                        "On the Magento site %(site)s, the wait for an answer must "
                        "be more than 0 seconds, and the silence alert 0 hours or "
                        "more.",
                        site=backend.name,
                    )
                )

    @api.constrains("user_id", "active")
    def _check_one_site_per_user(self):
        for backend in self.filtered(lambda b: b.active and b.user_id):
            others = self.search_count(
                [("user_id", "=", backend.user_id.id), ("id", "!=", backend.id)]
            )
            if others:
                raise ValidationError(
                    self.env._(
                        "The technical user %(user)s already works for another "
                        "active Magento site: give each site its own technical "
                        "user, or archive the other site.",
                        user=backend.user_id.name,
                    )
                )

    # --- Calls --------------------------------------------------------------

    def _magento_token(self):
        """Token read from the configuration of the server only."""
        self.ensure_one()
        backend = self.sudo()
        if not backend._server_env_has_key_defined("token"):
            return ""
        return backend.token or ""

    def _magento_client(self):
        """Client of the site; raise MagentoNotConfigured if no call may go.

        Works for any user that may use the site (the technical user of a
        task): the settings are read as superuser.
        """
        self.ensure_one()
        backend = self.sudo()
        neutralized = str2bool(
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("database.is_neutralized", "False"),
            False,
        )
        if neutralized:
            raise MagentoNotConfigured(
                f"Magento site {self.id}: neutralized database, no call",
                reason="neutralized",
            )
        if not backend.location:
            raise MagentoNotConfigured(
                f"Magento site {self.id}: no address", reason="no_address"
            )
        token = backend._magento_token()
        if not token:
            raise MagentoNotConfigured(
                f"Magento site {self.id}: no token", reason="no_token"
            )
        return MagentoClient(backend.location, token, timeout=backend.timeout or 30)

    def _magento_call(self, method, path, **kwargs):
        return self._magento_client().call(method, path, **kwargs)

    def _magento_error_text(self, exc):
        """What a person reads for an error of the site: what, where, what to do."""
        self.ensure_one()
        site = self.name
        if isinstance(exc, MagentoNotConfigured):
            if exc.reason == "neutralized":
                return self.env._(
                    "This database is a neutralized copy: it calls no Magento site. "
                    "Nothing to do on a copy."
                )
            if exc.reason == "no_address":
                return self.env._(
                    "The Magento site %(site)s has no address: fill in « Site "
                    "address », then try again.",
                    site=site,
                )
            return self.env._(
                "The Magento site %(site)s has no access token on this server: ask "
                "the administrator of the server to set the key token of the "
                "section [magento_backend.%(tech)s].",
                site=site,
                tech=self.tech_name,
            )
        if isinstance(exc, MagentoAuthError):
            return self.env._(
                "The Magento site %(site)s refuses the access token (HTTP "
                "%(status)s): ask the Magento team to check the integration, and "
                "the administrator of the server to check the token.",
                site=site,
                status=exc.status,
            )
        detail = exc.magento_message or str(exc)
        return self.env._(
            "The Magento site %(site)s did not answer as expected (%(error)s). "
            "Try again in a few minutes; if it lasts, tell the dev service.",
            site=site,
            error=detail,
        )

    # --- Buttons ------------------------------------------------------------

    def _notification(self, kind, message):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"type": kind, "message": message, "sticky": kind != "success"},
        }

    def action_test_connection(self):
        self.ensure_one()
        try:
            views = self._magento_call("GET", "store/storeViews")
        except MagentoError as exc:
            return self._notification("danger", self._magento_error_text(exc))
        return self._notification(
            "success",
            self.env._(
                "The site %(site)s answers: %(count)s store views.",
                site=self.name,
                count=len(views) if isinstance(views, list) else 0,
            ),
        )

    def action_sync_store_views(self):
        """Read the store views of the site; the admin view is left aside."""
        for backend in self:
            try:
                views = backend._magento_call("GET", "store/storeViews") or []
            except MagentoError as exc:
                raise UserError(backend._magento_error_text(exc)) from exc
            existing = {
                view.magento_id: view
                for view in backend.with_context(active_test=False).store_view_ids
            }
            to_create = []
            for data in views:
                if not isinstance(data, dict) or not data.get("id"):
                    continue  # the admin view (id 0), or an unreadable entry
                if not data.get("code"):
                    continue  # a view without code cannot be called
                vals = {
                    "code": data.get("code"),
                    "name": data.get("name"),
                    "website_id": data.get("website_id"),
                }
                view = existing.get(data["id"])
                if view:
                    view.write(vals)
                else:
                    to_create.append(
                        dict(vals, backend_id=backend.id, magento_id=data["id"])
                    )
            if to_create:
                self.env["magento.store.view"].create(to_create)
        return True

    # --- Flows (R-D1, R-D3) -------------------------------------------------

    def _magento_flow(self, code, name):
        """Flow of this site with this code, created the first time.

        Called by the scheduled pass of the flow, its only writer (see
        magento_flow), under the technical user: read and created as
        superuser. Two passes of the same flow never run at once, so the
        search then create does not race.
        """
        self.ensure_one()
        Flow = self.env["magento.flow"].sudo()
        flow = Flow.search([("backend_id", "=", self.id), ("code", "=", code)], limit=1)
        return flow or Flow.create({"backend_id": self.id, "code": code, "name": name})

    @api.model
    def _cron_check_silence(self):
        self.env["magento.flow"]._check_silence()

    def _magento_alert_recipients(self):
        """Partners told of a problem of the site: the managers of Magento.

        Without any active manager, the system administrators, so that an
        alert never reaches nobody.
        """

        def people(group):
            return group.all_user_ids.filtered(
                lambda u: u.active and not u.share and u.id != SUPERUSER_ID
            )

        users = people(self.env.ref("magento_base.group_magento_manager"))
        if not users:
            users = people(self.env.ref("base.group_system"))
        return users.partner_id

    def _magento_notify_silence(self, flows):
        """Tell the managers that these flows of this site are silent."""
        self.ensure_one()
        partners = self._magento_alert_recipients()
        if not partners:
            _logger.error(
                "Magento site %s: silent flows %s and nobody to tell: no active "
                "Magento manager nor system administrator",
                self.id,
                ", ".join(flows.mapped("code")),
            )
        # The scheduled action runs without language: the text is written in
        # the language of the people told (the first one that has one), else
        # in the one of the company, never left in English by default.
        lang = (
            next((p.lang for p in partners if p.lang), False)
            or self.env.company.partner_id.lang
        )
        if lang:
            self = self.with_context(lang=lang)  # noqa: PLW0642
            flows = flows.with_context(lang=lang)
        lines = Markup("").join(
            Markup("<li>%s: %s. %s</li>")
            % (flow.name, flow._last_success_label(), flow._last_failure_label())
            for flow in flows
        )
        body = self.env._(
            "No successful pass for %(hours)s hours on the site %(site)s. Without "
            "it, no order arrives and no error either. Look at the last error of "
            "each flow below and at the tasks in failure.",
            hours=self.silence_delay,
            site=self.name,
        )
        self.sudo().message_post(
            body=Markup("<p>%s</p><ul>%s</ul>") % (body, lines),
            partner_ids=partners.ids,
            subtype_xmlid="mail.mt_comment",
            message_type="notification",
        )
        _logger.warning(
            "Magento site %s: silent flows %s, %s persons told",
            self.id,
            ", ".join(flows.mapped("code")),
            len(partners),
        )
