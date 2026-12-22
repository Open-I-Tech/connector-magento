"""R-G5 and R-G10: what an answer of Magento becomes in Odoo."""

import logging

import requests

from odoo.tests import BaseCase, tagged
from odoo.tools import mute_logger

from ..client import (
    MagentoAuthError,
    MagentoClient,
    MagentoDataError,
    MagentoTransientError,
)
from .common import LOCATION, TOKEN, FakeResponse, fake_site

PERSONAL = "Jeanne Dupont, 12 rue des Lilas"


@tagged("post_install", "-at_install")
class TestClient(BaseCase):
    def setUp(self):
        super().setUp()
        self.client = MagentoClient(LOCATION + "/", TOKEN, timeout=7)

    def test_url_header_and_timeout(self):
        with fake_site(FakeResponse(200, {"entity_id": 5})) as site:
            result = self.client.call(
                "GET", "/orders/5", store_code="avosdim_fr", params={"a": 1}
            )
        self.assertEqual(result, {"entity_id": 5})
        call = site.calls[0]
        self.assertEqual(call["url"], LOCATION + "/rest/avosdim_fr/V1/orders/5")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(call["timeout"], 7)
        self.assertEqual(call["params"], {"a": 1})

    def test_default_store_is_all_and_payload_is_json(self):
        with fake_site(FakeResponse(200, True)) as site:
            self.assertIs(self.client.call("PUT", "orders/5", payload={"x": 1}), True)
        self.assertEqual(site.calls[0]["url"], LOCATION + "/rest/all/V1/orders/5")
        self.assertEqual(site.calls[0]["json"], {"x": 1})

    def test_data_errors_are_not_retried(self):
        for status in (400, 404, 422):
            with self.subTest(status=status):
                body = {
                    "message": "No such entity with %fieldName = %fieldValue",
                    "parameters": {"fieldName": "id", "fieldValue": "9"},
                }
                with fake_site(FakeResponse(status, body)):
                    with self.assertRaises(MagentoDataError) as caught:
                        self.client.call("GET", "orders/9")
                self.assertEqual(caught.exception.status, status)
                # The message of Magento, with its parameters, for the person
                # who reads the error; not in str(), which goes to the log.
                self.assertEqual(
                    caught.exception.magento_message, "No such entity with id = 9"
                )
                self.assertNotIn("No such entity", str(caught.exception))

    @mute_logger("odoo.addons.magento_base.client")
    def test_transient_errors(self):
        answers = [
            FakeResponse(429),
            FakeResponse(500, text="<html>boom</html>"),
            FakeResponse(503),
            requests.Timeout("read timed out"),
            requests.ConnectionError("refused"),
        ]
        for answer in answers:
            with self.subTest(answer=answer):
                with fake_site(answer):
                    with self.assertRaises(MagentoTransientError):
                        self.client.call("GET", "orders/1")

    def test_auth_errors(self):
        for status in (401, 403):
            with self.subTest(status=status):
                with fake_site(FakeResponse(status, {"message": "denied"})):
                    with self.assertRaises(MagentoAuthError) as caught:
                        self.client.call("GET", "orders/1")
                self.assertEqual(caught.exception.status, status)

    def test_unreadable_success_is_a_data_error(self):
        with fake_site(FakeResponse(200, text="<html>maintenance</html>")):
            with self.assertRaises(MagentoDataError):
                self.client.call("GET", "orders/1")

    def test_no_body_nor_token_in_the_log(self):
        body = {"message": PERSONAL}
        with self.assertLogs("odoo.addons.magento_base.client", logging.DEBUG) as logs:
            with fake_site(FakeResponse(200, body), FakeResponse(422, body)):
                self.client.call("GET", "orders/1")
                with self.assertRaises(MagentoDataError):
                    self.client.call("GET", "orders/2")
        text = "\n".join(logs.output)
        self.assertIn("orders/1", text)
        self.assertIn("422", text)
        self.assertNotIn("Jeanne", text)
        self.assertNotIn(TOKEN, text)

    def test_unknown_verb_is_refused(self):
        with self.assertRaises(ValueError):
            self.client.call("PATCH", "orders/1")
