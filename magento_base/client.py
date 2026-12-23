# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""REST client of a Magento 2 site.

Every answer of Magento falls in one of three kinds of error:

- :class:`MagentoDataError` (400, 404, 422, unreadable answer): the data is
  wrong, sending it again changes nothing;
- :class:`MagentoTransientError` (time out, cut, 429, 5xx): try again later;
- :class:`MagentoAuthError` (401, 403): nothing will pass any more, alert now.

The server log receives the verb, the path, the status and the duration, never
the body of a request or of an answer (personal data) nor the token.
"""

import contextlib
import logging
import time

import requests

from odoo.addons.queue_job.exception import RetryableJobError

_logger = logging.getLogger(__name__)

VERBS = ("GET", "POST", "PUT", "DELETE")
DATA_STATUSES = (400, 404, 422)
AUTH_STATUSES = (401, 403)


class MagentoError(Exception):
    """Error of a call to Magento.

    ``str()`` is safe for the log; ``magento_message`` is the message of
    Magento, for the person who handles the error, never for the log.
    """

    def __init__(self, message, status=None, magento_message=None):
        super().__init__(message)
        self.status = status
        self.magento_message = magento_message


class MagentoNotConfigured(MagentoError):
    """No call is possible: no address, no token, or a neutralized copy.

    ``reason`` is ``neutralized``, ``no_address`` or ``no_token``.
    """

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


class MagentoDataError(MagentoError):
    """Refused for its data: not retried."""


class MagentoTransientError(MagentoError):
    """Passing failure: retried later."""


class MagentoAuthError(MagentoError):
    """Access refused: no call will pass until the key is fixed."""


def _magento_message(response):
    """Message of a Magento error, with its %parameters put back."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("message"), str):
        return None
    message = body["message"]
    parameters = body.get("parameters")
    if isinstance(parameters, dict):
        for key, value in parameters.items():
            message = message.replace(f"%{key}", str(value))
    elif isinstance(parameters, list):
        # %10 before %1, so that %1 does not eat the start of %10.
        for index in range(len(parameters), 0, -1):
            message = message.replace(f"%{index}", str(parameters[index - 1]))
    return message


class MagentoClient:
    def __init__(self, location, token, timeout=30, api_version="V1"):
        self.location = location.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.api_version = api_version

    def url(self, path, store_code="all"):
        return (
            f"{self.location}/rest/{store_code}/{self.api_version}/{path.lstrip('/')}"
        )

    def call(self, method, path, *, store_code="all", params=None, payload=None):
        """Call the REST API; return the decoded JSON answer."""
        if method not in VERBS:
            raise ValueError(f"Unknown verb {method!r}")
        where = f"{method} {path.lstrip('/')}"
        started = time.monotonic()
        try:
            response = requests.request(
                method,
                self.url(path, store_code),
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept": "application/json",
                },
                params=params,
                json=payload,
                timeout=self.timeout,
            )
        except requests.Timeout as exc:
            _logger.warning("Magento %s: time out after %ss", where, self.timeout)
            raise MagentoTransientError(f"{where}: no answer in time") from exc
        except requests.RequestException as exc:
            _logger.warning("Magento %s: %s", where, type(exc).__name__)
            raise MagentoTransientError(
                f"{where}: site unreachable ({type(exc).__name__})"
            ) from exc
        status = response.status_code
        _logger.info(
            "Magento %s: HTTP %s in %.2fs", where, status, time.monotonic() - started
        )
        if 200 <= status < 300:
            try:
                return response.json()
            except ValueError as exc:
                raise MagentoDataError(
                    f"{where}: unreadable answer (HTTP {status})", status=status
                ) from exc
        message = f"{where}: HTTP {status}"
        if status in AUTH_STATUSES:
            raise MagentoAuthError(message, status, _magento_message(response))
        if status in DATA_STATUSES:
            raise MagentoDataError(message, status, _magento_message(response))
        if status == 429 or status >= 500:
            raise MagentoTransientError(message, status)
        # 3xx and other 4xx: a redirection or a refusal the contract does not
        # know; sending it again changes nothing.
        raise MagentoDataError(message, status, _magento_message(response))

    def download(self, url):
        """Download a public file of the site (an image of the catalog):
        without the token, which the media of the site do not ask; return its
        content. Any refusal is a data error, a passing failure is retried."""
        started = time.monotonic()
        where = "GET media"
        try:
            response = requests.request(
                "GET", url, headers={"Accept": "*/*"}, timeout=self.timeout
            )
        except requests.Timeout as exc:
            _logger.warning("Magento %s: time out after %ss", where, self.timeout)
            raise MagentoTransientError(f"{where}: no answer in time") from exc
        except requests.RequestException as exc:
            _logger.warning("Magento %s: %s", where, type(exc).__name__)
            raise MagentoTransientError(
                f"{where}: site unreachable ({type(exc).__name__})"
            ) from exc
        status = response.status_code
        _logger.info(
            "Magento %s: HTTP %s in %.2fs", where, status, time.monotonic() - started
        )
        if 200 <= status < 300:
            return response.content
        if status == 429 or status >= 500:
            raise MagentoTransientError(f"{where}: HTTP {status}", status)
        if status in AUTH_STATUSES:
            # The media refused to the server of Odoo (protection of the
            # site): no image will pass; nothing is wrong with one image.
            raise MagentoAuthError(f"{where}: HTTP {status}", status)
        raise MagentoDataError(f"{where}: HTTP {status}", status)


@contextlib.contextmanager
def magento_job_errors():
    """In a job: a passing failure is retried, by the retry pattern of the job.

    The other errors go through: the job fails, without new try (R-G5).
    Telling someone of an access refused, of a data error or of the tries
    used up is the job of the module that runs the task (Avosdim: lot 2,
    ticket 255), in a transaction of its own: an alert written in the
    transaction of the failed task would be rolled back with it.
    """
    try:
        yield
    except MagentoTransientError as exc:
        raise RetryableJobError(str(exc)) from exc
