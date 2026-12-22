"""Is this account's Hugging Face also connected on OllaBridge Cloud?

The gateway keeps its own Hugging Face key on this PC (``secret_store``).
OllaBridge Cloud can hold a *separate* Hugging Face connection for the same
account, which the user creates in the Cloud's browser page by signing in to
Hugging Face there. This module only asks the Cloud whether that connection
exists, so the UI can offer "Also connect on Cloud" and open that page.

What is NEVER sent:
  - The Hugging Face key stored here, or any other secret.
  - Anything about the local key at all: the request has no body.

The only credential used is the ``device_token`` this gateway already holds
from pairing, sent to the paired Cloud and nowhere else (redirects are not
followed). The Cloud answers with booleans and a state; it does not return
the Hugging Face username or token to a device.

Cloud endpoint: ``GET /account/hf/status`` (OllaBridge Cloud,
docs/HF_ACCOUNT_LINKING.md). A Cloud that does not have the feature, or has
it switched off, answers 404; that is reported as "not offered", not as an
error.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

STATUS_PATH = "/account/hf/status"
MANAGE_PATH = "/my-ai"

_STATES = frozenset({"active", "expired", "reconnect_required"})
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _result(reason: str, *, paired: bool, **fields: Any) -> dict[str, Any]:
    """One fixed shape for every answer, so the UI never branches on a
    missing key."""
    out: dict[str, Any] = {
        "paired": paired,
        "offered": False,
        "reason": reason,
        "can_link": False,
        "connected": False,
        "state": None,
        "personal_chat_enabled": False,
        "manage_url": None,
        "cloud_host": None,
    }
    out.update(fields)
    return out


def not_paired() -> dict[str, Any]:
    return _result("not_paired", paired=False)


def http_base(cloud_url: str) -> str:
    """``scheme://host[:port]`` of the paired Cloud for HTTP calls.

    The saved URL may be an http(s) base or the relay's own address
    (``wss://host/relay/connect``); either way only the origin is kept.
    Returns ``""`` when the value is not a usable URL.
    """
    raw = (cloud_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    scheme = {"wss": "https", "ws": "http"}.get(
        parts.scheme.lower(), parts.scheme.lower()
    )
    if (
        scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        return ""
    return f"{scheme}://{parts.netloc}"


def safe_manage_url(candidate: Any, cloud_base: str) -> str:
    """The page to open in the user's browser.

    The Cloud names its own page (its public host can differ from the API
    host this gateway is paired with). The value is used only if it is an
    https URL (http for loopback), carries no credentials, and points at the
    Cloud's link page; its query and fragment are dropped. Anything else
    falls back to the paired Cloud's own page.
    """
    fallback = cloud_base.rstrip("/") + MANAGE_PATH
    if not isinstance(candidate, str) or not candidate:
        return fallback
    try:
        parts = urlsplit(candidate.strip())
    except ValueError:
        return fallback
    host = (parts.hostname or "").lower()
    secure = parts.scheme == "https" or (parts.scheme == "http" and host in _LOOPBACK)
    if not secure or not host or parts.username or parts.password:
        return fallback
    if parts.path.rstrip("/") != MANAGE_PATH:
        return fallback
    return f"{parts.scheme}://{parts.netloc}{MANAGE_PATH}"


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


async def fetch_status(
    *,
    cloud_url: str,
    device_token: str,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Ask the paired Cloud. Never raises: every failure is a ``reason``.

    Only known fields of known types are copied from the Cloud's answer;
    nothing else it sends reaches the UI.
    """
    base = http_base(cloud_url)
    if not base or not device_token:
        return not_paired()

    try:
        async with httpx.AsyncClient(
            timeout=timeout, transport=transport, follow_redirects=False
        ) as client:
            response = await client.get(
                base + STATUS_PATH,
                headers={
                    "Authorization": f"Bearer {device_token}",
                    "Accept": "application/json",
                },
            )
    except httpx.HTTPError as exc:
        # The exception text can quote the URL; the token is in a header and
        # is never part of it.
        logger.info("cloud Hugging Face status unreachable (%s)", type(exc).__name__)
        return _result("unreachable", paired=True)

    if response.status_code == 404:
        # An older Cloud, the feature switched off, or this account is not
        # offered it. Nothing to show.
        return _result("not_offered", paired=True)
    if response.status_code in (401, 403):
        return _result("token_rejected", paired=True)
    if response.status_code != 200:
        return _result("unreachable", paired=True)

    try:
        body = response.json()
    except ValueError:
        return _result("unexpected", paired=True)
    if not isinstance(body, dict):
        return _result("unexpected", paired=True)

    connection = (
        body.get("connection") if isinstance(body.get("connection"), dict) else {}
    )
    state = connection.get("state")
    connected = body.get("connected") is True
    manage_url = safe_manage_url(body.get("manage_url"), base)
    return _result(
        "ok",
        paired=True,
        offered=True,
        can_link=body.get("can_link") is True,
        connected=connected,
        state=state if connected and state in _STATES else None,
        personal_chat_enabled=body.get("personal_chat_enabled") is True,
        manage_url=manage_url,
        cloud_host=_host(manage_url),
    )


__all__ = [
    "MANAGE_PATH",
    "STATUS_PATH",
    "fetch_status",
    "http_base",
    "not_paired",
    "safe_manage_url",
]
