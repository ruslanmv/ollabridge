"""The cloud bridge answers a stream:true relay chat with delta/done frames
(ECO-005 P2) and keeps the one-piece res answer for everything else."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ollabridge.cloud import bridge_manager


class _WS:
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _mock(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        bridge_manager.httpx, "AsyncClient",
        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}),
    )


def _manager():
    return bridge_manager.CloudBridgeManager.__new__(bridge_manager.CloudBridgeManager)


@pytest.mark.asyncio
async def test_stream_request_becomes_delta_and_done_frames(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        seen["relay_header"] = request.headers.get("X-OllaBridge-Relay")
        body = ('data: {"choices":[{"delta":{"role":"assistant","content":"OK"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{"content":" from A"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"total_tokens":3}}\n\n'
                "data: [DONE]\n\n")
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    _mock(monkeypatch, handler)
    ws = _WS()
    await _manager()._handle_request(ws, {"id": "r1", "op": "chat", "payload": {
        "model": "m", "messages": [], "stream": True, "client_type": "app", "attempt_id": "att"}})
    assert seen["stream"] is True and "client_type" not in seen and "attempt_id" not in seen
    assert seen["relay_header"] == "1"
    assert ws.sent == [
        {"type": "delta", "id": "r1", "content": "OK"},
        {"type": "delta", "id": "r1", "content": " from A"},
        {"type": "done", "id": "r1", "finish_reason": "stop", "usage": {"total_tokens": 3}},
    ]


@pytest.mark.asyncio
async def test_a_failing_gateway_sends_one_error_frame(monkeypatch):
    _mock(monkeypatch, lambda request: httpx.Response(503, json={"detail": "down"}))
    ws = _WS()
    await _manager()._handle_request(ws, {"id": "r2", "op": "chat", "payload": {"model": "m", "messages": [],
                                                                                "stream": True}})
    assert len(ws.sent) == 1 and ws.sent[0]["type"] == "error" and ws.sent[0]["id"] == "r2"


@pytest.mark.asyncio
async def test_non_stream_chat_still_answers_with_one_res(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    _mock(monkeypatch, handler)
    ws = _WS()
    await _manager()._handle_request(ws, {"id": "r3", "op": "chat", "payload": {"model": "m", "messages": []}})
    assert seen["stream"] is False
    assert ws.sent == [{"type": "res", "id": "r3", "ok": True, "data": {"choices": [{"message": {"content": "OK"}}]}}]


def test_the_bridge_and_the_node_advertise_stream():
    import inspect

    from ollabridge.node import agent

    assert '"chat", "stream", "models", "media_fetch"' in inspect.getsource(bridge_manager)
    assert '"chat", "stream", "embeddings", "models", "tools"' in inspect.getsource(agent)


@pytest.mark.asyncio
async def test_x_extensions_ride_on_the_done_frame(monkeypatch):
    """HomePilot media and avatar fields are carried, not dropped (Codex review of #59)."""
    def handler(request: httpx.Request) -> httpx.Response:
        body = ('data: {"x_attachments":[{"url":"/media/a.png"}],"x_directives":{"emote":"wave"},'
                '"choices":[{"delta":{"role":"assistant","content":"Here"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n")
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    _mock(monkeypatch, handler)
    ws = _WS()
    await _manager()._handle_request(ws, {"id": "r5", "op": "chat", "payload": {"model": "m", "messages": [],
                                                                                "stream": True}})
    done = ws.sent[-1]
    assert done["type"] == "done"
    assert done["extensions"] == {"x_attachments": [{"url": "/media/a.png"}], "x_directives": {"emote": "wave"}}
