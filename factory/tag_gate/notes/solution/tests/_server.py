"""Helpers for tests that exercise the real HTTP server."""

import http.client
import json
import socket
import subprocess
import time


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RunningServer:
    def __init__(self, database):
        self.database = database
        self.process = None
        self.port = None

    def start(self):
        self.port = free_port()
        self.process = subprocess.Popen(
            ["python3", "-m", "notes.server", "--port", str(self.port), "--db", str(self.database)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                stdout, stderr = self.process.communicate()
                raise AssertionError(f"server exited: {stdout}{stderr}")
            try:
                status, _, _ = self.request("GET", "/api/notes")
                if status == 200:
                    return self
            except OSError:
                time.sleep(0.02)
        raise AssertionError("server did not become ready")

    def stop(self):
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
        body = raw if raw is not None else None
        headers = {}
        if value is not None:
            body = json.dumps(value).encode("utf-8")
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, response.getheader("Content-Type"), data
        finally:
            connection.close()
