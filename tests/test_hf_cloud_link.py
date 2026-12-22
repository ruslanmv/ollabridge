"""'Also connect on Cloud' for Hugging Face: the gateway asks the paired Cloud
whether the account's Hugging Face is connected there, and never sends the
key saved on this PC.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from ollabridge.cloud import device_config, hf_cloud_link
from ollabridge.cloud.device_config import CloudDeviceCredentials
from ollabridge.core import runtime_settings as rts
from ollabridge.core import security

ADMIN_KEY = "test-admin-key-0123456789"
DEVICE_TOKEN = "dev-token-abc123"
LOCAL_HF_KEY = "hf_localkeythatmustneverleave"
CLOUD = "https://cloud.example.test"

FIELDS = {
    "paired",
    "offered",
    "reason",
    "can_link",
    "connected",
    "state",
    "personal_chat_enabled",
    "manage_url",
    "cloud_host",
}


def cloud_answer(**over):
    body = {
        "provider": "huggingface",
        "link_enabled": True,
        "personal_chat_enabled": False,
        "can_link": True,
        "connected": False,
        "connection": None,
        "manage_url": f"{CLOUD}/my-ai",
        "credential_shared_with_devices": False,
    }
    body.update(over)
    return body


class Cloud:
    """A stand-in for OllaBridge Cloud that records what it was sent."""

    def __init__(self, status=200, body=None, raw=None, error=None):
        self.status, self.body, self.raw, self.error = status, body, raw, error
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.raw is not None:
            return httpx.Response(self.status, content=self.raw)
        return httpx.Response(
            self.status, json=self.body if self.body is not None else cloud_answer()
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


async def ask(cloud: Cloud, cloud_url: str = CLOUD, token: str = DEVICE_TOKEN):
    return await hf_cloud_link.fetch_status(
        cloud_url=cloud_url,
        device_token=token,
        transport=cloud.transport,
    )


# ── What is asked, and what is sent ──────────────────────────────────


@pytest.mark.asyncio
async def test_asks_the_paired_cloud_with_the_device_token_and_nothing_else():
    cloud = Cloud()
    result = await ask(cloud)

    assert len(cloud.requests) == 1
    sent = cloud.requests[0]
    assert sent.method == "GET"
    assert str(sent.url) == f"{CLOUD}/account/hf/status"
    assert sent.headers["Authorization"] == f"Bearer {DEVICE_TOKEN}"
    assert sent.content == b""
    assert sent.url.query == b""
    assert result == {
        "paired": True,
        "offered": True,
        "reason": "ok",
        "can_link": True,
        "connected": False,
        "state": None,
        "personal_chat_enabled": False,
        "manage_url": f"{CLOUD}/my-ai",
        "cloud_host": "cloud.example.test",
    }


@pytest.mark.asyncio
async def test_the_local_hugging_face_key_is_never_sent(monkeypatch):
    monkeypatch.setenv("HUGGINGFACE_API_KEY", LOCAL_HF_KEY)
    monkeypatch.setenv("HF_TOKEN", LOCAL_HF_KEY)
    cloud = Cloud()
    await ask(cloud)

    sent = cloud.requests[0]
    wire = str(sent.url) + repr(sorted(sent.headers.items())) + sent.content.decode()
    assert LOCAL_HF_KEY not in wire
    assert "hf_" not in wire


@pytest.mark.asyncio
async def test_a_redirect_is_not_followed_so_the_token_stays_with_the_paired_cloud():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            302,
            headers={"Location": "https://elsewhere.example.test/account/hf/status"},
        )

    result = await hf_cloud_link.fetch_status(
        cloud_url=CLOUD,
        device_token=DEVICE_TOKEN,
        transport=httpx.MockTransport(handler),
    )
    assert seen == [f"{CLOUD}/account/hf/status"]
    assert result["reason"] == "unreachable"
    assert result["offered"] is False


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ("https://cloud.example.test", "https://cloud.example.test"),
        ("https://cloud.example.test/", "https://cloud.example.test"),
        ("wss://cloud.example.test/relay/connect", "https://cloud.example.test"),
        ("ws://localhost:8787/relay/connect", "http://localhost:8787"),
        ("http://127.0.0.1:8787", "http://127.0.0.1:8787"),
        ("cloud.example.test", "https://cloud.example.test"),
        ("https://Cloud.Example.Test/some/path?x=1", "https://Cloud.Example.Test"),
        ("", ""),
        ("   ", ""),
        ("ftp://cloud.example.test", ""),
        ("https://user:pw@cloud.example.test", ""),
        ("https://", ""),
    ],
)
def test_http_base_keeps_only_the_origin(saved, expected):
    assert hf_cloud_link.http_base(saved) == expected


@pytest.mark.asyncio
async def test_a_relay_address_is_asked_over_https():
    cloud = Cloud()
    await ask(cloud, cloud_url="wss://cloud.example.test/relay/connect")
    assert str(cloud.requests[0].url) == f"{CLOUD}/account/hf/status"


# ── Every outcome is a state with the same shape ─────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cloud_url", "token"), [("", DEVICE_TOKEN), (CLOUD, ""), ("ftp://x", DEVICE_TOKEN)]
)
async def test_without_usable_pairing_nothing_is_sent(cloud_url, token):
    cloud = Cloud()
    result = await ask(cloud, cloud_url=cloud_url, token=token)
    assert cloud.requests == []
    assert result["paired"] is False
    assert result["reason"] == "not_paired"
    assert set(result) == FIELDS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (404, "not_offered"),
        (401, "token_rejected"),
        (403, "token_rejected"),
        (429, "unreachable"),
        (500, "unreachable"),
        (503, "unreachable"),
    ],
)
async def test_cloud_refusals_are_states_not_errors(status, reason):
    result = await ask(Cloud(status=status, body={"detail": "x"}))
    assert result["reason"] == reason
    assert result["paired"] is True
    assert result["offered"] is False
    assert result["manage_url"] is None
    assert set(result) == FIELDS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("no route"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
    ],
)
async def test_a_cloud_that_cannot_be_reached_is_reported_quietly(error, caplog):
    with caplog.at_level("DEBUG"):
        result = await ask(Cloud(error=error))
    assert result["reason"] == "unreachable"
    assert result["paired"] is True
    assert DEVICE_TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw", [b"<html>not json</html>", b"[1, 2]", b'"text"', b"null"]
)
async def test_an_answer_that_is_not_the_expected_object_is_not_trusted(raw):
    result = await ask(Cloud(raw=raw))
    assert result["reason"] == "unexpected"
    assert result["offered"] is False


@pytest.mark.asyncio
async def test_connected_states_are_passed_on():
    for state in ("active", "expired", "reconnect_required"):
        body = cloud_answer(
            connected=True,
            can_link=True,
            connection={"provider": "huggingface", "state": state},
        )
        result = await ask(Cloud(body=body))
        assert (result["connected"], result["state"]) == (True, state)


@pytest.mark.asyncio
async def test_only_known_fields_reach_the_ui():
    body = cloud_answer(
        connected=True,
        personal_chat_enabled=True,
        connection={
            "provider": "huggingface",
            "state": "active",
            "username": "someone",
            "access_token": "hf_oauth_should_not_pass",
            "scopes": ["inference-api"],
        },
        access_token="hf_oauth_should_not_pass",
        surprise={"nested": True},
    )
    result = await ask(Cloud(body=body))
    assert set(result) == FIELDS
    assert result["personal_chat_enabled"] is True
    flat = json.dumps(result)
    assert "someone" not in flat
    assert "hf_oauth_should_not_pass" not in flat


@pytest.mark.asyncio
async def test_values_of_the_wrong_type_do_not_count():
    body = cloud_answer(
        can_link="yes",
        connected=1,
        personal_chat_enabled="true",
        connection={"state": "made-up"},
    )
    result = await ask(Cloud(body=body))
    assert result["can_link"] is False
    assert result["connected"] is False
    assert result["personal_chat_enabled"] is False
    assert result["state"] is None

    result = await ask(
        Cloud(body=cloud_answer(connected=True, connection={"state": "made-up"}))
    )
    assert (result["connected"], result["state"]) == (True, None)

    result = await ask(Cloud(body=cloud_answer(connected=True, connection="active")))
    assert (result["connected"], result["state"]) == (True, None)


# ── The page that is opened in the browser ───────────────────────────


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ("https://cloud.example.test/my-ai", "https://cloud.example.test/my-ai"),
        # The Cloud's public address can differ from the one paired with.
        ("https://app.example.test/my-ai", "https://app.example.test/my-ai"),
        ("https://app.example.test/my-ai/", "https://app.example.test/my-ai"),
        (
            "https://app.example.test/my-ai?next=https://evil.test#frag",
            "https://app.example.test/my-ai",
        ),
        ("http://localhost:8787/my-ai", "http://localhost:8787/my-ai"),
        # Anything else falls back to the paired Cloud's own page.
        ("http://app.example.test/my-ai", "https://cloud.example.test/my-ai"),
        ("https://app.example.test/login", "https://cloud.example.test/my-ai"),
        ("https://user:pw@app.example.test/my-ai", "https://cloud.example.test/my-ai"),
        ("javascript:alert(1)", "https://cloud.example.test/my-ai"),
        ("//app.example.test/my-ai", "https://cloud.example.test/my-ai"),
        ("/my-ai", "https://cloud.example.test/my-ai"),
        ("https://[bad/my-ai", "https://cloud.example.test/my-ai"),
        ("", "https://cloud.example.test/my-ai"),
        (None, "https://cloud.example.test/my-ai"),
        (42, "https://cloud.example.test/my-ai"),
        ({"url": "x"}, "https://cloud.example.test/my-ai"),
    ],
)
def test_manage_url_is_checked_before_it_reaches_the_browser(candidate, expected):
    assert hf_cloud_link.safe_manage_url(candidate, CLOUD) == expected


@pytest.mark.asyncio
async def test_an_unsafe_page_address_from_the_cloud_is_replaced():
    result = await ask(Cloud(body=cloud_answer(manage_url="javascript:alert(1)")))
    assert result["manage_url"] == f"{CLOUD}/my-ai"
    assert result["cloud_host"] == "cloud.example.test"


# ── The route ────────────────────────────────────────────────────────


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(rts, "_STORE_FILE", tmp_path / "runtime_settings.json")
    monkeypatch.setattr(rts, "_cache", None)
    monkeypatch.setattr(security.settings, "API_KEYS", ADMIN_KEY)
    monkeypatch.setattr(security.settings, "DATA_DIR", tmp_path, raising=False)
    # No saved pairing unless a test writes one.
    monkeypatch.setenv("OLLABRIDGE_HOME", str(tmp_path))
    security.set_pairing_manager(None)
    yield tmp_path
    security.set_pairing_manager(None)
    monkeypatch.setattr(rts, "_cache", None)


def _app() -> FastAPI:
    from ollabridge.api.cloud_routes import router as cloud_router

    app = FastAPI()
    app.include_router(cloud_router)
    return app


def _route_cloud(monkeypatch, cloud: Cloud) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(
        hf_cloud_link.httpx,
        "AsyncClient",
        lambda *a, **k: real(*a, **{**k, "transport": cloud.transport}),
    )


class _Bridge:
    def __init__(self, creds):
        self._creds = creds


def test_the_route_needs_admin_credentials(isolated):
    client = TestClient(_app())
    assert client.get("/admin/cloud/huggingface").status_code == 401
    assert client.get(
        "/admin/cloud/huggingface", headers={"X-API-Key": "wrong"}
    ).status_code in (401, 403)


def test_the_route_reports_not_paired_without_calling_anyone(isolated, monkeypatch):
    cloud = Cloud()
    _route_cloud(monkeypatch, cloud)
    resp = TestClient(_app()).get(
        "/admin/cloud/huggingface", headers={"X-API-Key": ADMIN_KEY}
    )
    assert resp.status_code == 200
    assert resp.json()["reason"] == "not_paired"
    assert resp.json()["paired"] is False
    assert cloud.requests == []


def test_the_route_uses_the_running_bridge_credentials(isolated, monkeypatch):
    cloud = Cloud(body=cloud_answer(connected=True, connection={"state": "active"}))
    _route_cloud(monkeypatch, cloud)
    app = _app()
    app.state.cloud_bridge = _Bridge(
        CloudDeviceCredentials(CLOUD, "dev-1", DEVICE_TOKEN)
    )

    resp = TestClient(app).get(
        "/admin/cloud/huggingface", headers={"X-API-Key": ADMIN_KEY}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["connected"] is True and body["state"] == "active"
    assert body["manage_url"] == f"{CLOUD}/my-ai"
    assert cloud.requests[0].headers["Authorization"] == f"Bearer {DEVICE_TOKEN}"
    # The device token is used to ask; it is not handed to the browser.
    assert DEVICE_TOKEN not in resp.text


def test_the_route_falls_back_to_saved_pairing_when_the_bridge_is_idle(
    isolated, monkeypatch
):
    device_config.save_cloud_device_credentials(
        CloudDeviceCredentials(CLOUD, "dev-1", DEVICE_TOKEN),
        isolated / "cloud_device.json",
    )
    cloud = Cloud()
    _route_cloud(monkeypatch, cloud)
    app = _app()
    app.state.cloud_bridge = _Bridge(None)

    resp = TestClient(app).get(
        "/admin/cloud/huggingface", headers={"X-API-Key": ADMIN_KEY}
    )
    assert resp.status_code == 200
    assert resp.json()["reason"] == "ok"
    assert resp.json()["can_link"] is True
    assert len(cloud.requests) == 1


def test_the_route_answers_200_when_the_cloud_is_down(isolated, monkeypatch):
    _route_cloud(monkeypatch, Cloud(error=httpx.ConnectError("down")))
    app = _app()
    app.state.cloud_bridge = _Bridge(
        CloudDeviceCredentials(CLOUD, "dev-1", DEVICE_TOKEN)
    )
    resp = TestClient(app).get(
        "/admin/cloud/huggingface", headers={"X-API-Key": ADMIN_KEY}
    )
    assert resp.status_code == 200
    assert resp.json()["reason"] == "unreachable"
