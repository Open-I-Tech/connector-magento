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
from .magento_sent_value import dumps

# Products read per call by « Read the products of the site ».
PAGE_SIZE = 500
# Lines of an alert beyond which the list is cut.
ALERT_LINES = 50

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
    resend_all_count = fields.Integer(
        string="Resend everything: number",
        readonly=True,
        copy=False,
        help="Number of times « Resend everything to the site » was pressed. A "
        "value recorded before the last press is sent again.",
    )
    resend_all_from = fields.Datetime(
        string="Resend everything asked on",
        readonly=True,
        copy=False,
        help="When « Resend everything to the site » was pressed for the last "
        "time. Every value accepted or refused by the site before this press "
        "is sent again at the next pass of each flow, as if it had never been "
        "sent.",
    )
    site_product_ids = fields.One2many(
        "magento.product", "backend_id", string="Products of the site"
    )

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

    def _magento_flow(self, code, name, silence_delay=0):
        """Flow of this site with this code, created the first time.

        :param silence_delay: hours without success before the silence alert
            of this flow, given at its creation only (0: the delay of the
            site); a flow that passes once a night needs more than two hours

        Called by the scheduled pass of the flow, its only writer (see
        magento_flow), under the technical user: read and created as
        superuser. Two passes of the same flow never run at once, so the
        search then create does not race.
        """
        self.ensure_one()
        Flow = self.env["magento.flow"].sudo()
        flow = Flow.search([("backend_id", "=", self.id), ("code", "=", code)], limit=1)
        return flow or Flow.create(
            {
                "backend_id": self.id,
                "code": code,
                "name": name,
                "silence_delay": silence_delay,
            }
        )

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

    # --- Send the change only (R-G6) ----------------------------------------

    def _magento_sent_values(self, res_model, res_ids):
        """{(res_id, key): row} of the values kept for these records."""
        self.ensure_one()
        rows = (
            self.env["magento.sent.value"]
            .sudo()
            .search(
                [
                    ("backend_id", "=", self.id),
                    ("res_model", "=", res_model),
                    ("res_id", "in", list(res_ids)),
                ]
            )
        )
        return {(row.res_id, row.key): row for row in rows}

    def _magento_sent_value(self, res_model, res_id, key):
        self.ensure_one()
        return self._magento_sent_values(res_model, [res_id]).get(
            (res_id, key), self.env["magento.sent.value"]
        )

    def _magento_values_to_send(self, res_model, values):
        """Keep the values that the site has not accepted yet.

        :param values: {(res_id, key): value}, a value being any JSON data
        :return: the same mapping, without the values already accepted and
            without the values the site refused, unless « Resend everything »
            was asked after
        """
        self.ensure_one()
        rows = self._magento_sent_values(res_model, {res_id for res_id, _key in values})
        # A count, not a date: a press in the same second as a recording must
        # send it again.
        resend = self.sudo().resend_all_count
        to_send = {}
        for record_key, value in values.items():
            row = rows.get(record_key)
            if not row or row.resend_count < resend:
                to_send[record_key] = value
                continue
            stored = dumps(value)
            if row.refused_values == stored:
                continue  # refused for its data: not tried again (R-G5)
            if row.accepted_values == stored:
                continue  # already accepted (R-G6)
            to_send[record_key] = value
        return to_send

    def _magento_write_sent_value(self, res_model, res_id, key, vals):
        self.ensure_one()
        vals = dict(vals, resend_count=self.sudo().resend_all_count)
        row = self._magento_sent_value(res_model, res_id, key)
        if row:
            row.sudo().write(vals)
        else:
            self.env["magento.sent.value"].sudo().create(
                dict(
                    vals,
                    backend_id=self.id,
                    res_model=res_model,
                    res_id=res_id,
                    key=key,
                )
            )

    def _magento_record_accepted(self, res_model, res_id, key, value):
        """The site accepted this value: it is not sent again."""
        self._magento_write_sent_value(
            res_model,
            res_id,
            key,
            {
                "accepted_values": dumps(value),
                "accepted_at": fields.Datetime.now(),
                "refused_values": False,
                "refused_at": False,
                "refused_message": False,
            },
        )

    def _magento_record_refused(self, res_model, res_id, key, value, message):
        """The site refused this value for its data: it stays to send, but is
        not tried again until it changes. To call after the rollback of the
        savepoint of the call."""
        vals = {
            "refused_values": dumps(value),
            "refused_at": fields.Datetime.now(),
            "refused_message": (message or "")[:250],
        }
        row = self._magento_sent_value(res_model, res_id, key)
        if row and row.resend_count < self.sudo().resend_all_count:
            # Accepted before « Resend everything »: no longer counts as sent.
            vals.update(accepted_values=False, accepted_at=False)
        self._magento_write_sent_value(res_model, res_id, key, vals)

    def action_magento_resend_all(self):
        """Send everything again at the next pass of each flow (R-G6).

        Writes the site only: the rows of the sent values have one writer, the
        pass of their flow, which compares their date with this one.
        """
        for backend in self:
            backend.write(
                {
                    "resend_all_from": fields.Datetime.now(),
                    "resend_all_count": backend.resend_all_count + 1,
                }
            )
            backend.message_post(
                body=self.env._(
                    "Everything will be sent again to the site at the next pass "
                    "of each flow (within 15 minutes)."
                )
            )
        return True

    # --- Products of the site -----------------------------------------------

    def _magento_site_product_types(self):
        """Types of the products of the site that carry a stock."""
        return ("simple", "virtual")

    def _magento_read_site_product_pages(self):
        """Every product of the site of the types read, page by page, in the
        order of their identifier (a page without order may repeat or skip a
        product), each reference once.

        :return: (items, total announced by the site)
        """
        self.ensure_one()
        size = self.env.context.get("magento_page_size") or PAGE_SIZE
        items = {}
        current = 1
        total = 0
        while True:
            answer = self._magento_call(
                "GET",
                "products",
                params={
                    "searchCriteria[filterGroups][0][filters][0][field]": "type_id",
                    "searchCriteria[filterGroups][0][filters][0][value]": ",".join(
                        self._magento_site_product_types()
                    ),
                    "searchCriteria[filterGroups][0][filters][0][conditionType]": "in",
                    "searchCriteria[sortOrders][0][field]": "entity_id",
                    "searchCriteria[sortOrders][0][direction]": "ASC",
                    "searchCriteria[pageSize]": size,
                    "searchCriteria[currentPage]": current,
                    # Lot 5: the websites of the product (R-P6) and its
                    # gallery (R-P7); never its description.
                    "fields": "items[id,sku,type_id,extension_attributes"
                    "[website_ids,stock_item[item_id]],"
                    "media_gallery_entries[file,types,disabled]],total_count",
                },
            )
            answer = answer if isinstance(answer, dict) else {}
            page = [
                item
                for item in answer.get("items") or []
                if isinstance(item, dict) and item.get("sku")
            ]
            for item in page:
                items.setdefault(item["sku"], item)
            total = max(total, answer.get("total_count") or 0)
            if not page or current * size >= total:
                return list(items.values()), total
            current += 1

    def _magento_link_site_products(self, items, archive=True):
        """Create, update and archive the products of the site; return the
        references that match no article.

        :param archive: archive the products not read; False when the reading
            is incomplete
        """
        self.ensure_one()
        SiteProduct = self.env["magento.product"].sudo()
        skus = [item["sku"] for item in items]
        articles = {}
        for product in (
            self.env["product.product"].sudo().search([("default_code", "in", skus)])
        ):
            # Exact match only (R-I14): a reference shared by two articles
            # links neither.
            articles.setdefault(product.default_code, []).append(product)
        existing = {
            link.sku: link
            for link in SiteProduct.with_context(active_test=False).search(
                [("backend_id", "=", self.id)]
            )
        }
        unmatched = []
        to_create = []
        seen = set()
        for item in items:
            sku = item["sku"]
            found = articles.get(sku) or []
            product = found[0] if len(found) == 1 else self.env["product.product"]
            if not product:
                unmatched.append(sku)
            extension = item.get("extension_attributes") or {}
            stock_item = extension.get("stock_item") or {}
            vals = {
                "product_id": product.id,
                "magento_id": item.get("id") or 0,
                "type_id": item.get("type_id") or False,
                "stock_item_id": stock_item.get("item_id") or 0,
                "active": True,
            }
            vals.update(self._magento_site_product_extra_vals(item, extension))
            link = existing.get(sku)
            if link:
                seen.add(link.id)
                changed = {
                    name: value
                    for name, value in vals.items()
                    if (link[name].id if name == "product_id" else link[name]) != value
                }
                if changed:
                    link.write(changed)
            else:
                to_create.append(dict(vals, backend_id=self.id, sku=sku))
        if to_create:
            SiteProduct.create(to_create)
        gone = SiteProduct.browse(
            [
                link.id
                for link in existing.values()
                if link.active and link.id not in seen
            ]
        )
        if archive and gone:
            gone.write({"active": False})
        # R-P7: the images that changed are downloaded by tasks of their own.
        self._magento_plan_image_reading()
        return unmatched

    def _magento_site_products_read(self):
        """Hook called after a reading of the products of the site: a module
        reads then what needs their websites (the prices)."""

    def _magento_people_lang(self):
        """The language of the texts written by a task, which runs without
        any: the one of the people told (the first one that has one), else
        the one of the company."""
        partners = self.sudo()._magento_alert_recipients()
        return (
            next((partner.lang for partner in partners if partner.lang), False)
            or self.env.company.partner_id.lang
        )

    def _magento_site_product_extra_vals(self, item, extension):
        """What the reading keeps besides the identifiers (lot 5): the
        websites of the product, for its prices (R-P6), and the file of its
        main image (R-P7). A key the answer does not give is left as it is."""
        vals = {}
        if "website_ids" in extension:
            websites = extension.get("website_ids") or []
            vals["website_ids"] = (
                ",".join(str(website) for website in sorted(websites) if website)
                or False
            )
        if "media_gallery_entries" in item:
            vals["image_file_site"] = self._magento_main_image(
                item.get("media_gallery_entries")
            )
        return vals

    def action_magento_read_site_products(self):
        """Read the products of the site and link them to the articles of Odoo
        by their reference. Nothing is written if the reading fails half way;
        nothing is archived if it read fewer products than the site
        announced."""
        messages = []
        for backend in self:
            try:
                items, total = backend._magento_read_site_product_pages()
            except MagentoError as exc:
                raise UserError(backend._magento_error_text(exc)) from exc
            complete = len(items) >= total
            unmatched = backend._magento_link_site_products(items, archive=complete)
            backend._magento_site_products_read()
            message = self.env._(
                "%(count)s products read on the site %(site)s.",
                count=len(items),
                site=backend.name,
            )
            if not complete:
                message += " " + self.env._(
                    "The site announced %(total)s: the reading is incomplete, no "
                    "product was archived. Read the products of the site again.",
                    total=total,
                )
            if unmatched:
                message += " " + self.env._(
                    "Without an article of the same reference in Odoo, nothing "
                    "is sent for them: %(skus)s.",
                    skus=", ".join(unmatched[:ALERT_LINES])
                    + (" …" if len(unmatched) > ALERT_LINES else ""),
                )
            messages.append(message)
        return self._notification("success", "\n".join(messages))

    @api.model
    def _cron_magento_read_site_products(self):
        for backend in self.search([("location", "!=", False)]):
            try:
                items, total = backend._magento_read_site_product_pages()
            except MagentoError as exc:
                # Said on the site: the products of the day before stay.
                _logger.info(
                    "Magento site %s: products of the site not read: %s",
                    backend.id,
                    exc,
                )
                continue
            backend._magento_link_site_products(items, archive=len(items) >= total)
            backend._magento_site_products_read()

    # --- Alerts of a pass (R-G5) --------------------------------------------

    def _magento_alert(self, title, lines, intro=None):
        """Tell the managers what a pass met, in a transaction of its own:
        the transaction of the pass may still be rolled back.

        :param title: what was sent (the name of the flow)
        :param lines: what happened, one line per record
        :param intro: what to do; by default, the text of a refusal of data
        """
        self.ensure_one()
        shown = list(lines[:ALERT_LINES])
        if len(lines) > ALERT_LINES:
            shown.append(
                self.env._("… and %(count)s more.", count=len(lines) - ALERT_LINES)
            )
        intro = intro or self.env._(
            "%(flow)s: the site %(site)s refused what follows. Correct the "
            "data in Odoo or on the site; the value is sent again when it "
            "changes, or with « Resend everything to the site ».",
            flow=title,
            site=self.sudo().name,
        )
        body = Markup("<p>%s</p><ul>%s</ul>") % (
            intro,
            Markup("").join(Markup("<li>%s</li>") % line for line in shown),
        )
        backend_id = self.id
        uid = self.env.uid
        context = self.env.context
        with self.env.registry.cursor() as cr:
            # sudo: the pass runs under the technical user, who may not read
            # the site; the alert is posted by Odoo.
            env = api.Environment(cr, uid, context, su=True)
            backend = env["magento.backend"].browse(backend_id)
            partners = backend._magento_alert_recipients()
            backend.sudo().message_post(
                body=body,
                partner_ids=partners.ids,
                subtype_xmlid="mail.mt_comment",
                message_type="notification",
            )
        _logger.info(
            "Magento site %s: %s, %s lines told to %s persons",
            backend_id,
            title,
            len(lines),
            len(partners),
        )
