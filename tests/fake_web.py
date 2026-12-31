"""A test double for the web: a throwaway `http.server` on the loopback, serving canned pages.

`web_fetch` runs in the factory process and refuses private addresses, and 127.0.0.1 is one, so
the tests point the address check (`factory.internet.resolve`) at this server instead: every
fetch a test makes stays on this machine and no test reaches the internet.

The search engines with a key live at fixed https addresses, so `LocalWeb.reroute` sends every
`http.client` connection the factory opens to this server as well: the request is really made
and recorded — method, path, headers, body — but it is answered from here, and nothing leaves
this machine either.
"""

from __future__ import annotations

import http.client
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from factory import internet

TEXT = "text/plain; charset=utf-8"
HTML = "text/html; charset=utf-8"
MARKDOWN = "text/markdown; charset=utf-8"
JSON = "application/json"


class Page:
    """One canned answer: a status, a content type, a body and an optional redirect target."""

    def __init__(self, body="", content_type=HTML, status=200, location=None, delay=0.0):
        self.body = body.encode() if isinstance(body, str) else body
        self.status = status
        self.headers = {"Content-Type": content_type}
        self.location = location
        self.delay = delay


class _Handler(BaseHTTPRequestHandler):
    """Answers from the pages the test registered, recording every request it saw."""

    def do_GET(self):
        self._serve()

    def do_POST(self):
        self._serve()

    def _serve(self):
        server = self.server
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        server.requests.append((self.command, self.path))
        server.sightings.append({"method": self.command, "path": self.path,
                                 "headers": {key.lower(): value for key, value in self.headers.items()},
                                 "body": body})
        # The page the test registered for this path, or for the path without its query string,
        # so a canned answer can serve a request that carries one.
        page = server.pages.get(self.path) or server.pages.get(self.path.split("?", 1)[0])
        if page is None:
            self.send_error(404)
            return
        if page.delay:
            time.sleep(page.delay)
        self.send_response(page.status)
        for key, value in page.headers.items():
            self.send_header(key, value)
        if page.location is not None:
            self.send_header("Location", page.location)
        self.send_header("Content-Length", str(len(page.body)))
        self.end_headers()
        self.wfile.write(page.body)

    def log_message(self, *args):
        pass                                    # the transcript is the record, not the console


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                    # a client that gave up mid-response is expected


class _Rerouted(http.client.HTTPConnection):
    """The connection an engine's request goes out on: to the local server, not the internet.

    `factory/internet.py` talks to the web through `http.client`, so a test that wants the real
    request an engine sends patches these in for its two connection classes. The connection
    remembers the (scheme, host, port) it was asked for — the engine's own endpoint — and then
    answers from the local server, where the request is recorded.
    """
    scheme = "http"
    target = ("127.0.0.1", 0)                   # the LocalWeb answering, set by LocalWeb.reroute
    seen: list[tuple[str, str, int]] = []       # every (scheme, host, port) an engine asked for

    def __init__(self, host, port=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **_):
        _Rerouted.seen.append((self.scheme, host, port))
        super().__init__(self.target[0], self.target[1], timeout=timeout)


class _ReroutedSecure(_Rerouted):
    """The https one: the same rerouting, remembering that https was asked for."""

    scheme = "https"


class LocalWeb:
    """`http.server` on an ephemeral loopback port, serving the pages a test registers."""

    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.requests: list[tuple[str, str]] = []
        self.sightings: list[dict] = []         # every request, with its headers and body
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.pages = self.pages
        self.server.requests = self.requests
        self.server.sightings = self.sightings
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        # Only default ports are fetched, so while this server is open its port is http's default.
        self.ports = mock.patch.dict(internet.DEFAULT_PORTS, {"http": self.server.server_address[1]})
        self.ports.start()

    @property
    def url(self) -> str:
        """Where the pages live, host included (`http://127.0.0.1:<port>`)."""
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def route(self, path: str, page: Page) -> None:
        self.pages[path] = page

    def paths(self) -> list[str]:
        """The paths asked for, in request order."""
        return [path for _, path in self.requests]

    def reroute(self, monkeypatch) -> list[tuple[str, str, int]]:
        """Answer every `http.client` connection from this server, and return the list that
        collects the (scheme, host, port) each connection was asked for."""
        _Rerouted.target = self.server.server_address
        _Rerouted.seen = []
        monkeypatch.setattr(http.client, "HTTPConnection", _Rerouted)
        monkeypatch.setattr(http.client, "HTTPSConnection", _ReroutedSecure)
        monkeypatch.setattr(internet, "_PinnedHTTPConnection", _Rerouted)
        monkeypatch.setattr(internet, "_PinnedHTTPSConnection", _ReroutedSecure)
        return _Rerouted.seen

    def close(self) -> None:
        self.ports.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
