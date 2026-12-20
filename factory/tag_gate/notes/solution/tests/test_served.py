import json
import tempfile
import unittest
from pathlib import Path

from tests._server import RunningServer


class ServedAppTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.server = RunningServer(Path(self.temporary.name) / "notes.sqlite3")
        self.addCleanup(self.server.stop)
        self.server.start()

    def test_the_server_serves_the_page_and_modules(self):
        for path, content_type, marker in (
            ("/", "text/html", b'<form id="new-note">'),
            ("/app.js", "text/javascript", b"renderNotes"),
            ("/notes.js", "text/javascript", b"export function"),
        ):
            with self.subTest(path=path):
                status, actual_type, body = self.server.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(actual_type.split(";", 1)[0], content_type)
                self.assertIn(marker, body)

    def test_missing_and_escaping_paths_are_404_and_the_api_still_works(self):
        for path in ("/missing.js", "/../notes/server.py", "/%2e%2e/notes/server.py"):
            with self.subTest(path=path):
                status, _, _ = self.server.request("GET", path)
                self.assertEqual(status, 404)
        status, content_type, body = self.server.request("GET", "/api/notes")
        self.assertEqual((status, content_type, json.loads(body)), (200, "application/json", []))


if __name__ == "__main__":
    unittest.main()
