"""Admin, pairing and world-state routes require credentials (ECO-004 F1–F5, F10).

The gateway binds 0.0.0.0 by default, so an unauthenticated admin route is
reachable from the local network. TestClient connects as host "testclient",
i.e. a remote, non-loopback client.
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from ollabridge.core import runtime_settings as rts
from ollabridge.core import security
from ollabridge.core.pairing import PairingManager

KEY = "test-admin-key-0123456789"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(rts, "_STORE_FILE", tmp_path / "runtime_settings.json")
    monkeypatch.setattr(rts, "_cache", None)
    monkeypatch.setattr(security.settings, "API_KEYS", KEY)
    monkeypatch.setattr(security.settings, "DATA_DIR", tmp_path, raising=False)
    security.set_pairing_manager(None)
    yield
    security.set_pairing_manager(None)
    monkeypatch.setattr(rts, "_cache", None)


def _client() -> TestClient:
    from ollabridge.api.cloud_routes import router as cloud_router
    from ollabridge.api.pair import router as pair_router
    from ollabridge.api.world_state import router as world_router

    app = FastAPI()
    app.include_router(cloud_router)
    app.include_router(pair_router)
    app.include_router(world_router)
    return TestClient(app)


PROTECTED = [
    ("GET", "/admin/cloud/status", None),
    ("GET", "/admin/cloud/huggingface", None),
    ("POST", "/admin/cloud/pair/start", {"cloud_url": "https://example.test"}),
    ("POST", "/admin/cloud/pair/poll", None),
    ("POST", "/admin/cloud/connect", {"cloud_url": "https://example.test", "device_token": "t"}),
    ("POST", "/admin/cloud/disconnect", None),
    ("POST", "/admin/cloud/unlink", None),
    ("POST", "/pair/generate", None),
    ("GET", "/pair/devices", None),
    ("POST", "/pair/revoke", {"device_id": "dev-1"}),
    ("POST", "/v1/world-state/update", {}),
    ("POST", "/world-state/update", {}),
    ("GET", "/v1/persona/p1/motion", None),
]


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED)
def test_remote_caller_without_credentials_is_refused(method, path, body):
    resp = _client().request(method, path, json=body)
    assert resp.status_code == 401, (path, resp.status_code, resp.text)


def test_public_pairing_routes_stay_public():
    client = _client()
    assert client.get("/pair/info").status_code == 200
    # Exchanging a code is how a device obtains a token: no credential needed,
    # a wrong code is refused on its own merits.
    assert client.post("/pair", json={"code": "000000", "label": "x"}).status_code == 401


def test_admin_key_can_manage_pairing():
    client = _client()
    headers = {"Authorization": f"Bearer {KEY}"}
    assert client.post("/pair/generate", headers=headers).status_code == 200
    assert client.get("/pair/devices", headers=headers).status_code == 200


def test_paired_device_token_cannot_manage_pairing(monkeypatch):
    monkeypatch.setattr(security, "_effective_auth_mode", lambda: "pairing")
    mgr = PairingManager()
    security.set_pairing_manager(mgr)
    code = mgr.generate_code().code
    token = mgr.exchange(code, "phone")
    assert token
    client = _client()
    client.app.state.pairing_manager = mgr
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/pair/devices", headers=headers).status_code == 403
    assert client.post("/pair/generate", headers=headers).status_code == 403


class _Req:
    def __init__(self, host):
        self.client = type("C", (), {"host": host})()


def test_default_key_only_works_on_the_local_machine(monkeypatch):
    monkeypatch.setattr(security.settings, "API_KEYS", security.DEFAULT_API_KEY)
    key = security.DEFAULT_API_KEY
    assert security.require_api_key(_Req("127.0.0.1"), x_api_key=key, authorization=None) == key
    with pytest.raises(HTTPException) as exc:
        security.require_api_key(_Req("203.0.113.9"), x_api_key=key, authorization=None)
    assert exc.value.status_code == 401


def test_only_admin_principals_may_read_the_gateway_key():
    assert security.is_admin_principal(KEY)
    assert security.is_admin_principal(security.LOCAL_TRUST)
    assert not security.is_admin_principal("mtx_paired_device_token")


@pytest.mark.asyncio
async def test_cloud_bridge_asks_the_gateway_for_one_json_reply(monkeypatch):
    from ollabridge.cloud import bridge_manager

    seen = {}
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(
        bridge_manager.httpx, "AsyncClient",
        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}),
    )
    mgr = bridge_manager.CloudBridgeManager.__new__(bridge_manager.CloudBridgeManager)
    reply = await mgr._forward_chat({"model": "m", "messages": [], "stream": True})
    assert seen["stream"] is False
    assert reply["choices"][0]["message"]["content"] == "ok"
