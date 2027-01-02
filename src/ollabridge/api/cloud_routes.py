"""
/admin/cloud/* API routes — manage the OllaBridge Cloud relay connection.

These endpoints let the frontend UI:
  - View cloud connection status
  - Start TV-style pairing with OllaBridge Cloud
  - Poll pairing progress
  - Connect / disconnect the relay bridge
  - Unlink (delete saved credentials)
  - See whether Hugging Face is also connected on the Cloud (no secrets)
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

log = logging.getLogger("ollabridge.cloud")

from ollabridge.core.security import require_admin

# Every route here changes or reveals the cloud link: admin credentials only.
router = APIRouter(
    prefix="/admin/cloud", tags=["cloud"], dependencies=[Depends(require_admin)]
)


# ── Request / Response Models ────────────────────────────────────────


class CloudPairStartRequest(BaseModel):
    cloud_url: str


class CloudConnectRequest(BaseModel):
    cloud_url: str
    device_token: str
    device_id: str = ""


# ── Helpers ──────────────────────────────────────────────────────────


def _get_bridge(request: Request):
    mgr = getattr(request.app.state, "cloud_bridge", None)
    if mgr is None:
        raise HTTPException(503, "Cloud bridge manager not initialized")
    return mgr


# ── Endpoints ────────────────────────────────────────────────────────


@router.get("/status")
async def cloud_status(request: Request):
    """Current cloud relay connection status."""
    mgr = _get_bridge(request)
    return mgr.status.to_dict()


@router.post("/pair/start")
async def cloud_pair_start(request: Request, body: CloudPairStartRequest):
    """Start TV-style device pairing with OllaBridge Cloud."""
    mgr = _get_bridge(request)
    try:
        result = await mgr.start_pairing(body.cloud_url)
        return {
            "ok": True,
            "user_code": result.user_code,
            "verification_url": result.verification_url,
            "expires_in": result.expires_in,
        }
    except (
        httpx.HTTPError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
    ) as exc:
        raise HTTPException(502, f"Failed to start pairing: {exc}")


@router.post("/pair/poll")
async def cloud_pair_poll(request: Request):
    """Poll pairing status — returns approved + auto-connects on success."""
    mgr = _get_bridge(request)
    try:
        result = await mgr.poll_pairing()
        resp = {"status": result.status}
        if result.approved:
            resp["device_id"] = result.approved.device_id
        return resp
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except (httpx.HTTPError, OSError, RuntimeError, KeyError, TypeError) as exc:
        raise HTTPException(502, f"Poll failed: {exc}")


@router.post("/connect")
async def cloud_connect(request: Request, body: CloudConnectRequest):
    """Manually connect to OllaBridge Cloud with existing credentials."""
    mgr = _get_bridge(request)
    try:
        await mgr.connect(body.cloud_url, body.device_token, body.device_id)
        return {"ok": True, "state": mgr.status.state.value}
    except (
        httpx.HTTPError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
    ) as exc:
        raise HTTPException(502, f"Connection failed: {exc}")


@router.post("/disconnect")
async def cloud_disconnect(request: Request):
    """Disconnect from OllaBridge Cloud (keeps saved credentials)."""
    mgr = _get_bridge(request)
    await mgr.disconnect()
    return {"ok": True, "state": "disconnected"}


@router.post("/unlink")
async def cloud_unlink(request: Request):
    """Disconnect and delete saved credentials."""
    mgr = _get_bridge(request)
    await mgr.unlink()
    return {"ok": True, "state": "disconnected", "credentials_deleted": True}


@router.get("/huggingface")
async def cloud_huggingface_status(request: Request):
    """Is this account's Hugging Face also connected on OllaBridge Cloud?

    Read-only, and it sends nothing about the key stored on this PC: the
    gateway asks the paired Cloud with the device token it already holds.
    The answer drives the "Also connect on Cloud" button, which opens the
    Cloud's own page in the browser; the Cloud gets its own Hugging Face
    sign-in there and the local key is never uploaded.

    Always answers 200 with a ``reason``: not paired, not offered by this
    Cloud, or unreachable are states to show (or hide), not errors.
    """
    from ollabridge.cloud import hf_cloud_link
    from ollabridge.cloud.device_config import load_cloud_device_credentials

    mgr = getattr(request.app.state, "cloud_bridge", None)
    creds = getattr(mgr, "_creds", None) or load_cloud_device_credentials()
    if creds is None:
        return hf_cloud_link.not_paired()
    return await hf_cloud_link.fetch_status(
        cloud_url=creds.cloud_url,
        device_token=creds.device_token,
    )
