"""Regression coverage for DNS rebinding between web policy checks and connection."""

from __future__ import annotations

from factory import config as C
from factory import internet
from fake_web import TEXT, LocalWeb, Page


PUBLIC = "93.184.216.34"


def test_the_connection_uses_the_address_the_policy_checked(monkeypatch):
    """A second, attacker-controlled DNS answer cannot select the address that is dialed."""
    site = LocalWeb()
    try:
        site.route("/page", Page("pinned connection\n", TEXT))
        monkeypatch.setattr(internet, "resolve", lambda host: (PUBLIC,))
        real_create_connection = internet.socket.create_connection
        dialed = []

        def create_connection(address, timeout, source_address):
            dialed.append(address[0])
            # Keep the test offline: whatever the client asked to dial is served locally.
            target = ("127.0.0.1", site.server.server_address[1])
            return real_create_connection(target, timeout, source_address)

        monkeypatch.setattr(internet.socket, "create_connection", create_connection)
        fetch = internet.web_tool(C.WebConfig())[0]
        url = "http://localhost/page"
        out = fetch.invoke({"url": url})

        assert "pinned connection" in out, out
        assert dialed and all(address in (PUBLIC,) for address in dialed), dialed
    finally:
        site.close()
