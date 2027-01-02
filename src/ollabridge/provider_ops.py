"""Provider credential operations shared by the CLI and doctor.

All functions redact secrets in their return values and never log keys.
"""

from __future__ import annotations

import datetime as dt

import httpx

from ollabridge.addons.providers.errors import upstream_reason
from ollabridge.core.redact import redact_text
from ollabridge.providers_meta import (
    PROVIDER_CATALOG,
    ProviderRecord,
    env_key_for,
    get_record,
    load_providers,
    missing_extras,
    request_headers,
    secret_key_for,
    upsert_record,
)

IAM_TOKEN_URL = "https://iam.cloud.ibm.com/identity/token"
IAM_GRANT_TYPE = "urn:ibm:params:oauth:grant-type:apikey"


def _store():
    from ollabridge.addons.providers.secret_store import SecretStore

    return SecretStore()


def _watsonx_iam_token(api_key: str, *, timeout: float = 10.0) -> str:
    """Exchange an IBM Cloud API key for a short-lived IAM access token.

    watsonx.ai authenticates with the IAM token, never with the raw API
    key, so a credential check has to make this call first.
    """
    resp = httpx.post(
        IAM_TOKEN_URL,
        data={"grant_type": IAM_GRANT_TYPE, "apikey": api_key},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def get_secret(name: str, store=None) -> str | None:
    """Resolve a provider key: encrypted store first, env var fallback."""
    s = store if store is not None else _store()
    return s.get(secret_key_for(name)) or env_key_for(name)


def set_secret(name: str, value: str, store=None) -> None:
    s = store if store is not None else _store()
    s.set(secret_key_for(name), value)


def delete_secret(name: str, store=None) -> bool:
    s = store if store is not None else _store()
    return s.delete(secret_key_for(name))


def rotate_secret(name: str, new_value: str, store=None) -> ProviderRecord:
    """Replace the stored key and stamp the rotation time in providers.yaml."""
    set_secret(name, new_value, store=store)
    rec = get_record(name) or ProviderRecord(
        name=name, kind=name if name in PROVIDER_CATALOG else "custom"
    )
    rec.rotated_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    upsert_record(rec)
    return rec


def _record_outcome(
    rec: ProviderRecord | None, outcome: tuple[bool, str]
) -> tuple[bool, str]:
    """Stamp a probe verdict on the source so the UI reflects it, then return it."""
    if rec:
        rec.last_test_ok = outcome[0]
        rec.last_test_at = dt.datetime.now(dt.timezone.utc).isoformat(
            timespec="seconds"
        )
        upsert_record(rec)
    return outcome


def test_provider(name: str, *, store=None, timeout: float = 10.0) -> tuple[bool, str]:
    """Lightweight credential/health check. Never sends prompt content.

    Uses the provider's model-listing endpoint, which validates both
    reachability and the API key without incurring token costs.
    """
    rec = get_record(name)
    kind = rec.kind if rec and rec.kind else name
    spec = PROVIDER_CATALOG.get(kind)
    if spec is None:
        return False, f"unknown provider kind {kind!r}"

    key = get_secret(name, store=store)
    if not key:
        return False, "no API key configured (provider key missing)"

    base = (rec.base_url if rec and rec.base_url else spec.base_url).rstrip("/")
    if not base:
        return False, "no base_url configured for this provider"

    if kind == "anthropic":
        url = f"{base}/models"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif kind == "watsonx":
        # watsonx does not accept the IBM Cloud API key as a bearer token —
        # it must first be exchanged for a short-lived IAM access token.
        # A rejection here is a credential verdict like any other, so it is
        # recorded on the source rather than returned unstamped: otherwise
        # the UI keeps showing the last (stale) status for a bad key.
        try:
            key = _watsonx_iam_token(key, timeout=timeout)
        except httpx.TimeoutException:
            return _record_outcome(
                rec, (False, f"timeout after {timeout}s reaching {IAM_TOKEN_URL}")
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = (
                f"IBM Cloud API key rejected by IAM (HTTP {status})"
                if status in (400, 401, 403)
                else f"IAM token exchange failed (HTTP {status})"
            )
            return _record_outcome(rec, (False, detail))
        except httpx.HTTPError as exc:
            return _record_outcome(
                rec, (False, redact_text(f"{type(exc).__name__}: {exc}"))
            )
        url = f"{base}{spec.models_path}"
        headers = {"Authorization": f"Bearer {key}"}
    else:
        url = f"{base}{spec.models_path}"
        # Same request the adapter sends: a provider that wants identity
        # headers may refuse a probe without them.
        try:
            extra = request_headers(rec) if rec else {}
        except ValueError:
            extra = {}
        headers = {**extra, "Authorization": f"Bearer {key}"}

    # An unreachable provider is a verdict like any other: stamp it, or the
    # card keeps saying "Connected" from whatever the last answer was.
    try:
        r = httpx.get(url, headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return _record_outcome(
            rec, (False, f"timeout after {timeout}s reaching {base}")
        )
    except httpx.HTTPError as exc:
        return _record_outcome(
            rec, (False, redact_text(f"{type(exc).__name__}: {exc}"))
        )

    outcome: tuple[bool, str]
    if r.status_code == 200:
        # A valid key is not a usable source when the provider also needs
        # config the user has not supplied (watsonx without a project id
        # authenticates fine, then fails on every chat request).
        missing = missing_extras(rec) if rec else []
        if missing:
            outcome = False, (
                f"key valid and {base} reachable, but not configured: "
                f"{', '.join(missing)} is not set"
            )
        else:
            outcome = True, f"key valid, {base} reachable"
    elif r.status_code in (401, 403):
        # The provider's own words tell a revoked key from a mistyped one.
        reason = upstream_reason(redact_text(r.text.replace(key, "(redacted)")))
        outcome = False, f"key rejected (HTTP {r.status_code})" + (
            f": {reason}" if reason else ""
        )
    elif r.status_code == 429:
        outcome = False, "rate limited / quota exhausted (HTTP 429)"
    elif r.status_code == 402:
        outcome = False, "quota or billing failure (HTTP 402)"
    else:
        outcome = False, redact_text(f"HTTP {r.status_code}: {r.text[:120]}")

    return _record_outcome(rec, outcome)


def export_redacted(store=None) -> dict:
    """Safe export of provider configuration — keys are redacted hints only."""
    from ollabridge.core.redact import redact_secret

    out = []
    for rec in load_providers():
        key = get_secret(rec.name, store=store)
        out.append(
            {
                **rec.model_dump(),
                "key": redact_secret(key) if key else "(not set)",
                "key_configured": bool(key),
            }
        )
    return {"providers": out, "note": "keys are redacted; full keys are never exported"}
