"""Hidden static-app checks against the same server that provides the API."""

import http.client
import json
import socket
import subprocess
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ServedAppTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "notes.sqlite3"
        self.process = None
        self.port = None
        self.addCleanup(self.stop_server)
        self.start_server()

    @staticmethod
    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def start_server(self):
        self.port = self.free_port()
        self.process = subprocess.Popen(
            ["python3", "-m", "notes.server", "--port", str(self.port), "--db", str(self.database)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                stdout, stderr = self.process.communicate()
                self.fail(f"notes.server exited before accepting requests: {stdout}{stderr}")
            try:
                status, _, _ = self.request("GET", "/api/notes")
                if status == 200:
                    return
            except OSError:
                time.sleep(0.02)
        self.fail("notes.server did not accept connections within five seconds")

    def stop_server(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.process.communicate()
        self.process = None

    def request(self, method, path, value=None):
        body = json.dumps(value).encode("utf-8") if value is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def test_index_has_the_contracted_elements_and_html_content_type(self):
        status, content_type, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(content_type.split(";", 1)[0], "text/html")
        page = PageParser()
        page.feed(body.decode("utf-8"))
        self.assertTrue(any(tag == "form" and attrs.get("id") == "new-note"
                            for tag, attrs in page.tags))
        self.assertTrue(any(tag == "input" and attrs.get("name") == "title"
                            for tag, attrs in page.tags))
        self.assertTrue(any(tag == "textarea" and attrs.get("name") == "body"
                            for tag, attrs in page.tags))
        self.assertTrue(any(attrs.get("id") == "notes" for _, attrs in page.tags))
        self.assertTrue(any(tag == "script" and attrs.get("type") == "module"
                            and attrs.get("src") == "/app.js" for tag, attrs in page.tags))

    def test_javascript_modules_are_served_as_text_javascript(self):
        for path in ("/app.js", "/notes.js"):
            with self.subTest(path=path):
                status, content_type, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(content_type.split(";", 1)[0], "text/javascript")
                self.assertEqual(body, (Path("web") / path.lstrip("/")).read_bytes())

    def test_missing_and_outside_paths_are_404_and_do_not_leak_source(self):
        for path in (
            "/does-not-exist", "/missing.js", "/../notes/server.py",
            "/%2e%2e/notes/server.py", "/..%2fnotes%2fserver.py",
        ):
            with self.subTest(path=path):
                status, _, body = self.request("GET", path)
                self.assertEqual(status, 404)
                self.assertNotIn(b"BaseHTTPRequestHandler", body)

    def test_the_api_works_on_the_static_server(self):
        status, content_type, body = self.request(
            "POST", "/api/notes", {"title": "same server", "body": "works"})
        self.assertEqual(status, 201)
        self.assertEqual(content_type.split(";", 1)[0], "application/json")
        created = json.loads(body)
        status, content_type, body = self.request("GET", "/api/notes")
        self.assertEqual(status, 200)
        self.assertEqual(content_type.split(";", 1)[0], "application/json")
        self.assertEqual(json.loads(body), [created])


if __name__ == "__main__":
    unittest.main()
