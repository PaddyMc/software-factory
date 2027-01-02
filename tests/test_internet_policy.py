"""The lander's four smaller findings on `web_fetch` (web-tools-t01): every origin URL is refused, the
port rule has no exception for loopback names, a code block keeps its blank lines, and the log line is
clipped. No test reaches the internet."""

from __future__ import annotations

import pytest

from factory import config as C
from factory import internet
from conftest import git
from fake_web import HTML, TEXT, LocalWeb, Page

PUBLIC = ("93.184.216.34",)


def _fetch(**kw):
    return internet.web_tool(C.WebConfig(), **kw)[0]


def test_every_origin_url_is_refused(monkeypatch, tmp_path):
    """`origin` may have several URLs, such as a mirror it is also pushed to. Each is the repository's
    own remote, so none may be fetched; another repository on the same host is not one of them."""
    own = tmp_path / "own"
    own.mkdir()
    git(own, "init", "-q", "-b", "main")
    git(own, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    git(own, "remote", "set-url", "--add", "origin", "git@mirror.test:team/widgets.git")
    monkeypatch.setattr(internet, "resolve", lambda host: ("10.0.0.5",))      # whatever isn't the remote stops here
    fetch = _fetch(remote=internet.remote_url(own))
    for url in ("https://github.com/acme/widgets/pull/12", "https://api.github.com/repos/acme/widgets",
                "https://mirror.test/team/widgets", "https://mirror.test/team/widgets/merge_requests/3"):
        out = fetch.invoke({"url": url})
        assert out.startswith("refused:") and "remote" in out, (url, out)
    out = fetch.invoke({"url": "https://mirror.test/team/other"})
    assert "10.0.0.5" in out and "remote" not in out, out


@pytest.mark.parametrize("url", (
    "http://127.0.0.1:8888/", "http://localhost:8765/", "http://[::1]:8080/",      # no exception for loopback
    "http://example.test:8080/", "https://example.test:80/", "http://example.test:443/",
))
def test_only_the_default_ports_are_fetched(monkeypatch, url):
    """A non-default port is refused for every host, before its name is even resolved."""
    looked_up = []
    monkeypatch.setattr(internet, "resolve", lambda host: looked_up.append(host) or PUBLIC)
    out = _fetch().invoke({"url": url})
    assert out.startswith("refused:") and "port" in out, out
    assert not looked_up


def test_a_redirect_to_another_port_is_refused(monkeypatch):
    """The port rule holds at every hop, not only for the URL the agent asked for."""
    site = LocalWeb()
    try:
        monkeypatch.setattr(internet, "resolve", lambda host: PUBLIC)
        site.route("/go", Page(status=302, location="http://localhost:1/admin"))
        out = _fetch().invoke({"url": site.url + "/go"})
        assert out.startswith("refused:") and "port" in out, out
        assert site.paths() == ["/go"]
    finally:
        site.close()


def test_code_blocks_keep_their_blank_lines(monkeypatch):
    """Blank lines inside `<pre>` separate parts of the code, so they stay. Those at its edges go, and so
    does the space between blocks."""
    site = LocalWeb()
    try:
        monkeypatch.setattr(internet, "resolve", lambda host: PUBLIC)
        site.route("/code", Page("<p>before</p>\n\n<pre><code>\n\ndef a():\n    return 1\n\n  \ndef b():\n"
                                 "    return 2\n\n</code>\n</pre>\n\n<p>after</p>", HTML))
        out = _fetch().invoke({"url": site.url + "/code"})
        assert "before\ndef a():\n    return 1\n\n\ndef b():\n    return 2\nafter\n" in out, out
    finally:
        site.close()


def test_the_log_line_is_clipped_and_the_event_is_not(monkeypatch):
    """The log clips what the agent passed in, like every other tool's line. The transcript's event
    keeps the whole URL."""
    site = LocalWeb()
    try:
        monkeypatch.setattr(internet, "resolve", lambda host: PUBLIC)
        path = "/page?q=" + "x" * 3000
        site.route(path, Page("found\n", TEXT))
        events, lines = [], []
        fetch = _fetch(record=events.append, log=lambda tag, message: lines.append(message))
        assert "found" in fetch.invoke({"url": site.url + path})
        fetch.invoke({"url": "https://" + "h" * 3000 + ".test:8443/"})
        assert events[0]["url"] == events[0]["final_url"] == site.url + path
        assert len(lines) == 2 and all(len(line) < 600 for line in lines), [len(line) for line in lines]
        assert site.url + "/page?q=xxx" in lines[0]
    finally:
        site.close()
