"""Serve the notes REST API and its browser application."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .store import Store


class NotesHandler(BaseHTTPRequestHandler):
    server_version = "Notes/1.0"

    def _path(self):
        return urlsplit(self.path).path

    def _json(self, status, value=None):
        body = b"" if status == 204 else json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _error(self, status, message):
        self._json(status, {"error": message})

    def _note_id(self, path):
        match = re.fullmatch(r"/api/notes/(\d+)", path)
        return int(match.group(1)) if match else None

    def do_GET(self):
        path = self._path()
        if path == "/api/notes":
            self._json(200, self.server.store.list())
            return
        note_id = self._note_id(path)
        if note_id is not None:
            note = self.server.store.get(note_id)
            if note is None:
                self._error(404, "not found")
            else:
                self._json(200, note)
            return
        if path.startswith("/api/"):
            self._error(404, "not found")
            return
        self._static(path)

    def do_POST(self):
        if self._path() != "/api/notes":
            self._error(404, "not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 1024 * 1024:
                raise ValueError("invalid request size")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self._error(400, "invalid JSON")
            return
        if not isinstance(data, dict):
            self._error(400, "expected a JSON object")
            return
        title = data.get("title")
        if not isinstance(title, str):
            self._error(400, "title is required and must be a string")
            return
        if len(title) > 200:
            self._error(400, "title must be at most 200 characters")
            return
        title = title.strip()
        if not title:
            self._error(400, "title must not be blank")
            return
        body = data.get("body", "")
        if not isinstance(body, str):
            self._error(400, "body must be a string")
            return
        self._json(201, self.server.store.create(title, body))

    def do_DELETE(self):
        note_id = self._note_id(self._path())
        if note_id is not None and self.server.store.delete(note_id):
            self._json(204)
            return
        self._error(404, "not found")

    def _static(self, path):
        try:
            decoded = unquote(path, errors="strict")
        except UnicodeDecodeError:
            self._error(404, "not found")
            return
        if "\0" in decoded:
            self._error(404, "not found")
            return
        root = Path(self.server.web_dir).resolve()
        relative = "index.html" if decoded == "/" else decoded.lstrip("/")
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            self._error(404, "not found")
            return
        try:
            body = candidate.read_bytes()
        except OSError:
            self._error(404, "not found")
            return
        content_type = {
            ".html": "text/html",
            ".js": "text/javascript",
        }.get(candidate.suffix, mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the notes server")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", required=True)
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), NotesHandler)
    server.store = Store(args.db)
    server.web_dir = Path(__file__).resolve().parent.parent / "web"
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
