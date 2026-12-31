"""Explicit inference profiles. No discovery, provider probing or gateway defaults."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from time import monotonic
from typing import Any
from uuid import uuid4

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from .engine import find_policy
from .models import Policy


class Backend(BaseModel):
    """Trusted server inventory, independent of user input and provider aliases."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    models: tuple[str, ...]
    url: str
    device_tags: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    cost_per_1k: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_origin(self):
        url = httpx.URL(self.url)
        if not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("invalid backend URL")
        if self.provider == "local":
            if url.host not in ("127.0.0.1", "::1") or url.scheme not in (
                "http",
                "https",
            ):
                raise ValueError("local backend requires a literal loopback address")
        elif url.scheme != "https":
            raise ValueError("hosted backend requires TLS")
        return self


class Binding(BaseModel):
    """Construct only from the caller's approved grant and a trusted inventory."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    profile: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,96}$")
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    attempt_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    model: str = Field(pattern=r"^[a-zA-Z0-9._:/+-]{1,192}$")
    local_only: StrictBool = True
    permitted_providers: tuple[str, ...]
    remaining_tokens: StrictInt = Field(gt=0, le=1_000_000)
    timeout_ms: StrictInt = Field(gt=0, le=300_000)
    streaming: StrictBool = False
    inventory: tuple[Backend, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def unique(self):
        if len({b.provider for b in self.inventory}) != len(self.inventory):
            raise ValueError("duplicate backend")
        return self


class Unavailable(RuntimeError):
    """Generic on purpose. Never embed a prompt, provider body or upstream exception."""


def eligible(binding: Binding, policy: Policy) -> list[Backend]:
    if binding.profile not in (policy.name, policy.match.alias, policy.match.model):
        return []
    # This pilot has no workspace or data-class attestor. Do not ignore a scoped policy.
    if policy.data_classification or any(policy.scope.model_dump().values()):
        return []
    route = policy.route
    result = []
    inventory = {b.provider: b for b in binding.inventory}
    required = {k for k, v in route.require.model_dump().items() if v}
    if binding.streaming:
        required.add("streaming")
    for pref in route.prefer:
        name = "local" if pref.is_local else pref.provider.lower()
        if binding.local_only and name != "local":
            continue
        if name not in binding.permitted_providers:
            continue
        backend = inventory.get(name)
        if not backend or backend in result or not required.issubset(backend.features):
            continue
        if binding.model not in backend.models or (
            pref.model and pref.model != binding.model
        ):
            continue
        if pref.device_tag and pref.device_tag not in backend.device_tags:
            continue
        kind = "local_device" if name == "local" else "external_provider"
        selector = {"target_type": kind, "provider": name}
        if any(f.matches(**selector) for f in route.deny):
            continue
        if route.allow and not any(f.matches(**selector) for f in route.allow):
            continue
        ceiling = route.max_cost_usd_per_1k_tokens
        if (
            ceiling is not None
            and name != "local"
            and (backend.cost_per_1k is None or backend.cost_per_1k > ceiling)
        ):
            continue
        result.append(backend)
        if not route.fallback:
            break
    return result


class BoundChat:
    """One execution per instance. Fallback only on a connection failure before send."""

    def __init__(
        self,
        binding: Binding,
        *,
        policies: list[Policy] | None = None,
        credential: Callable[[str], str | None] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.binding = binding
        policy = find_policy(binding.profile, policies)
        self.backends = tuple(eligible(binding, policy)) if policy else ()
        self.timeout_ms = binding.timeout_ms
        if policy and policy.route.max_latency_ms is not None:
            self.timeout_ms = min(self.timeout_ms, policy.route.max_latency_ms)
        self.credential = credential
        self.transport = transport
        self.receipts: list[dict[str, Any]] = []
        self.started = False

    def explain(self) -> dict:
        return {
            "profile": self.binding.profile,
            "model": self.binding.model,
            "local_only": self.binding.local_only,
            "timeout_ms": self.timeout_ms,
            "remaining_tokens": self.binding.remaining_tokens,
            "eligible": [b.provider for b in self.backends],
        }

    async def chat(self, messages: list[dict]) -> dict:
        if self.binding.streaming:
            raise Unavailable("stream required")
        async with aclosing(self._run(messages)) as results:
            return await anext(results)

    def stream(self, messages: list[dict]) -> AsyncIterator[dict]:
        if not self.binding.streaming:
            raise Unavailable("stream not approved")
        return self._run(messages)

    async def _run(self, messages):
        if self.started:
            raise Unavailable("request already attempted")
        self.started = True
        binding = self.binding
        deadline = monotonic() + self.timeout_ms / 1000
        body = {
            "messages": messages,
            "model": binding.model,
            "max_tokens": binding.remaining_tokens,
            "stream": binding.streaming,
        }
        for index, backend in enumerate(self.backends):
            if monotonic() >= deadline:
                break
            attempt = binding.attempt_id if not index else uuid4().hex
            receipt = {
                "request_id": binding.request_id,
                "attempt_id": attempt,
                "profile": binding.profile,
                "provider": backend.provider,
                "local": backend.provider == "local",
                "requested_model": binding.model,
                "model": None,
                "completion_tokens": None,
                "reason": "started",
            }
            headers = {"X-Request-Id": binding.request_id, "X-Attempt-Id": attempt}
            if self.credential:
                try:
                    token = self.credential(backend.provider)
                except Exception:  # noqa: BLE001 - hide secrets
                    raise Unavailable("credential unavailable") from None
                if token:
                    headers["Authorization"] = "Bearer " + token
            self.receipts.append(receipt)
            emitted = False
            try:
                async with httpx.AsyncClient(
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=False,
                    # Keep HTTPX's per-operation timeouts inside the same
                    # deadline as wait_for, including on an approved retry.
                    timeout=max(0.0, deadline - monotonic()),
                ) as client:
                    request = client.build_request(
                        "POST", backend.url, headers=headers, json=body
                    )
                    try:
                        response = await asyncio.wait_for(
                            client.send(request, stream=True), deadline - monotonic()
                        )
                    except (httpx.ConnectError, httpx.ConnectTimeout):
                        receipt["reason"] = "connect_failed"
                        continue
                    try:
                        if response.status_code != 200:
                            raise Unavailable("upstream rejected")
                        if not binding.streaming:
                            raw = await asyncio.wait_for(
                                response.aread(), deadline - monotonic()
                            )
                            data = json.loads(raw)
                            _observe(data, receipt, binding)
                            if not data.get("choices"):
                                raise Unavailable("empty response")
                            receipt["reason"] = "completed"
                            yield data
                            return
                        lines = response.aiter_lines()
                        finished = False
                        while True:
                            line = await asyncio.wait_for(
                                anext(lines), deadline - monotonic()
                            )
                            if not line or line.startswith(":"):
                                continue
                            if not line.startswith("data:"):
                                raise Unavailable("unsupported event")
                            payload = line[5:].strip()
                            if payload == "[DONE]":
                                if not emitted or not finished:
                                    raise Unavailable("incomplete stream")
                                receipt["reason"] = "completed"
                                return
                            data = json.loads(payload)
                            _observe(data, receipt, binding)
                            finished |= any(
                                c.get("finish_reason") is not None
                                for c in data.get("choices", [])
                            )
                            emitted = True
                            yield data
                    finally:
                        await response.aclose()
            except (asyncio.CancelledError, GeneratorExit):
                if receipt["reason"] != "completed":
                    receipt["reason"] = "cancelled"
                raise
            except Exception:  # noqa: BLE001 - response text and errors are private
                receipt["reason"] = "interrupted" if emitted else "unavailable"
                raise Unavailable(receipt["reason"]) from None
        raise Unavailable("no eligible backend available")


def _observe(data, receipt, binding):
    if (
        not isinstance(data, dict)
        or data.get("model") != binding.model
        or "error" in data
    ):
        raise Unavailable("unconfirmed model")
    receipt["model"] = binding.model
    count = (data.get("usage") or {}).get("completion_tokens")
    if count is not None:
        if type(count) is not int or count < 0:
            raise Unavailable("invalid usage")
        receipt["completion_tokens"] = count
        if count > binding.remaining_tokens:
            raise Unavailable("output limit exceeded")
