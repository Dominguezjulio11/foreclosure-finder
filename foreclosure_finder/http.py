"""One paced HTTP client shared by every source."""
from __future__ import annotations

import logging
import random
import time
from urllib.parse import urlsplit

import requests

from . import __version__

log = logging.getLogger(__name__)

USER_AGENT = f"Mozilla/5.0 (compatible; foreclosure-finder/{__version__})"


class Blocked(Exception):
    """The site refused a request. It is not asked again during this run."""


class Client:
    def __init__(self, delay=(3, 6), timeout=45, session=None, sleep=time.sleep, user_agent=None):
        self.delay = tuple(delay)
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {"User-Agent": user_agent or USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
        self._sleep = sleep
        self._started = False
        self._refused = {}

    def get(self, url, **kwargs):
        return self._send("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._send("POST", url, **kwargs)

    def _send(self, method, url, **kwargs):
        """The response, or None on a network failure. Raises Blocked on a refusal."""
        host = urlsplit(url).netloc
        if host in self._refused:
            raise Blocked(self._refused[host])
        if self._started:
            self._sleep(random.uniform(*self.delay))
        self._started = True
        try:
            r = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            log.debug("%s %s failed: %s", method, url, exc)
            return None
        if r.status_code in (401, 403, 429):
            self._refused[host] = f"HTTP {r.status_code}"
            raise Blocked(self._refused[host])
        return r


def json_body(response):
    """The decoded JSON body, or None."""
    if response is None:
        return None
    try:
        return response.json()
    except ValueError:
        return None
