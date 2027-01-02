import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests._server import RunningServer


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "notes.sqlite3"
        self.server = RunningServer(self.database)
        self.addCleanup(self.server.stop)
        self.server.start()

    def request(self, method, path, value=None, raw=None):
        status, content_type, body = self.server.request(method, path, value, raw)
        self.assertEqual(content_type, "application/json")
        return status, json.loads(body) if body else None, body

    def test_create_list_and_get_notes(self):
        status, first, _ = self.request("POST", "/api/notes", {"title": "First"})
        self.assertEqual(status, 201)
        self.assertEqual(set(first), {"id", "title", "body", "created_at"})
        self.assertIsInstance(first["id"], int)
        self.assertEqual((first["title"], first["body"]), ("First", ""))
        self.assertIsNotNone(datetime.fromisoformat(first["created_at"]).utcoffset())

        status, second, _ = self.request(
            "POST", "/api/notes", {"title": "Second", "body": "Text"})
        self.assertEqual(status, 201)
        status, notes, _ = self.request("GET", "/api/notes")
        self.assertEqual(status, 200)
        self.assertEqual([note["id"] for note in notes], [second["id"], first["id"]])
        status, fetched, _ = self.request("GET", f"/api/notes/{first['id']}")
        self.assertEqual((status, fetched), (200, first))

    def test_bad_requests_and_missing_notes_have_json_errors(self):
        cases = [
            (b"{", "invalid JSON"),
            (b"[]", "object"),
            (b"{}", "title"),
            (b'{"title": "  "}', "blank"),
            (json.dumps({"title": "x" * 201}).encode(), "200"),
            (b'{"title": "ok", "body": 4}', "body"),
        ]
        for raw, message in cases:
            with self.subTest(raw=raw):
                status, error, _ = self.request("POST", "/api/notes", raw=raw)
                self.assertEqual(status, 400)
                self.assertIn(message, error["error"])
        for method in ("GET", "DELETE"):
            status, error, _ = self.request(method, "/api/notes/999")
            self.assertEqual((status, error), (404, {"error": "not found"}))

    def test_delete_returns_an_empty_204(self):
        _, note, _ = self.request("POST", "/api/notes", {"title": "Delete me"})
        status, value, body = self.request("DELETE", f"/api/notes/{note['id']}")
        self.assertEqual((status, value, body), (204, None, b""))
        status, _, _ = self.request("GET", f"/api/notes/{note['id']}")
        self.assertEqual(status, 404)

    def test_notes_survive_a_restart(self):
        _, note, _ = self.request("POST", "/api/notes", {"title": "Saved", "body": "On disk"})
        self.server.stop()
        self.server.start()
        status, fetched, _ = self.request("GET", f"/api/notes/{note['id']}")
        self.assertEqual((status, fetched), (200, note))


if __name__ == "__main__":
    unittest.main()
