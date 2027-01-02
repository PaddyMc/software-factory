"""`ollama:` models, and `openai:` models with OPENAI_BASE_URL, reach their own endpoint (docs/reference.md)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from langchain_core.tools import tool

from factory import agents, prices

MODEL = "openai:gpt-oss:120b"
OLLAMA = "ollama:deepseek-v4.1-flash:1214"


@pytest.fixture
def endpoint():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append((self.path, self.headers["authorization"], body))
            message = {"role": "assistant", "content": "ok"}
            reply = json.dumps({"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen
    server.shutdown()
    server.server_close()


@tool
def read_file(path: str) -> str:
    """Read a file."""
    return path


def test_openai_models_use_the_custom_endpoint(endpoint, monkeypatch):
    url, seen = endpoint
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    monkeypatch.setenv("OPENAI_API_KEY", "endpoint-key")
    assert agents.build_model(MODEL).bind_tools([read_file]).invoke("hi").content == "ok"
    (path, authorization, body), = seen
    assert path == "/v1/chat/completions" and authorization == "Bearer endpoint-key"
    assert body["model"] == "gpt-oss:120b"
    assert [t["function"]["name"] for t in body["tools"]] == ["read_file"]


def test_ollama_models_use_their_own_key_and_url(endpoint, monkeypatch):
    url, seen = endpoint
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/not-this-one")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("OLLAMA_BASE_URL", url)
    monkeypatch.setenv("OLLAMA_API_KEY", "ollama-key")
    assert agents.build_model(OLLAMA).bind_tools([read_file]).invoke("hi").content == "ok"
    (path, authorization, body), = seen
    assert path == "/v1/chat/completions" and authorization == "Bearer ollama-key"
    assert body["model"] == "deepseek-v4.1-flash:1214"
    assert [t["function"]["name"] for t in body["tools"]] == ["read_file"]


def test_ollama_models_default_to_ollama_cloud(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/not-this-one")
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setenv("OLLAMA_API_KEY", "ollama-key")
    assert agents.build_model(OLLAMA).openai_api_base == "https://ollama.com/v1"


def test_the_openai_key_is_never_sent_to_ollama(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    with pytest.raises(KeyError, match="OLLAMA_API_KEY"):
        agents.build_model(OLLAMA)


def test_custom_endpoints_need_their_key_and_have_no_price():
    assert agents.missing_keys({"build": MODEL, "review": OLLAMA}, {}) == ["OLLAMA_API_KEY", "OPENAI_API_KEY"]
    assert prices.per_token(MODEL) is None and prices.per_token(OLLAMA) is None
