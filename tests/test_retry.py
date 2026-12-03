"""Tests for the Skland gateway retry (405 限流 / 5xx 抖动)."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from core.skland import SklandClient, SklandError


class _Handler(BaseHTTPRequestHandler):
    """Return one status per configured step, then a JSON body."""

    steps: list[int] = []
    hits: list[str] = []

    def log_message(self, *args):  # noqa: A003 - silence the test server
        return

    def _reply(self) -> None:
        type(self).hits.append(self.command)
        status = type(self).steps.pop(0) if type(self).steps else 200
        body = json.dumps({"code": 0, "message": "OK", "data": {"ok": True}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _reply
    do_POST = _reply


@pytest.fixture
def server():
    """Start a throwaway HTTP server and yield its base URL."""
    _Handler.steps = []
    _Handler.hits = []
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", _Handler
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_get_retries_after_405(server):
    base, handler = server
    handler.steps = [405]
    client = SklandClient({"zonai": base})
    payload = asyncio.run(client._request("GET", base + "/x"))
    assert payload["data"] == {"ok": True}
    assert handler.hits == ["GET", "GET"]


def test_get_gives_up_after_one_retry(server):
    base, handler = server
    handler.steps = [405, 405]
    client = SklandClient({"zonai": base})
    with pytest.raises(SklandError) as info:
        asyncio.run(client._request("GET", base + "/x"))
    assert "405" in str(info.value)
    assert handler.hits == ["GET", "GET"]


def test_post_is_never_retried(server):
    """签到这类写接口不能因为限流被重复提交。"""
    base, handler = server
    handler.steps = [405]
    client = SklandClient({"zonai": base})
    with pytest.raises(SklandError):
        asyncio.run(client._request("POST", base + "/x", json_data={}))
    assert handler.hits == ["POST"]


def test_plain_success_is_single_request(server):
    base, handler = server
    client = SklandClient({"zonai": base})
    assert asyncio.run(client._request("GET", base + "/x"))["code"] == 0
    assert handler.hits == ["GET"]
