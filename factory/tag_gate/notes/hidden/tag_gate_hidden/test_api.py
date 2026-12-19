"""Hidden REST API checks; these run against a real server subprocess."""

import http.client
import json
import socket
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path


class ApiTest(unittest.TestCase):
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

    def request(self, method, path, value=None, raw=None):
        body = raw
        headers = {}
        if value is not None:
            body = json.dumps(value).encode("utf-8")
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            content_type = response.getheader("Content-Type")
            self.assertIsNotNone(content_type)
            self.assertEqual(content_type.split(";", 1)[0], "application/json")
            return response.status, content_type, data
        finally:
            connection.close()

    def json_request(self, method, path, value=None, raw=None):
        status, _, body = self.request(method, path, value, raw)
        return status, json.loads(body) if body else None, body

    def assert_note(self, note, title, body):
        self.assertEqual(set(note), {"id", "title", "body", "created_at"})
        self.assertIsInstance(note["id"], int)
        self.assertEqual(note["title"], title)
        self.assertEqual(note["body"], body)
        self.assertIsInstance(note["created_at"], str)
        stamp = datetime.fromisoformat(note["created_at"].replace("Z", "+00:00"))
        self.assertEqual(stamp.utcoffset(), timezone.utc.utcoffset(None))

    def test_empty_list_create_retrieve_and_newest_first_order(self):
        status, notes, _ = self.json_request("GET", "/api/notes")
        self.assertEqual((status, notes), (200, []))

        status, first, _ = self.json_request("POST", "/api/notes", {"title": "first"})
        self.assertEqual(status, 201)
        self.assert_note(first, "first", "")
        status, second, _ = self.json_request(
            "POST", "/api/notes", {"title": "second", "body": "remember this"})
        self.assertEqual(status, 201)
        self.assert_note(second, "second", "remember this")
        self.assertNotEqual(first["id"], second["id"])

        status, fetched, _ = self.json_request("GET", f"/api/notes/{first['id']}")
        self.assertEqual((status, fetched), (200, first))
        status, notes, _ = self.json_request("GET", "/api/notes")
        self.assertEqual(status, 200)
        self.assertEqual(notes, [second, first])

    def test_invalid_json_and_invalid_fields_return_400_errors(self):
        invalid = (
            b"{not JSON",
            b"[]",
            b"{}",
            b'{"title": null}',
            b'{"title": 4}',
            b'{"title": "   "}',
            json.dumps({"title": "x" * 201}).encode("utf-8"),
            b'{"title": "valid", "body": 4}',
        )
        for raw in invalid:
            with self.subTest(raw=raw):
                status, error, _ = self.json_request("POST", "/api/notes", raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(set(error), {"error"})
                self.assertIsInstance(error["error"], str)
                self.assertTrue(error["error"])
        status, notes, _ = self.json_request("GET", "/api/notes")
        self.assertEqual((status, notes), (200, []))

    def test_delete_is_empty_and_missing_notes_have_the_exact_404_body(self):
        status, error, _ = self.json_request("GET", "/api/notes/999")
        self.assertEqual((status, error), (404, {"error": "not found"}))
        status, error, _ = self.json_request("DELETE", "/api/notes/999")
        self.assertEqual((status, error), (404, {"error": "not found"}))

        _, note, _ = self.json_request("POST", "/api/notes", {"title": "temporary"})
        status, value, body = self.json_request("DELETE", f"/api/notes/{note['id']}")
        self.assertEqual((status, value, body), (204, None, b""))
        status, error, _ = self.json_request("GET", f"/api/notes/{note['id']}")
        self.assertEqual((status, error), (404, {"error": "not found"}))

    def test_notes_persist_across_a_restart_on_the_same_database(self):
        _, note, _ = self.json_request(
            "POST", "/api/notes", {"title": "persistent", "body": "still here"})
        self.stop_server()
        self.start_server()
        status, notes, _ = self.json_request("GET", "/api/notes")
        self.assertEqual((status, notes), (200, [note]))


if __name__ == "__main__":
    unittest.main()
