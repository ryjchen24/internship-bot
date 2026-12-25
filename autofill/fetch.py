"""Gets pages from the web for reader.py and postings.py.

Links come from public trackers, so two rules hold for every request, redirects
included: it may only reach public internet addresses (never this Mac or your
home network), and each provider is asked for a little at a time, because
Workday and others lock you out when you hurry."""

import ipaddress
import json
import socket
import threading
import time
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}
MAX_BYTES = 6 * 1024 * 1024
MAX_JSON = 60 * 1024 * 1024  # Ashby sends a company's whole job board
MAX_SECONDS = 25  # for a whole page, however slowly it trickles in
GAP = 0.4  # seconds between requests to one provider
AT_ONCE = 2  # requests in progress per provider
TWO_PART = {"co", "com", "ac", "gov", "org", "net", "edu"}  # bbc.co.uk is one provider


class Busy(requests.RequestException):
    """The site is limiting or failing right now. Worth trying again later."""


def is_public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.split("%")[0]).is_global
    except ValueError:
        return False


_public_hosts: set[str] = set()


def host_is_public(host: str) -> bool:
    """Every address the name stands for is on the public internet."""
    if host in _public_hosts:
        return True
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False
    if not found or not all(is_public(a) for a in found):
        return False  # not remembered: it may only be a DNS hiccup
    _public_hosts.add(host)
    return True


class _Checked:
    """Looks at the address actually connected to, before sending anything."""

    def _new_conn(self):
        sock = super()._new_conn()
        if not is_public(sock.getpeername()[0]):
            sock.close()
            raise NewConnectionError(self, "not a public address")
        return sock


class _Http(_Checked, HTTPConnection):
    pass


class _Https(_Checked, HTTPSConnection):
    pass


class _HttpPool(HTTPConnectionPool):
    ConnectionCls = _Http


class _HttpsPool(HTTPSConnectionPool):
    ConnectionCls = _Https


class _PublicOnly(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HttpPool, "https": _HttpsPool}


def provider(url: str) -> str:
    parts = (urlparse(url).hostname or "").split(".")
    return ".".join(parts[-3:] if len(parts) > 2 and parts[-2] in TWO_PART and len(parts[-1]) == 2 else parts[-2:])


class _Turns:
    def __init__(self):
        self.lock, self.slots, self.next = threading.Lock(), threading.Semaphore(AT_ONCE), 0.0

    def __enter__(self):
        self.slots.acquire()
        with self.lock:
            now = time.monotonic()
            wait, self.next = max(0.0, self.next - now), max(now, self.next) + GAP
        time.sleep(wait)

    def __exit__(self, *_):
        self.slots.release()


_turns: dict[str, _Turns] = {}
_turns_lock = threading.Lock()


def turn(url: str) -> _Turns:
    with _turns_lock:
        return _turns.setdefault(provider(url), _Turns())


def get(url: str, accept: str = "text/html,application/xhtml+xml,*/*;q=0.8", limit: int = MAX_BYTES) -> tuple[int, str, bytes, str]:
    """(status, final address, body, charset). Raises requests' exceptions."""
    with turn(url), requests.Session() as s:
        s.trust_env = False  # a proxy would hide the address we connect to
        s.mount("https://", _PublicOnly())
        s.mount("http://", _PublicOnly())
        end = time.monotonic() + MAX_SECONDS
        with s.get(url, headers=HEADERS | {"Accept": accept}, timeout=(8, 15), stream=True) as r:
            if r.status_code == 429 or r.status_code >= 500:
                raise Busy(f"{r.status_code} from {urlparse(r.url).netloc}")
            body = bytearray()
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > limit or time.monotonic() > end:
                    break
            charset = r.encoding if "charset" in r.headers.get("Content-Type", "").lower() else ""
            return r.status_code, r.url, bytes(body), charset or ""


def get_json(url: str):
    """The decoded reply, or None if there is no such thing."""
    status, _, body, _ = get(url, "application/json", MAX_JSON)
    if status in (404, 410):
        return None
    if status >= 400:
        raise requests.HTTPError(f"{status} from {urlparse(url).netloc}")
    return json.loads(body)
