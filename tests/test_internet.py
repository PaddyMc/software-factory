"""`web_fetch` and `web_search`, the web tools the factory itself runs for a step with `web: true`
(web-tools-t01, web-tools-t02).

No test reaches the internet: every fetch goes to a throwaway `http.server` on the loopback
(`fake_web.LocalWeb`), with the address check — `factory.internet.resolve`, the seam the module
owns for that — pointed at it, because `web_fetch` refuses a host that resolves to a private
address and 127.0.0.1 is one. Searches go there too: searxng is the instance its configured
`url` names, and the engines with a key are rerouted to it (`fake_web.LocalWeb.reroute`), because
`factory/internet.py` talks to the web through `http.client`. The `web:` settings that drive both
tools are in here too.
"""

from __future__ import annotations

import json
import re
import socket
from urllib.parse import parse_qs

import pytest
import yaml

from factory import config as C
from factory import internet
from factory import sandbox as S
from factory.cli import main
from conftest import git
from fake_web import HTML, JSON, MARKDOWN, TEXT, LocalWeb, Page

PUBLIC = ("93.184.216.34",)      # example.com's address: the one the check accepts


@pytest.fixture
def site():
    """The local web the tests fetch from, in place of the internet."""
    s = LocalWeb()
    yield s
    s.close()


def _public(monkeypatch):
    """Point the address check at the local server: every host resolves to a public address."""
    monkeypatch.setattr(internet, "resolve", lambda host: PUBLIC)


def _fetch(remote=None, record=None, log=None, tag="web", **web):
    """`web_fetch` for one agent run, from the `web` settings named (allow, block, max_fetches)."""
    tools = internet.web_tool(C.WebConfig(**web), remote=remote, record=record, log=log, tag=tag)
    return {t.name: t for t in tools}["web_fetch"]


def test_fetch_returns_text_wrapped_as_untrusted(site, monkeypatch):
    """A fetched page comes back framed as data, never instructions: the whole result is wrapped
    in `[untrusted web content from URL]` … `[end of web content]` with the page's text inside, and
    the tool says so itself. text/plain, Markdown and JSON are returned as they are; a refusal is
    not wrapped as content — and only http and https are fetched, never another scheme."""
    _public(monkeypatch)
    site.route("/plain.txt", Page("plain text, exactly as served\n", TEXT))
    site.route("/page.md", Page("# Heading\n\nbody text\n", MARKDOWN))
    site.route("/data.json", Page('{"a": 1}\n', JSON))
    site.route("/utf8.txt", Page("café — naïve\n", TEXT))
    fetch = _fetch()
    assert "untrusted" in fetch.description.lower()          # the tool names what its pages are

    for path, body in (("/plain.txt", "plain text, exactly as served\n"),
                       ("/page.md", "# Heading\n\nbody text\n"),
                       ("/data.json", '{"a": 1}\n'),
                       ("/utf8.txt", "café — naïve\n")):
        url = site.url + path
        out = fetch.invoke({"url": url})
        assert out.splitlines()[0] == f"[untrusted web content from {url}]", out
        assert out.rstrip().endswith("[end of web content]"), out
        assert body in out, out                          # text, Markdown and JSON, as they are

    for url in ("file:///etc/passwd", "ftp://example.test/pub", "httpx://example.test/x"):
        out = fetch.invoke({"url": url})
        assert out.startswith("refused:"), (url, out)      # only http and https
        assert "[untrusted" not in out, out                # a refusal is not wrapped as content


HTML_PAGE = """<!doctype html>
<html><head><title>The tool</title>
<script>document.write("script-ran")</script>
<style>body { background: url(nowhere) }</style>
</head>
<body>
<h1>Using web_fetch</h1>
<p>Fetch the page and read it.</p>
<ul><li>one item</li><li>two items</li></ul>
<pre>
first line
second line
</pre>
</body></html>
"""


def test_html_becomes_readable_text(site, monkeypatch):
    """HTML becomes text the agent can read: script and style are dropped, and headings,
    paragraphs, list items and pre or code blocks each land on a line of their own."""
    _public(monkeypatch)
    site.route("/page.html", Page(HTML_PAGE, HTML))
    out = _fetch().invoke({"url": site.url + "/page.html"})
    lines = out.splitlines()
    for own in ("Using web_fetch", "Fetch the page and read it.", "one item", "two items",
                "first line", "second line"):
        assert own in lines, (own, out)                   # each block on its own line
    for dropped in ("script-ran", "background", "<"):
        assert dropped not in out, (dropped, out)        # script and style are gone, and the tags


def test_long_pages_are_paged(site, monkeypatch):
    """A fetch returns at most `internet.PAGE_CHARS` (20,000) characters from `start`, ending
    with a line saying where to read on. `start` is an offset into the page, so the next call
    continues exactly where the last one stopped."""
    _public(monkeypatch)
    page = "".join(f"{i:05d} " + "z" * 23 + "\n" for i in range(1, 3001))     # 30 characters a line
    assert len(page) > internet.PAGE_CHARS * 2
    site.route("/long.txt", Page(page, TEXT))
    url = site.url + "/long.txt"

    first = _fetch().invoke({"url": url})
    assert page[:internet.PAGE_CHARS] in first                        # the first PAGE_CHARS characters
    assert page[internet.PAGE_CHARS:internet.PAGE_CHARS + 30] not in first     # and nothing past them
    assert len(first) < internet.PAGE_CHARS + 500                     # the cap, plus the wrapper
    assert "start" in first.lower() and str(internet.PAGE_CHARS) in first.replace(",", "")

    for start in (internet.PAGE_CHARS, internet.PAGE_CHARS * 2, 30030):
        out = _fetch().invoke({"url": url, "start": start})
        assert page[start:start + 30] in out, start                    # reads on exactly from `start`
        assert page[:30] not in out, start                            # and not from the top again


@pytest.mark.parametrize("address", (
        "127.0.0.1", "::1",                                   # loopback
        "10.0.0.5", "192.168.1.5", "172.16.4.4", "fc00::1",   # private
        "169.254.9.9", "fe80::1",                             # link-local
        "240.0.0.1", "192.0.2.1", "0.0.0.0",                  # reserved, and the unspecified address
))
def test_private_and_loopback_addresses_are_refused(site, monkeypatch, address):
    """A host that resolves to a private, loopback, link-local or reserved address is refused
    before any request, naming the address — alone, or beside public ones. A public address is
    fetched: the check decides, not the URL."""
    site.route("/page", Page("public page\n", TEXT))
    fetch = _fetch()
    _public(monkeypatch)
    assert "public page" in fetch.invoke({"url": site.url + "/page"})   # the check, not the URL
    for found in ((address,), ("93.184.216.34", address)):
        monkeypatch.setattr(internet, "resolve", lambda host, found=found: found)
        out = fetch.invoke({"url": site.url + "/page"})
        assert out.startswith("refused:") and address in out, out
    assert len(site.requests) == 1                        # every refusal came before any request


def test_redirects_are_checked_at_every_hop(site, monkeypatch):
    """At most 5 redirects are followed, and every hop is checked like the first: its scheme and
    the addresses its host resolves to. The sixth redirect is refused, and so is a hop to a
    private address or to another scheme — before the request is made. The requests are GETs."""
    fetch = _fetch()
    monkeypatch.setattr(internet, "resolve",
                        lambda host: ("10.0.0.5",) if host == "internal.test" else PUBLIC)

    def chain(hops, marker):
        """`/N-hop/0`, redirecting `hops` times before the page that holds `marker`."""
        for n in range(hops):
            site.route(f"/{hops}-hop/{n}", Page(status=302, location=f"{site.url}/{hops}-hop/{n + 1}"))
        site.route(f"/{hops}-hop/{hops}", Page(marker, TEXT))

    chain(5, "arrived after five redirects")
    assert "arrived after five redirects" in fetch.invoke({"url": f"{site.url}/5-hop/0"})
    assert site.paths() == [f"/5-hop/{n}" for n in range(6)]        # five redirects, then the page

    site.requests.clear()
    chain(6, "never reached")
    out = fetch.invoke({"url": f"{site.url}/6-hop/0"})
    assert out.startswith("refused:") and "redirect" in out.lower(), out
    assert site.paths() == [f"/6-hop/{n}" for n in range(6)]        # it stops after five redirects

    for path, target in (("/to-private", "http://internal.test/secret"),
                        ("/to-ftp", "ftp://example.test/f")):
        site.route(path, Page(status=302, location=target))
        before = len(site.requests)
        out = fetch.invoke({"url": site.url + path})
        # the page itself was asked for; the hop it pointed at was refused, not followed
        assert out.startswith("refused:") and len(site.requests) == before + 1, (path, out)
    assert all(method == "GET" for method, _ in site.requests)      # GET, and nothing else


def test_the_repository_remote_is_always_refused(site, monkeypatch, tmp_path):
    """The repository's own remote, from `git remote get-url origin`, is refused whatever the
    config allows. A GitHub remote is github.com/OWNER/REPO and every path under it, plus
    api.github.com/repos/OWNER/REPO, raw.githubusercontent.com/OWNER/REPO and
    codeload.github.com/OWNER/REPO — the https remote and the ssh one both. Another repository on
    those hosts is not refused as the remote, and a remote anywhere else is its host and every
    path under it."""
    _public(monkeypatch)
    own = tmp_path / "own"
    own.mkdir()
    git(own, "init", "-q", "-b", "main")
    git(own, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    assert "github.com/acme/widgets" in internet.remote_url(own)     # git remote get-url origin
    assert not internet.remote_url(tmp_path / "none")                 # a repository with no remote

    refused = (
        "https://github.com/acme/widgets",
        "https://github.com/acme/widgets/pull/12",
        "https://github.com/acme/widgets/blob/main/src/main.rs",
        "http://github.com/acme/widgets/issues/1",
        "https://api.github.com/repos/acme/widgets/pulls/12",
        "https://raw.githubusercontent.com/acme/widgets/main/src/main.rs",
        "https://codeload.github.com/acme/widgets/zip/refs/heads/main",
    )
    for remote in (internet.remote_url(own), "git@github.com:acme/widgets.git"):
        fetch = _fetch(remote=remote)
        for url in refused:
            out = fetch.invoke({"url": url})
            assert out.startswith("refused:") and "remote" in out.lower(), (url, out)

    # Only this repository: another owner's, on the same hosts, is not the remote, so its refusal
    # names the address the check points at — a private one here — and not the remote.
    hosts = {"github.com", "api.github.com", "raw.githubusercontent.com", "codeload.github.com"}
    monkeypatch.setattr(internet, "resolve", lambda host: ("10.0.0.5",) if host in hosts else PUBLIC)
    fetch = _fetch(remote=internet.remote_url(own))
    for url in ("https://github.com/acme/other-repo", "https://api.github.com/repos/other/widgets"):
        out = fetch.invoke({"url": url})
        assert out.startswith("refused:") and "10.0.0.5" in out and "remote" not in out.lower(), (url, out)

    site.route("/other/repo", Page("another repository\n", TEXT))
    local = _fetch(remote=f"{site.url}/acme/widgets.git")
    assert "another repository" in local.invoke({"url": f"{site.url}/other/repo"})
    for url in (f"{site.url}/acme/widgets", f"{site.url}/acme/widgets/pull/12"):
        out = local.invoke({"url": url})
        assert out.startswith("refused:") and "remote" in out.lower(), (url, out)
    assert site.paths() == ["/other/repo"]                        # the refused ones were never asked for


def test_allow_and_block_lists_apply(site, monkeypatch):
    """`allow` names the hosts a fetch may reach — an empty list means any public host — and
    `block` names hosts or URL prefixes it may not, on top of the repository's own remote. Both
    refuse before the request is made."""
    _public(monkeypatch)
    site.route("/open", Page("open page\n", TEXT))
    site.route("/private", Page("hidden\n", TEXT))
    url = site.url

    assert "open page" in _fetch().invoke({"url": f"{url}/open"})            # no allow list: any public host
    assert "open page" in _fetch(allow=["127.0.0.1"]).invoke({"url": f"{url}/open"})
    for allow in (["docs.example"], ["*.docs.example"]):
        out = _fetch(allow=allow).invoke({"url": f"{url}/open"})
        assert out.startswith("refused:") and "allow" in out.lower(), out

    out = _fetch(block=["127.0.0.1"]).invoke({"url": f"{url}/open"})
    assert out.startswith("refused:") and "block" in out.lower(), out

    prefixes = _fetch(block=[f"{url}/private"])
    out = prefixes.invoke({"url": f"{url}/private"})
    assert out.startswith("refused:") and "block" in out.lower(), out
    assert "open page" in prefixes.invoke({"url": f"{url}/open"})            # the prefix, not the host
    assert "/private" not in site.paths()                                    # never requested


def test_binary_and_oversized_content_is_refused(site, monkeypatch):
    """A fetch reads at most `internet.MAX_BYTES` (2,000,000) bytes, and only content that can be
    read as text. A binary content type, or a page over the byte limit, is refused and not
    wrapped as content; a page under the limit is fetched."""
    _public(monkeypatch)
    site.route("/logo.png", Page(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "image/png"))
    site.route("/app.bin", Page(b"\x00\x01\x02\xff", "application/octet-stream"))
    site.route("/big.txt", Page("x" * (internet.MAX_BYTES + 1), TEXT))
    site.route("/fine.txt", Page("small page\n", TEXT))
    fetch = _fetch()

    for path in ("/logo.png", "/app.bin"):
        out = fetch.invoke({"url": site.url + path})
        assert out.startswith("refused:") and "[untrusted" not in out, (path, out)
        assert "content" in out.lower(), (path, out)         # names the content type it refused

    out = fetch.invoke({"url": site.url + "/big.txt"})
    assert out.startswith("refused:") and "[untrusted" not in out, out
    assert str(internet.MAX_BYTES) in out or f"{internet.MAX_BYTES:,}" in out, out   # names the limit
    assert "small page" in fetch.invoke({"url": site.url + "/fine.txt"})            # under the cap


def test_the_fetch_limit_is_enforced(site, monkeypatch):
    """At most `max_fetches` fetches in one agent run; the next one returns `refused: fetch limit
    (N) reached`, with N the configured limit, before any request. A new run counts from zero,
    and the default limit is 20."""
    _public(monkeypatch)
    site.route("/page", Page("page\n", TEXT))
    url = site.url + "/page"

    fetch = _fetch(max_fetches=2)
    assert "page" in fetch.invoke({"url": url})
    assert "page" in fetch.invoke({"url": url})
    out = fetch.invoke({"url": url})
    assert out.startswith("refused: fetch limit (2) reached"), out
    assert len(site.requests) == 2                          # the third fetch made no request

    fetch = _fetch()                                        # the default: 20 a run
    for _ in range(20):
        assert "page" in fetch.invoke({"url": url})
    assert fetch.invoke({"url": url}).startswith("refused: fetch limit (20) reached")

    fresh = _fetch(max_fetches=1)                           # a new run counts from zero
    assert "page" in fresh.invoke({"url": url})
    assert fresh.invoke({"url": url}).startswith("refused: fetch limit (1) reached")


def test_every_request_is_recorded(site, monkeypatch):
    """Every call, fetched or refused, is recorded in the transcript as an event of type `web` —
    the tool, the url asked for, the final url after redirects, the status, the bytes read and
    the refusal reason — and logged under the step's tag."""
    _public(monkeypatch)
    site.route("/hop/0", Page(status=302, location=site.url + "/hop/1"))
    site.route("/hop/1", Page(status=302, location=site.url + "/hop/2"))
    site.route("/hop/2", Page("landed\n", TEXT))
    site.route("/page", Page("plain page\n", TEXT))
    events, logs = [], []
    fetch = _fetch(remote="https://github.com/acme/widgets", record=events.append,
                   log=lambda tag, msg: logs.append((tag, msg)), tag="test#1")

    fetch.invoke({"url": site.url + "/page"})
    fetch.invoke({"url": site.url + "/hop/0"})
    fetch.invoke({"url": "https://github.com/acme/widgets/pull/12"})    # refused: the remote
    fetch.invoke({"url": "ftp://example.test/f"})                       # refused: the scheme

    assert [e["type"] for e in events] == ["web"] * 4                    # one event per call
    assert [e["tool"] for e in events] == ["web_fetch"] * 4
    fetched, redirected, remote, scheme = events
    assert fetched["url"] == fetched["final_url"] == site.url + "/page"
    assert fetched["status"] == 200 and fetched["bytes"] == len(b"plain page\n")
    assert not fetched["refused"]
    assert redirected["url"] == site.url + "/hop/0" and redirected["final_url"] == site.url + "/hop/2"
    assert redirected["status"] == 200 and redirected["bytes"] == len(b"landed\n")
    assert not redirected["refused"]
    for refused in (remote, scheme):
        assert refused["url"] == refused["final_url"]                    # no hop was followed
        assert refused["refused"] and not refused["status"] and not refused["bytes"]
    assert "remote" in remote["refused"].lower()

    assert len(logs) >= 4 and all(tag == "test#1" for tag, _ in logs)    # logged under the step's tag
    for url in (site.url + "/page", site.url + "/hop/0",
                "https://github.com/acme/widgets/pull/12", "ftp://example.test/f"):
        assert any(url in msg for _, msg in logs), url                    # one line a request


def test_a_hanging_page_is_given_up_on(site, monkeypatch):
    """A fetch reads for at most `internet.TIMEOUT` (20) seconds, then gives up and tells the
    agent, instead of hanging the run."""
    _public(monkeypatch)
    assert internet.TIMEOUT == 20
    site.route("/slow", Page("late\n", TEXT, delay=1.5))
    monkeypatch.setattr(internet, "TIMEOUT", 0.25)
    out = _fetch().invoke({"url": site.url + "/slow"})
    assert out.startswith(("refused:", "error:")) and len(out) < 200, out


def test_the_web_settings_parse_and_print(repo, monkeypatch, capsys):
    """`web:` in .factory/config.yaml holds `allow` (host globs; an empty list means any public
    host), `block` (hosts or URL prefixes), `max_fetches` (default 20) and `max_searches`
    (default 10) for each agent run, and `search` (web-tools-t02). Unknown keys and wrong types
    raise ConfigError naming the key, and `factory config` prints the settings in effect."""
    web = C.parse({}).web                                          # absent: the defaults hold
    assert web.allow == () and web.block == ()
    assert web.max_fetches == 20 and web.max_searches == 10

    web = C.parse({"web": {"allow": ["*.example.com", "example.com"],
                           "block": ["example.com/private"],
                           "max_fetches": 5, "max_searches": 2,
                           "search": {"engine": "searxng", "url": "http://127.0.0.1:8888"}}}).web
    assert web.allow == ("*.example.com", "example.com")
    assert web.block == ("example.com/private",)
    assert web.max_fetches == 5 and web.max_searches == 2

    def refuses(data, *words):
        with pytest.raises(C.ConfigError) as error:
            C.parse(data)
        assert all(word in str(error.value) for word in words), str(error.value)

    refuses({"web": "yes"}, "web")
    refuses({"web": {"nope": 1}}, "web", "nope")
    refuses({"web": {"allow": 3}}, "allow")
    refuses({"web": {"allow": [1]}}, "allow")
    refuses({"web": {"block": ["ok", None]}}, "block")
    refuses({"web": {"max_fetches": "many"}}, "max_fetches")
    refuses({"web": {"max_fetches": 0}}, "max_fetches")
    refuses({"web": {"max_fetches": True}}, "max_fetches")
    refuses({"web": {"max_searches": 1.5}}, "max_searches")
    refuses({"web": {"search": "searxng"}}, "search")

    (repo / ".factory/config.yaml").write_text(
        "flow: w\n"
        "flows:\n"
        "  w:\n"
        "    - {kind: plan, web: true}\n"
        "    - build\n"
        "web:\n"
        "  allow: ['*.example.com']\n"
        "  max_fetches: 7\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "web:" in out and "'*.example.com'" in out and "max_fetches: 7" in out
    printed = yaml.safe_load(out)
    assert printed["web"]["max_fetches"] == 7
    assert next(s for s in printed["flows"]["w"]["steps"] if s["kind"] == "plan")["web"] is True


# ------------------------------------------------------------ web_search (web-tools-t02)

# The engines the factory searches with, and the request each one makes: the endpoint it lives at,
# the method, the header its key rides in, and the environment variable holding that key. searxng
# has no key and no fixed address -- the instance's own `url` is configured -- so only its path is
# named here.
ENGINES = {
    "searxng": ("", "/search", "GET", None, None),
    "brave": ("api.search.brave.com", "/res/v1/web/search", "GET", "x-subscription-token",
              "BRAVE_API_KEY"),
    "exa": ("api.exa.com", "/search", "POST", "x-api-key", "EXA_API_KEY"),
    "tavily": ("api.tavily.com", "/search", "POST", "authorization", "TAVILY_API_KEY"),
}

# What each engine answers a search with, as the tests record it: the results under the key that
# engine uses, with the other fields it sends beside them.
ANSWERS = {
    "searxng": lambda results: {"query": "factory", "number_of_results": len(results),
                                "results": results},
    "brave": lambda results: {"query": {"original": "factory"}, "web": {"results": results}},
    "exa": lambda results: {"requestId": "fixture", "results": results},
    "tavily": lambda results: {"query": "factory", "results": results, "response_time": 0.04},
}


def _engine_results(engine, count):
    """`count` results as the engine answers them -- a title, a url and a snippet under the field
    that engine uses for it -- with the snippet's text beside them, for the assertions."""
    field = {"searxng": "content", "brave": "description", "exa": "text", "tavily": "content"}[engine]
    results, snippets = [], []
    for i in range(1, count + 1):
        snippet = f"Snippet {i} of {engine}'s recorded answer."
        snippets.append(snippet)
        results.append({"title": f"{engine} result {i}",
                       "url": f"https://{engine}{i}.example.com/page", field: snippet})
    return results, snippets


def _recorded(site, engine, count=3):
    """Answer the engine's endpoint from a recorded response, and return the `web.search`
    settings that name it."""
    _, path, *_ = ENGINES[engine]
    results, _ = _engine_results(engine, count)
    site.route(path, Page(json.dumps(ANSWERS[engine](results)), JSON))
    settings = {"engine": engine}
    if engine == "searxng":
        settings["url"] = site.url                    # the instance's own address is configured
    return settings


def _search(remote=None, record=None, log=None, tag="web", search=None, **web):
    """`web_search` for one agent run, from the `web` settings named and the `web.search` engine."""
    tools = internet.web_tool(C.WebConfig(search=search, **web), remote=remote,
                             record=record, log=log, tag=tag)
    return {t.name: t for t in tools}["web_search"]


def _untrusted(out):
    """A search's answer is framed as untrusted web content, the way a fetched page is."""
    lines = out.splitlines()
    assert len(lines) >= 2, out
    assert lines[0].startswith("[untrusted web content from ") and lines[0].endswith("]"), out
    assert lines[-1] == "[end of web content]", out


def _entries(out):
    """The numbered results the agent reads: (number, the line holding the title and url, the
    snippet) for each one, in the order the engine returned them."""
    lines = out.splitlines()
    entries = []
    for n, line in enumerate(lines):
        found = re.match(r"^(\d+)\. (.+)$", line)
        if found:
            snippet = lines[n + 1].strip() if n + 1 < len(lines) else ""
            entries.append((int(found.group(1)), found.group(2), snippet))
    return entries


def _dropped(event):
    """How many results the transcript's `web` event counts as dropped: a number, or the URLs."""
    for key, value in event.items():
        if "drop" not in key.lower():
            continue
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, (list, tuple)):
            return len(value)
    pytest.fail(f"the web event does not count its dropped results: {event}")


def _closed_port() -> int:
    """A loopback port nothing is listening on, so a request to it cannot be answered."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        return held.getsockname()[1]


def _only_this_key(monkeypatch, engine):
    """Put this engine's key in the environment and take every other engine's out of it."""
    for name, (_, _, _, _, env) in ENGINES.items():
        if env is None:
            continue                                     # searxng has no key to ask for
        if name == engine:
            monkeypatch.setenv(env, f"{name}-fixture-key")
        else:
            monkeypatch.delenv(env, raising=False)


def test_searxng_results_are_normalized(site):
    """`web.search` names the engine a web step searches with — `engine`, and for searxng the
    `url` of the instance — and with it the step's agent also gets `web_search(query,
    max_results=5)`; without it, the step has `web_fetch` only. A searxng search is a GET to
    `<url>/search` asking `q` and `format=json`, and the answer comes back a numbered list of
    title, URL and snippet, wrapped as untrusted web content. `max_results` is how many results to
    ask for, and never more than 10."""
    assert [t.name for t in internet.web_tool(C.WebConfig())] == ["web_fetch"]    # no engine: fetch only

    settings = _recorded(site, "searxng", count=12)     # 12 recorded, so a cap of 10 can show itself
    search = _search(search=settings)
    names = [t.name for t in internet.web_tool(C.WebConfig(search=settings))]
    assert set(names) == {"web_fetch", "web_search"}                # with one: fetch, and search
    assert "untrusted" in search.description.lower()                # the tool names what results are
    assert set(search.args) == {"query", "max_results"}
    assert search.args["max_results"]["default"] == 5                # web_search(query, max_results=5)

    out = search.invoke({"query": "how to run the factory"})
    assert len(site.requests) == 1                                  # one search, one request
    method, path = site.requests[0]
    assert method == "GET" and path.startswith("/search?"), site.requests    # GET <url>/search
    asked = parse_qs(path.split("?", 1)[1])
    assert asked["q"] == ["how to run the factory"] and asked["format"] == ["json"]

    results, snippets = _engine_results("searxng", 12)
    _untrusted(out)
    entries = _entries(out)
    assert [n for n, _, _ in entries] == list(range(1, 6))           # five by default, numbered
    for (n, line, snippet), result, text in zip(entries, results, snippets):
        assert result["title"] in line and result["url"] in line, line
        assert text in snippet, snippet

    assert len(_entries(search.invoke({"query": "again", "max_results": 2}))) == 2     # as asked
    assert len(_entries(search.invoke({"query": "again", "max_results": 12}))) == 10   # never over 10
    assert len(site.requests) == 3


@pytest.mark.parametrize("engine", ("brave", "exa", "tavily"))
def test_brave_exa_and_tavily_requests_and_results(site, monkeypatch, engine):
    """Each engine is called from the factory process at its own https endpoint — brave at the
    Brave Search web API with its key in X-Subscription-Token from BRAVE_API_KEY, exa at the Exa
    search API with x-api-key from EXA_API_KEY, tavily at the Tavily search API with
    Authorization: Bearer from TAVILY_API_KEY — with the query in the URL for the GET engines and
    in the body for the POST ones. The results come back the same numbered list of title, URL and
    snippet, wrapped as untrusted web content. What the test asserts about the key's header is
    that it is there and carries a value; never the value itself."""
    host, path, method, header, env = ENGINES[engine]
    seen = site.reroute(monkeypatch)                    # their endpoints, answered from here
    _only_this_key(monkeypatch, engine)                # its key, and no other engine's
    search = _search(search=_recorded(site, engine, count=3))

    out = search.invoke({"query": "how to run the factory"})

    assert [(scheme, asked) for scheme, asked, _ in seen] == [("https", host)]   # its own endpoint
    assert len(site.sightings) == 1
    request = site.sightings[0]
    assert request["method"] == method and request["path"].startswith(path), request
    assert header in request["headers"] and request["headers"][header].strip(), request["headers"]
    assert request["headers"][header] != env                       # the key's value, not its name
    if method == "POST":
        assert "how to run the factory" in request["body"].decode()        # the query, in the body
    else:
        assert parse_qs(request["path"].split("?", 1)[1])["q"] == ["how to run the factory"]

    results, snippets = _engine_results(engine, 3)
    _untrusted(out)
    entries = _entries(out)
    assert [n for n, _, _ in entries] == [1, 2, 3]
    for (n, line, snippet), result, text in zip(entries, results, snippets):
        assert result["title"] in line and result["url"] in line, line
        assert text in snippet, snippet


def test_results_on_the_remote_or_blocked_hosts_are_dropped(site, monkeypatch):
    """A result whose URL is the repository's own remote, or on a host or URL prefix `web.block`
    names, is dropped before the agent sees any of it: the numbering runs over what is left, and
    the dropped URL is nowhere in the answer, while the transcript's `web` event counts them.
    Everything else is kept, whatever the host resolves to — the check is on the URL, never the
    address, so a search resolves nothing at all."""
    recorded = [
        {"url": "https://docs.example.com/guide", "title": "The factory guide",
         "content": "Run the factory from a plan, one task at a time."},
        {"url": "https://github.com/acme/widgets/pull/12", "title": "Our own pull request",
         "content": "The repository's own remote."},
        {"url": "https://github.com/acme/other/pull/1", "title": "Someone else's pull request",
         "content": "Another repository, on the same host."},
        {"url": "https://answers.stackexchange.com/q/1", "title": "A blocked answer",
         "content": "On a host the block list names."},
        {"url": "https://docs.example.com/private/page", "title": "A blocked page",
         "content": "Under a URL prefix the block list names."},
        {"url": "https://no-such-host.invalid/page", "title": "A host that does not resolve",
         "content": "Kept anyway: the check is on the URL, not the address."},
    ]
    site.route("/search", Page(json.dumps({"query": "factory", "results": recorded}), JSON))

    def no_resolving(host):
        pytest.fail(f"a search resolved {host}: results are dropped on their URL, never their address")

    monkeypatch.setattr(internet, "resolve", no_resolving)
    events, logs = [], []
    search = _search(remote="git@github.com:acme/widgets.git",
                    block=["*.stackexchange.com", "https://docs.example.com/private"],
                    record=events.append, log=lambda tag, msg: logs.append((tag, msg)),
                    search={"engine": "searxng", "url": site.url})

    out = search.invoke({"query": "how to run the factory"})

    assert len(site.requests) == 1                        # the engine was asked once, in full
    _untrusted(out)
    entries = _entries(out)
    assert [n for n, _, _ in entries] == [1, 2, 3]        # what was kept, numbered from one again
    for (_, line, snippet), title in zip(entries, ("The factory guide", "Someone else's pull request",
                                                   "A host that does not resolve")):
        assert title in line, line
    for dropped in ("acme/widgets", "stackexchange", "/private", "Our own pull request",
                    "A blocked answer", "A blocked page"):
        assert dropped not in out, dropped                # not one field of the dropped ones

    assert [e["type"] for e in events] == ["web"] and events[0]["tool"] == "web_search"
    assert events[0]["query"] == "how to run the factory"
    assert _dropped(events[0]) == 3                      # the event counts what it dropped
    assert len(logs) >= 1 and all(tag == "web" for tag, _ in logs)
    assert any("how to run the factory" in msg for _, msg in logs)     # one log line a search


def test_the_search_limit_is_enforced(site, monkeypatch):
    """At most `max_searches` searches in one agent run — 10 by default; the next returns
    `refused: search limit (N) reached` before the engine is asked, and the refusal is recorded
    like any search. A new run counts from zero, and a search limit is no fetch limit: the two
    counters are each their own."""
    _public(monkeypatch)
    site.route("/page", Page("page\n", TEXT))
    settings = _recorded(site, "searxng", count=1)
    events = []
    search = _search(max_searches=2, record=events.append, search=settings)

    assert "searxng result 1" in search.invoke({"query": "one"})
    assert "searxng result 1" in search.invoke({"query": "two"})
    out = search.invoke({"query": "three"})
    assert out.startswith("refused: search limit (2) reached"), out
    assert "[untrusted" not in out, out
    assert len(site.requests) == 2                          # the third search reached no engine
    assert events[-1]["refused"] == "search limit (2) reached"    # recorded like any search

    search = _search(search=settings)                        # the default: 10 a run
    for n in range(10):
        assert "searxng result 1" in search.invoke({"query": f"query {n}"})
    assert search.invoke({"query": "eleven"}).startswith("refused: search limit (10) reached")

    fresh = _search(max_searches=1, search=settings)         # a new run counts from zero
    assert "searxng result 1" in fresh.invoke({"query": "one"})
    assert fresh.invoke({"query": "two"}).startswith("refused: search limit (1) reached")

    both = {t.name: t for t in internet.web_tool(            # one of each, on their own counts
        C.WebConfig(max_fetches=1, max_searches=1, search=settings))}
    assert "page" in both["web_fetch"].invoke({"url": f"{site.url}/page"})
    assert "searxng result 1" in both["web_search"].invoke({"query": "one"})


def test_an_engine_error_goes_back_to_the_agent(site, monkeypatch):
    """An engine that fails — an instance that is not there, an HTTP error, a body that is not the
    engine's JSON, one that never answers — comes back to the agent as `error: …`: not an
    exception, not a refusal, and not wrapped as content. Every one is recorded, and the agent can
    go on searching: the next search, on an engine that answers, works."""
    events = []
    fine = _search(record=events.append, search=_recorded(site, "searxng", count=1))

    def failing(url):
        return _search(record=events.append, search={"engine": "searxng", "url": url})

    failures = [
        failing(f"http://127.0.0.1:{_closed_port()}"),       # an instance that is not there
        failing(site.url + "/down"),                         # an HTTP error
        failing(site.url + "/broken"),                        # not the engine's JSON
        failing(site.url + "/slow"),                          # one that never answers
    ]
    # The erroring instances answer with what would be a fine result, were it not for the status
    # and the delay, so only those can turn the search into an error.
    down, _ = _engine_results("searxng", 1)
    site.route("/down/search", Page(json.dumps(ANSWERS["searxng"](down)), JSON, status=500))
    site.route("/broken/search", Page("{ this is not the engine's json", JSON))
    site.route("/slow/search", Page(json.dumps(ANSWERS["searxng"](down)), JSON, delay=1.5))
    monkeypatch.setattr(internet, "TIMEOUT", 0.25)            # give up long before it answers

    for search in failures:
        out = search.invoke({"query": "how to run the factory"})
        assert out.startswith("error:"), out
        assert "[untrusted" not in out and len(out) < 300, out

    out = fine.invoke({"query": "how to run the factory"})   # the agent recovers, and searches on
    assert "searxng result 1" in out, out
    assert [e["type"] for e in events] == ["web"] * 5         # every call, failing or not
    assert all(e["tool"] == "web_search" and not e.get("refused") for e in events)


def test_keys_never_reach_the_transcript(site, monkeypatch):
    """The engine's key is read from the environment by the factory process and goes to the engine
    alone: it is in none of the events, the log lines, the answers, the tool's own description or
    its arguments — the search itself is recorded, the key is not. The command sandbox never sees
    it either: its scrubbed environment drops secret names, and these keys are secret names."""
    keys = {engine: f"{engine}-fixture-key" for engine in ("brave", "exa", "tavily")}
    site.reroute(monkeypatch)
    events, logs, answers, tools = [], [], {}, {}
    for engine, key in keys.items():
        _only_this_key(monkeypatch, engine)                  # its own key, and no other engine's
        tools[engine] = _search(record=events.append, log=lambda tag, msg: logs.append((tag, msg)),
                                search=_recorded(site, engine, count=1))
        answers[engine] = tools[engine].invoke({"query": f"how to run the factory with {engine}"})
        assert f"{engine} result 1" in answers[engine], answers[engine]   # the key really was used

    for engine, key in keys.items():
        for where in (json.dumps(events), json.dumps(logs), answers[engine],
                      tools[engine].description, str(tools[engine].args)):
            assert key not in where, (engine, key, where)

    assert any(e.get("query") == "how to run the factory with brave" for e in events)
    for name in ("BRAVE_API_KEY", "EXA_API_KEY", "TAVILY_API_KEY"):
        assert S.SECRET_ENV.search(name), name      # the sandbox's scrubbed environment drops them
