"""
Local runtime client.

Wraps the Ollama HTTP API the catalog cares about:

- ``GET  /api/tags``   — installed model list (catalog discovery)
- ``POST /api/show``   — per-model details (template, parameters, families)
- ``POST /api/chat``   — 1-token probe used by the per-model health check
- ``POST /api/pull``   — streaming model download (admin "Pull Model")

The client is intentionally narrow: it only owns the runtime conversation,
not the orchestration logic. Caller code (parser, sync, health) consumes
the structured returns.

Future runtimes (llama.cpp, vLLM) should expose the same shape so the rest
of the addon doesn't have to grow conditional branches.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ollabridge.core.reachability import OLLAMA as _ollama_reachability

logger = logging.getLogger(__name__)


class LocalRuntimeUnreachable(RuntimeError):
    """The runtime did not answer ``/api/tags``, so nothing is known about its
    models. Deliberately distinct from an empty listing: a sync that mistook
    downtime for "zero models" would mark every catalog row as removed."""

    def __init__(self, base_url: str, cause: Exception) -> None:
        self.base_url = base_url
        self.cause = cause
        super().__init__(f"{base_url}: {type(cause).__name__}: {cause}")


class LocalRuntimeClient:
    """Async client for an Ollama-style local runtime."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        *,
        timeout: float = 30.0,
        pull_timeout: float = 60 * 60,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.pull_timeout = pull_timeout

    # ── HTTP helper ─────────────────────────────────────────

    def _http(self, *, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout if timeout is not None else self.timeout,
            headers={"Accept": "application/json"},
        )

    # ── Discovery ───────────────────────────────────────────

    async def list_tags(self) -> list[dict[str, Any]]:
        """Return the raw entries from ``/api/tags`` (``models`` array).

        Raises :class:`LocalRuntimeUnreachable` when the runtime does not
        answer. The outage itself is logged once by the shared reachability
        monitor, not on every call.
        """
        try:
            async with self._http() as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            _ollama_reachability.failure(self.base_url, exc)
            raise LocalRuntimeUnreachable(self.base_url, exc) from exc
        _ollama_reachability.success(self.base_url)

        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return []
        return models

    async def show(self, model: str) -> dict[str, Any]:
        """Fetch ``/api/show`` details for one model. Empty dict on failure."""
        try:
            async with self._http() as client:
                resp = await client.post("/api/show", json={"name": model})
                resp.raise_for_status()
                data = resp.json()
                return data if isinstance(data, dict) else {}
        except httpx.HTTPError as exc:
            logger.debug("local runtime /api/show(%s) failed: %s", model, exc)
            return {}

    async def ping(self) -> bool:
        """Cheapest reachability check — used by node health card."""
        try:
            async with self._http(timeout=5.0) as client:
                resp = await client.get("/api/tags")
                if resp.status_code < 500:
                    _ollama_reachability.success(self.base_url)
                    return True
                _ollama_reachability.failure(self.base_url, f"HTTP {resp.status_code}")
                return False
        except httpx.HTTPError as exc:
            _ollama_reachability.failure(self.base_url, exc)
            return False

    # ── Health probe (1-token chat) ─────────────────────────

    async def probe_chat(self, model: str) -> tuple[bool, str | None, float | None]:
        """
        Tiny ``/api/chat`` call with a single-token cap.

        Returns ``(ok, error, latency_ms)``.
        """
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "options": {"num_predict": 1},
        }
        started = time.monotonic()
        try:
            async with self._http(timeout=15.0) as client:
                resp = await client.post("/api/chat", json=payload)
        except httpx.HTTPError as exc:
            return False, exc.__class__.__name__, None
        latency_ms = (time.monotonic() - started) * 1000.0

        if resp.status_code >= 400:
            return False, f"http_{resp.status_code}", latency_ms
        return True, None, latency_ms

    # ── Pull (streaming) ────────────────────────────────────

    async def pull_stream(self, model: str) -> AsyncIterator[dict[str, Any]]:
        """
        Stream progress events from ``POST /api/pull``.

        Each yielded dict looks like::

            {"status": "downloading", "completed": 1234, "total": 5678}

        and the stream terminates with ``{"status": "success"}``. Errors
        are forwarded as ``{"status": "error", "error": "..."}``.
        """
        url = "/api/pull"
        body = {"name": model, "stream": True}
        try:
            async with (
                self._http(timeout=self.pull_timeout) as client,
                client.stream("POST", url, json=body) as resp,
            ):
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
        except httpx.HTTPError as exc:
            yield {"status": "error", "error": str(exc)}

    # ── Variant: an installed model under a new name, with fixed parameters ──

    async def create_variant(
        self, name: str, source: str, parameters: dict[str, Any]
    ) -> tuple[bool, str | None]:
        """``ollama create <name>`` from an installed model with parameters set,
        e.g. the same weights with an 8K context window. No download: the new
        name shares the source's files. Returns ``(ok, error)``.
        """
        body = {
            "model": name,
            "from": source,
            "parameters": parameters,
            "stream": False,
        }
        try:
            async with self._http(timeout=120.0) as client:
                resp = await client.post("/api/create", json=body)
        except httpx.HTTPError as exc:
            return False, f"{exc.__class__.__name__}: {exc}"
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("error")
            except ValueError:
                detail = None
            return False, str(detail or f"http_{resp.status_code}")
        return True, None

    # ── Optional: delete (admin "Remove Local Model") ───────

    async def delete(self, model: str) -> bool:
        """Run ``ollama rm <model>`` via the HTTP API. Returns success bool."""
        try:
            async with self._http(timeout=30.0) as client:
                resp = await client.request(
                    "DELETE", "/api/delete", json={"name": model}
                )
                return resp.status_code < 400
        except httpx.HTTPError as exc:
            logger.warning("local runtime /api/delete(%s) failed: %s", model, exc)
            return False
