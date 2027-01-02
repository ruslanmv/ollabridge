from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


class LocalRuntime:
    """Minimal adapter around an Ollama-like HTTP runtime."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._client = httpx.AsyncClient(timeout=120)

    async def chat_message(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return Ollama's full assistant message, including any tool_calls. ``options`` are
        Ollama's (``num_predict`` is the output cap); sent only when given."""
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if tools:
            body["tools"] = tools
        if options:
            body["options"] = options
        r = await self._client.post(_join(self.base_url, "/api/chat"), json=body)
        r.raise_for_status()
        data = r.json()
        return data.get("message", {}) or {}

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, Any] | None = None,
    ) -> str:
        """Text-only chat. Return type unchanged for callers; ``options`` optional."""
        message = await self.chat_message(
            model=model, messages=messages, options=options
        )
        return message.get("content", "") or ""

    async def chat_stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        """
        Stream chat tokens/chunks from Ollama.

        Ollama's /api/chat streaming responds with JSON objects separated by newlines.
        Each object often contains:
          - message.content: partial content
          - done: true when complete
        """
        url = _join(self.base_url, "/api/chat")
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": True}
        if options:
            body["options"] = options
        async with self._client.stream(
            "POST",
            url,
            json=body,
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if obj.get("done") is True:
                    break
                chunk = (obj.get("message") or {}).get("content") or ""
                if chunk:
                    yield str(chunk)

    async def embeddings(self, *, model: str, text: str) -> list[float]:
        r = await self._client.post(
            _join(self.base_url, "/api/embeddings"),
            json={"model": model, "prompt": text},
        )
        r.raise_for_status()
        data = r.json()
        return data.get("embedding", [])

    async def list_models(self) -> list[str]:
        try:
            r = await self._client.get(_join(self.base_url, "/api/tags"))
            r.raise_for_status()
            data = r.json()
            out: list[str] = []
            for m in data.get("models", []) or []:
                name = m.get("name")
                if name:
                    out.append(name)
            return out
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RuntimeError,
        ):
            return []
