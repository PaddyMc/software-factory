"""A test double for the web: a throwaway `http.server` on the loopback, serving canned pages.

`web_fetch` runs in the factory process and refuses private addresses, and 127.0.0.1 is one, so
the tests point the address check (`factory.internet.resolve`) at this server instead: every
fetch a test makes stays on this machine and no test reaches the internet.
"""

from __future__ import annotations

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
        server = self.server
        server.requests.append((self.command, self.path))
        page = server.pages.get(self.path)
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


class LocalWeb:
    """`http.server` on an ephemeral loopback port, serving the pages a test registers."""

    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.requests: list[tuple[str, str]] = []
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.pages = self.pages
        self.server.requests = self.requests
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

    def close(self) -> None:
        self.ports.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
