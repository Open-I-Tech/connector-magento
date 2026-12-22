# pylint: disable=protected-access
"""Fixtures of the tests: a backend and a fake Magento site.

No test calls a real site: ``requests.request`` is replaced by a fake that
answers what the test prepared and keeps the calls it received.
"""

import contextlib
import json
from unittest import mock

import requests

from odoo.tests import TransactionCase

TOKEN = "test-token-not-a-secret"
LOCATION = "https://magento.example.test"


class FakeResponse:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        if text is None:
            text = json.dumps(body if body is not None else {})
        self.text = text
        self.content = text.encode()

    def json(self):
        return json.loads(self.text)


class FakeSite:
    """Answers in order; an exception in the list is raised instead."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        answer = self.answers.pop(0) if self.answers else FakeResponse(200, {})
        if isinstance(answer, BaseException):
            raise answer
        return answer


@contextlib.contextmanager
def fake_site(*answers):
    site = FakeSite(*answers)
    with mock.patch(
        "odoo.addons.magento_base.client.requests.request",
        side_effect=site,
    ):
        yield site


class MagentoCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.backend = cls.env["magento.backend"].create(
            {"name": "Test site", "tech_name": "test_site", "location": LOCATION}
        )

    def setUp(self):
        super().setUp()
        # The token comes from the server configuration; its reading is tested
        # on its own (test_backend), the other tests give it directly.
        patcher = mock.patch(
            "odoo.addons.magento_base.models.magento_backend.MagentoBackend"
            "._magento_token",
            autospec=True,
            return_value=TOKEN,
        )
        patcher.start()
        self.addCleanup(patcher.stop)


__all__ = ["FakeResponse", "FakeSite", "MagentoCase", "fake_site", "requests"]
