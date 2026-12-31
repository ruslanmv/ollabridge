from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starlette.requests import ClientDisconnect

from ollabridge.addons.providers.errors import ProviderError

if TYPE_CHECKING:
    from ollabridge.connectors.memory_bridge import MemoryBridge

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, model_validator

from ollabridge.api.relay import RelayHub, build_relay_router
from ollabridge.api.state import build_state
from ollabridge.core import message_content
from ollabridge.core import runtime_settings as rts
from ollabridge.core.connectivity import NETWORK as network_state
from ollabridge.core.enrollment import create_join_token
from ollabridge.core.logsetup import (
    ensure_logging_configured,
    format_duration,
    is_child_process,
    log_context,
    log_session_header,
)
from ollabridge.core.logsetup.request_facts import note as note_request
from ollabridge.core.reachability import OLLAMA as ollama_reachability
from ollabridge.core.registry import RuntimeNodeState
from ollabridge.core.security import (
    is_admin_principal,
    require_api_key,
    set_pairing_manager,
)
from ollabridge.core.settings import settings
from ollabridge.db.database import init_db, session
from ollabridge.db.models import RequestLog

log = logging.getLogger("ollabridge")


def _log_request(
    request: Request, *, model: str | None, latency_ms: int, ok: bool
) -> None:
    """Persist one ``RequestLog`` row. Best-effort: telemetry must never fail
    the request it describes. A broken database (schema drift, a read-only
    file, a library that rejects the timestamp) is logged and otherwise
    ignored, so a successful upstream answer still reaches the client and a
    real upstream error is not masked by a second, unrelated exception."""
    try:
        with session() as s:
            s.add(
                RequestLog(
                    path=str(request.url.path),
                    model=model,
                    latency_ms=latency_ms,
                    ok=ok,
                    client=request.client.host if request.client else None,
                )
            )
            s.commit()
    except Exception as exc:  # noqa: BLE001 - telemetry is best-effort
        log.warning("request log write failed (%s): %s", type(exc).__name__, exc)


async def _log_request_async(
    request: Request, *, model: str | None, latency_ms: int, ok: bool
) -> None:
    """``_log_request`` in a worker thread, so the event loop never waits on the database."""
    await asyncio.to_thread(
        _log_request, request, model=model, latency_ms=latency_ms, ok=ok
    )


def _upstream_http_error(exc: Exception) -> HTTPException:
    """The HTTP error a client sees for a failed upstream call.

    An Ollama that could not be reached becomes a 502 whose message names the
    URL that was tried, so a setup where the saved address is wrong (WSL or
    Docker talking to a host Ollama) is diagnosable from the response. Every
    other failure stays a 500 with credential-shaped text redacted, as before.
    """
    from ollabridge.core.redact import redact_text
    from ollabridge.providers.ollama_client import OllamaUnreachable

    # A refusal the route raised on purpose (``501 unsupported_capability`` for tools or
    # images the chosen route cannot carry) is already the answer; wrapping it made every
    # one of them a 500 whose body was the refusal stringified.
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, OllamaUnreachable):
        return HTTPException(
            status_code=502,
            detail={
                "error": {
                    "message": redact_text(str(exc)),
                    "type": "upstream_unreachable",
                    "code": "ollama_unreachable",
                    "base_url": redact_text(exc.base_url),
                }
            },
        )
    return HTTPException(500, redact_text(str(exc)))


#: Error codes for "this machine's network is down", not a provider failure.
_NETWORK_CODES = frozenset({"network_offline", "connection_lost"})


def _error_category(exc: BaseException) -> str:
    """What the request's log line and trace call a failure: the OpenAI-style
    error code when the handler produced one (``network_offline``,
    ``rate_limited``…), else the exception type."""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):
        code = (
            (detail.get("error") or {}).get("code")
            if isinstance(detail.get("error"), dict)
            else None
        )
        if code:
            return str(code)
    return type(exc).__name__


_ROUTE_PREFIX = {
    "local_ollama": "ollama",
    "relay_link": "relay",
    "direct_endpoint": "direct",
    "homepilot": "homepilot",
}


def _route_label(node: Any) -> str:
    """``ollama/local``, ``relay/laptop``…: what served a request, for its log line."""
    connector = str(getattr(node, "connector", "") or "")
    return f"{_ROUTE_PREFIX.get(connector, connector or 'node')}/{getattr(node, 'node_id', '?')}"


class ChatMessage(BaseModel):
    role: str
    # Widened from `str` to accept two more shapes that real OpenAI clients
    # send, both of which used to 422:
    #   - null, on an assistant turn that carries tool_calls
    #   - a list of content parts, e.g. [{"type": "text", "text": "..."}],
    #     which the OpenAI SDK and LangChain emit routinely
    # A plain string is still a plain string, so every previously valid
    # payload remains valid.
    content: str | list[dict[str, Any]] | None = None
    # Tool-calling fields. All optional with defaults, so a message without
    # them behaves exactly as it did before.
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None
    # Ollama's shape for pictures: bare base64 beside the text. OllaBridge Cloud relays
    # requests here in that shape (and Ollama-native clients send it); without the field the
    # images were silently dropped on arrival. Folded into ``content`` below, so every route
    # reads images from one place.
    images: list[str] | None = None

    @model_validator(mode="after")
    def _fold_images(self) -> ChatMessage:
        if self.images:
            self.content = message_content.with_images(self.content, self.images)
            self.images = None
        return self


class ChatReq(BaseModel):
    model: str | None = None
    messages: list[ChatMessage]
    temperature: float | None = None
    max_tokens: int | None = None
    # OpenAI's newer name for the output cap, and the only one LangChain's ChatOpenAI sends
    # (langchain-openai >= 0.3). Without the field it was dropped on arrival, so every cap a
    # LangChain client set was ignored: asked for 20 tokens, a model wrote 300 numbers. Folded
    # into ``max_tokens`` below, so every route reads the cap from one place.
    max_completion_tokens: int | None = None
    # Optional. When absent, the request follows exactly the pre-existing path.
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None
    # OpenAI's ``stream``. It used to be dropped on arrival, so a client that asked for a stream got one
    # plain JSON object back and waited for chunks that never came (Open WebUI's tool loop always streams).
    # The upstream call is unchanged; a streaming caller gets the finished answer as SSE chunks.
    stream: bool | None = None

    @model_validator(mode="after")
    def _fold_max_completion_tokens(self) -> ChatReq:
        # Both sent: the newer field wins, as in OpenAI's API and vLLM.
        if self.max_completion_tokens is not None:
            self.max_tokens = self.max_completion_tokens
        return self


def _ollama_options(req: ChatReq) -> dict[str, Any] | None:
    """Ollama's spelling of the output cap, ``num_predict``; None (nothing sent) when uncapped."""
    return {"num_predict": req.max_tokens} if req.max_tokens is not None else None


def _sse_chunks(result: dict[str, Any]) -> list[str]:
    """A finished chat completion in OpenAI's streaming wire format.

    Three events: the assistant's delta (its content and/or its ``tool_calls``, each with the ``index``
    streaming clients key on), a final delta carrying ``finish_reason``, then ``data: [DONE]``. Extra
    top-level keys of the result (``x_attachments`` and the like) ride on the first chunk.
    """
    choice = (result.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    base = {
        "id": result.get("id", "ollabridge-chat"),
        "object": "chat.completion.chunk",
        "created": result.get("created", int(time.time())),
        "model": result.get("model", ""),
    }
    delta: dict[str, Any] = {"role": "assistant"}
    if message.get("content"):
        delta["content"] = message["content"]
    if message.get("tool_calls"):
        delta["tool_calls"] = [
            {"index": i, **tc} for i, tc in enumerate(message["tool_calls"])
        ]
    first = {
        **base,
        **{k: v for k, v in result.items() if k.startswith("x_")},
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
    }
    last = {
        **base,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": choice.get("finish_reason") or "stop",
            }
        ],
    }
    return [
        f"data: {json.dumps(first, ensure_ascii=False)}\n\n",
        f"data: {json.dumps(last, ensure_ascii=False)}\n\n",
        "data: [DONE]\n\n",
    ]


def _content_to_text(content: str | list[dict[str, Any]] | None) -> str:
    """Reduce any accepted content shape to the plain text Ollama expects.

    A string passes through untouched. A list of content parts is joined on
    its text segments; non-text parts (images and such) are skipped here —
    the routes that can carry images take them from the message itself (see
    ``core/message_content.py``).
    """
    return message_content.text_of(content)


def _message_to_wire(m: ChatMessage) -> dict[str, Any]:
    """Flatten a ChatMessage for an OpenAI-compatible upstream.

    For a message carrying no tool fields and plain string content the result
    is identical to the previous ``{"role": ..., "content": ...}`` flattening,
    so existing traffic is unaffected. A message that carries images keeps
    its content parts, so a vision model upstream actually receives them.
    """
    wire: dict[str, Any] = {
        "role": m.role,
        "content": message_content.openai_content(m.content),
    }
    if m.tool_calls:
        wire["tool_calls"] = m.tool_calls
    if m.tool_call_id:
        wire["tool_call_id"] = m.tool_call_id
    if m.name:
        wire["name"] = m.name
    return wire


def _message_to_ollama(m: ChatMessage) -> dict[str, Any]:
    """Translate an OpenAI chat message to Ollama's native message shape.

    OpenAI serializes function arguments inside an assistant ``tool_calls``
    message as JSON text.  Ollama's ``/api/chat`` endpoint expects the same
    arguments to be an object.  The distinction is invisible on the first
    tool-calling turn, but causes Ollama to reject the second turn of an agent
    loop when the assistant's call is included in the conversation history.

    Call ids are an OpenAI/client concern and are deliberately omitted from
    the native payload.  LangChain still receives them in OllaBridge's OpenAI
    response and uses them to match the local tool result.
    """
    wire: dict[str, Any] = {
        "role": m.role,
        "content": _content_to_text(m.content),
    }
    # Ollama carries images beside the text, as base64, never inside it.
    images = message_content.ollama_images(m.content)
    if images:
        wire["images"] = images
    if m.tool_calls:
        native_calls: list[dict[str, Any]] = []
        for call in m.tool_calls:
            function = call.get("function") or {}
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    decoded = json.loads(arguments)
                except (json.JSONDecodeError, TypeError):
                    decoded = arguments
                arguments = decoded
            native_calls.append(
                {
                    "function": {
                        "name": function.get("name", ""),
                        "arguments": arguments if arguments is not None else {},
                    }
                }
            )
        wire["tool_calls"] = native_calls
    return wire


def _provider_namespaced(model: str, candidates: list) -> bool:
    """``<provider_id>/<model>``: a name that only that provider can serve. Local Ollama has
    no such model, so a failure here must be reported, never retried locally."""
    prefix, sep, _ = model.partition("/")
    if not sep:
        return False
    ids = {str(getattr(c, "provider_id", c)) for c in candidates or []}
    return prefix in ids or prefix.replace("-", "") in {i.replace("-", "") for i in ids}


def _local_ollama_failure(exc: Exception, model: str) -> dict[str, Any] | None:
    """An OpenAI-style error for local Ollama's answer to a tool-bearing request, or ``None``
    when it is not one this code knows (re-raised as before)."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    try:
        body = response.json() if response is not None else {}
        reason = str((body or {}).get("error") or "") if isinstance(body, dict) else ""
    except Exception:  # noqa: BLE001 - a non-JSON body
        reason = (getattr(response, "text", "") or "").strip()
    lowered = reason.lower()
    if status == 400 and ("tool" in lowered or "function" in lowered):
        return {
            "status": 400,
            "error": {
                "message": f"{model} does not support tools on local Ollama ({reason or 'HTTP 400'}).",
                "type": "invalid_request_error",
                "param": "tools",
                "code": "tools_unsupported",
            },
        }
    if status == 404:
        return {
            "status": 404,
            "error": {
                "message": f"{model} is not installed in local Ollama ({reason or 'HTTP 404'}).",
                "type": "invalid_request_error",
                "param": "model",
                "code": "model_not_found",
            },
        }
    if isinstance(status, int) and 400 <= status < 500:
        return {
            "status": status,
            "error": {
                "message": f"Local Ollama rejected the request for {model}: {reason or f'HTTP {status}'}",
                "type": "invalid_request_error",
                "code": "local_bad_request",
            },
        }
    return None


def _upstream_reason(text: str) -> str:
    """The provider's own sentence inside an adapter error — ``bad request (HTTP 400):
    {"detail":"Rate limit exceeded. Please try again later."}`` → ``Rate limit exceeded. Please
    try again later.`` — so a client shows words, not a fragment of JSON."""
    m = re.search(r'"(?:detail|message)"\s*:\s*"([^"]{1,200})"', text or "")
    if m:
        return m.group(1).strip()
    return (text or "").split("Last error:")[-1].strip()[:160]


def _provider_failure(
    exc: Exception, model: str, *, has_tools: bool
) -> dict[str, Any] | None:
    """What to tell the client about a provider failure, as an OpenAI-style error
    (``status``, ``code``, ``message``), or ``None`` for an error this code does not know.

    The upstream's own words decide: Open WebUI answers a rate limit with HTTP 400 and
    ``{"detail": "Rate limit exceeded..."}``, which the adapter maps to a bad request — read
    as a bad request it used to end in a 500 wrapping a 404 from local Ollama."""
    try:
        from ollabridge.addons.providers.errors import (
            ProviderAuthError,
            ProviderBadRequest,
            ProviderError,
            ProviderNetworkError,
            ProviderQuotaExceeded,
            ProviderTimeout,
            ProviderUnavailable,
        )
    except ImportError:  # pragma: no cover - the addon is optional
        return None
    network_exc = (
        exc
        if isinstance(exc, ProviderNetworkError)
        else getattr(exc, "last_error", None)
    )
    if isinstance(network_exc, ProviderNetworkError):
        # This machine's network, not the provider (core/connectivity.py). 503 with a
        # Retry-After: OpenAI-style clients retry it on their own once it is back.
        retry_after = network_exc.retry_after
        if network_exc.kind == "connection_lost":
            return {
                "status": 503,
                "code": "connection_lost",
                "type": "api_connection_error",
                "retry_after": retry_after,
                "message": (
                    f"The connection to {model}'s provider dropped before it answered: {network_exc}. "
                    "The network changed or went down (a tunnel, a train, a Wi-Fi switch, a VPN "
                    "reconnect). Retrying is safe."
                ),
            }
        return {
            "status": 503,
            "code": "network_offline",
            "type": "api_connection_error",
            "retry_after": retry_after,
            "message": (
                f"OllaBridge is offline, so {model} could not be reached ({network_exc}). "
                "This happens when the network drops: a tunnel, a train, a Wi-Fi switch, a VPN "
                "disconnect. Local models still work; retry once the connection is back."
            ),
        }
    if not isinstance(exc, ProviderError):
        # The router wraps the last provider's error ("All providers failed …"): judge by it.
        inner = getattr(exc, "last_error", None) or exc.__cause__
        if isinstance(inner, ProviderError):
            exc = inner
        elif "rate limit" in str(exc).lower():
            return {
                "status": 429,
                "code": "rate_limited",
                "message": f"{model}'s provider is rate limiting requests right now ({_upstream_reason(str(exc))}). Try again in a moment.",
            }
        else:
            return {
                "status": 502,
                "code": "provider_error",
                "message": f"{model}'s provider failed: {exc}",
            }
    text = str(exc)
    lowered = text.lower()
    status = getattr(exc, "upstream_status", None)
    if (
        isinstance(exc, ProviderQuotaExceeded)
        or status == 429
        or "rate limit" in lowered
        or "rate_limit" in lowered
        or "too many requests" in lowered
    ):
        # How long to back off: the provider's Retry-After, or the cooldown /
        # queue estimate from OllaBridge's own limits (addons/providers/pacing).
        retry_after = getattr(exc, "retry_after", None)
        when = (
            f"Try again in {math.ceil(retry_after)}s."
            if retry_after
            else "Try again in a moment."
        )
        return {
            "status": 429,
            "code": "rate_limited",
            "message": f"{model}'s provider is rate limiting requests right now ({_upstream_reason(text)}). {when}",
            "retry_after": retry_after,
        }
    if (
        has_tools
        and isinstance(exc, ProviderBadRequest)
        and ("tool" in lowered or "function" in lowered)
    ):
        return {
            "status": 400,
            "code": "tools_unsupported",
            "param": "tools",
            "message": f"{model} does not support tools on its provider: {text}",
        }
    if isinstance(exc, ProviderAuthError):
        return {
            "status": 502,
            "code": "provider_auth",
            "message": f"{model}'s provider refused the credentials: {text}",
        }
    if isinstance(exc, ProviderBadRequest):
        return {
            "status": 400,
            "code": "provider_bad_request",
            "message": f"{model}'s provider rejected the request: {text}",
        }
    if isinstance(exc, ProviderTimeout):
        hint = (
            " Its server stayed reachable the whole time, so the network is fine: the model is "
            "slow or overloaded right now (a long prompt makes this likelier)."
            if getattr(exc, "network_reachable", None) is True
            else ""
        )
        return {
            "status": 504,
            "code": "provider_timeout",
            "message": f"{model}'s provider did not answer in time: {text.rstrip('. ')}.{hint}",
        }
    if isinstance(exc, ProviderUnavailable):
        return {
            "status": 502,
            "code": "provider_unavailable",
            "message": f"{model}'s provider is unavailable: {text}",
        }
    return {
        "status": 502,
        "code": "provider_error",
        "message": f"{model}'s provider failed: {text}",
    }


def _tool_calls_to_openai(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Ollama's tool_calls into the OpenAI wire shape.

    Ollama returns ``{"function": {"name": ..., "arguments": {...}}}`` with
    arguments as an object. OpenAI clients expect an ``id``, a ``type``, and
    ``arguments`` as a JSON *string*.
    """
    out: list[dict[str, Any]] = []
    for i, call in enumerate(raw or []):
        fn = call.get("function") or {}
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args if args is not None else {})
        out.append(
            {
                "id": call.get("id") or f"call_{i}_{uuid.uuid4().hex[:8]}",
                "type": "function",
                "function": {"name": fn.get("name", ""), "arguments": args},
            }
        )
    return out


class EmbeddingsReq(BaseModel):
    model: str | None = None
    input: str


class SourceHealthReq(BaseModel):
    source: str
    base_url: str
    api_key: str | None = None


class FlowEvent(BaseModel):
    ts: float
    path: str
    model: str | None = None
    ok: bool = True
    latency_ms: int = 0
    prompt_tokens_est: int = 0
    completion_tokens_est: int = 0


class SettingsPatch(BaseModel):
    default_model: str | None = None
    default_embed_model: str | None = None
    ollama_base_url: str | None = None
    local_runtime_enabled: bool | None = None
    homepilot_enabled: bool | None = None
    homepilot_base_url: str | None = None
    homepilot_api_key: str | None = None
    homepilot_node_id: str | None = None
    homepilot_node_tags: str | None = None


ALLOWED_SETTINGS_KEYS = {
    "default_model",
    "default_embed_model",
    "ollama_base_url",
    "local_runtime_enabled",
    "homepilot_enabled",
    "homepilot_base_url",
    "homepilot_api_key",
    "homepilot_node_id",
    "homepilot_node_tags",
}


def _parse_origins(raw: str) -> list[str]:
    if not raw:
        return []
    return [o.strip() for o in raw.split(",") if o.strip()]


def _get_memory_bridge(app: FastAPI) -> MemoryBridge:
    """Lazily initialise the shared MemoryBridge instance."""
    bridge = getattr(app.state, "_memory_bridge", None)
    if bridge is None:
        from ollabridge.connectors.memory_bridge import MemoryBridge

        bridge = MemoryBridge()
        app.state._memory_bridge = bridge
    return bridge


def _resolve_device_id(app: FastAPI, auth_key: str) -> str | None:
    """Resolve the device_id from an authenticated pairing token.

    Returns None for static API keys or local-trust connections.
    """
    mgr = getattr(app.state, "pairing_manager", None)
    if mgr is None or not auth_key or auth_key == "__local_trust__":
        return None
    return mgr.get_device_for_token(auth_key)


def _estimate_tokens(text: str | None) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 4))


# ---------------------------------------------------------------------------
# Response normalization — strip delivery artifacts before returning to client
# ---------------------------------------------------------------------------

_SHOW_TAG_RE = re.compile(r"\[show:[^\]]+\]", re.IGNORECASE)


def _normalize_content(raw_content: str) -> str:
    """Clean assistant text of delivery artifacts that clients cannot render.

    Handles two known patterns from HomePilot:
    1. JSON-wrapped final text: {"type":"final","text":"..."}
    2. [show:Label] image tags (VR/desktop clients can't render these yet)
    """
    text = raw_content or ""

    # 1. Unwrap {"type":"final","text":"..."} wrapper
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and "text" in parsed:
                text = parsed["text"]
        except (ValueError, TypeError):
            pass

    # 2. Strip [show:Label] tags
    text = _SHOW_TAG_RE.sub("", text)

    # 3. Collapse excess whitespace left by stripping
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    return text


def _record_flow_event(
    app: FastAPI,
    *,
    path: str,
    model: str | None,
    ok: bool,
    latency_ms: int,
    prompt_tokens_est: int = 0,
    completion_tokens_est: int = 0,
) -> None:
    events = getattr(app.state, "flow_events", None)
    if events is None:
        events = deque(maxlen=512)
        app.state.flow_events = events

    events.append(
        FlowEvent(
            ts=time.time(),
            path=path,
            model=model,
            ok=ok,
            latency_ms=latency_ms,
            prompt_tokens_est=prompt_tokens_est,
            completion_tokens_est=completion_tokens_est,
        ).model_dump()
    )


def _compute_flow_metrics(app: FastAPI) -> dict[str, Any]:
    now = time.time()
    events = list(getattr(app.state, "flow_events", []))
    recent_8 = [e for e in events if now - float(e.get("ts", 0)) <= 8]
    recent_60 = [e for e in events if now - float(e.get("ts", 0)) <= 60]

    requests_8s = len(recent_8)
    requests_1m = len(recent_60)
    prompt_1m = int(sum(int(e.get("prompt_tokens_est", 0) or 0) for e in recent_60))
    completion_1m = int(
        sum(int(e.get("completion_tokens_est", 0) or 0) for e in recent_60)
    )
    total_1m = prompt_1m + completion_1m
    avg_latency_1m = (
        int(sum(int(e.get("latency_ms", 0) or 0) for e in recent_60) / requests_1m)
        if requests_1m
        else 0
    )

    return {
        "active": requests_8s > 0,
        "requests_8s": requests_8s,
        "requests_1m": requests_1m,
        "avg_latency_ms_1m": avg_latency_1m,
        "est_prompt_tokens_1m": prompt_1m,
        "est_completion_tokens_1m": completion_1m,
        "est_total_tokens_1m": total_1m,
        "est_tokens_per_sec": round(total_1m / 60.0, 2),
    }


async def _reconfigure_nodes(application: FastAPI, cfg: dict[str, Any]) -> None:
    registry = application.state.obridge.registry

    if cfg.get("local_runtime_enabled", True):
        ollama_url = cfg.get("ollama_base_url", settings.OLLAMA_BASE_URL)
        await registry.upsert(
            RuntimeNodeState(
                node_id=settings.LOCAL_NODE_ID,
                connector="local_ollama",
                endpoint=ollama_url,
                tags=[
                    t.strip() for t in settings.LOCAL_NODE_TAGS.split(",") if t.strip()
                ],
                models=[],
                capacity=1,
                meta={"via": "local"},
            )
        )
    else:
        await registry.remove(settings.LOCAL_NODE_ID)

    hp_enabled = cfg.get("homepilot_enabled", False)
    hp_node_id = cfg.get("homepilot_node_id", settings.HOMEPILOT_NODE_ID)

    if hp_enabled:
        hp_base = cfg.get("homepilot_base_url", settings.HOMEPILOT_BASE_URL)
        hp_key = cfg.get("homepilot_api_key", settings.HOMEPILOT_API_KEY)
        hp_tags_raw = cfg.get("homepilot_node_tags", settings.HOMEPILOT_NODE_TAGS)
        hp_tags = [t.strip() for t in hp_tags_raw.split(",") if t.strip()]

        from ollabridge.connectors.homepilot import HomePilotConnector

        hp_connector = getattr(application.state, "homepilot_connector", None)
        if hp_connector is None:
            hp_connector = HomePilotConnector()
            application.state.homepilot_connector = hp_connector

        hp_models: list[str] = []
        try:
            hp_models = await hp_connector.list_persona_models(
                base=hp_base, api_key=hp_key
            )
            log.info(
                "HomePilot re-registered with %d models: %s",
                len(hp_models),
                hp_models[:5],
            )
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RuntimeError,
        ) as e:
            log.warning("HomePilot model discovery failed: %s", e)

        await registry.upsert(
            RuntimeNodeState(
                node_id=hp_node_id,
                connector="homepilot",
                endpoint=hp_base,
                tags=hp_tags,
                models=hp_models,
                capacity=2,
                meta={"via": "homepilot", "api_key": hp_key},
            )
        )
    else:
        await registry.remove(hp_node_id)


#: Machine-readable origins for ``/v1/models`` entries (the ``source`` field).
#: ``byok:<name>`` is formed from the Sources record name, e.g. ``byok:watsonx``.
MODEL_SOURCE_OLLAMA = "ollama"
MODEL_SOURCE_HOMEPILOT = "homepilot"
MODEL_SOURCE_RELAY = "relay"
MODEL_SOURCE_DIRECT = "direct_endpoint"
MODEL_SOURCE_OPEN_WEBUI = "open_webui"


def _stamp_model_source(
    entry: dict[str, Any],
    *,
    source: str,
    display_name: str | None = None,
    owned_by: str | None = None,
) -> dict[str, Any]:
    """Give one ``/v1/models`` entry a stable provenance.

    ``source`` says where *this* gateway serves the model from (``ollama`` |
    ``homepilot`` | ``relay`` | ``direct_endpoint`` | ``open_webui`` |
    ``byok:<name>``) and ``source_display_name`` is the human label when one
    is known. Both are OllaBridge extras next to the OpenAI fields, which stay
    as they were: ``owned_by`` is only filled when the upstream left it empty,
    so a provider's own value (Open WebUI's namespace, a BYOK source's display
    name) is preserved. Before these fields a local Ollama entry had no
    ``owned_by`` at all, and the dashboard counted every un-prefixed model as
    an Ollama one -- including 54 Open WebUI models while Ollama was down.
    """
    entry.setdefault("object", "model")
    if owned_by and not entry.get("owned_by"):
        entry["owned_by"] = owned_by
    entry["source"] = source
    if display_name and not entry.get("source_display_name"):
        entry["source_display_name"] = display_name
    return entry


def _dynamic_provider_source(cfg: Any) -> tuple[str, str]:
    """``(source, display_name)`` for a registered addon provider config."""
    kind = str(getattr(cfg, "kind", "") or "").lower()
    pid = str(getattr(cfg, "id", "") or "")
    name = str(getattr(cfg, "name", "") or pid)
    if kind == MODEL_SOURCE_OPEN_WEBUI:
        return MODEL_SOURCE_OPEN_WEBUI, name
    if pid.startswith("byok-"):
        return f"byok:{pid[len('byok-'):]}", name
    return kind or pid, name


def create_app() -> FastAPI:
    # One format for every line unless the host application already configured
    # logging (see core/logsetup). A bare `uvicorn ollabridge.api.main:app`
    # (the Docker image) is configured here from OLLABRIDGE_LOG_*; uvicorn's
    # reload and worker children inherit the CLI's settings the same way and
    # skip the header the parent already printed.
    announce = ensure_logging_configured() and not is_child_process()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        started = time.monotonic()
        if announce:
            log_session_header(role="gateway")
        # `_startup` is defined further down, once the routes and state it
        # wires up exist; it is looked up when the server starts.
        _startup()
        # Usage upload loop. Idle unless the user enabled the usage_metadata
        # sync category (usage/outbox.py); cancelled on shutdown.
        import asyncio

        from ollabridge.usage import outbox as _usage_outbox

        usage_sync = asyncio.get_event_loop().create_task(
            _usage_outbox.run_forever(settings.USAGE_SYNC_INTERVAL_SECONDS)
        )
        try:
            yield
        finally:
            usage_sync.cancel()
            # Release the pooled connections to Ollama (providers/ollama_client.py).
            from ollabridge.providers.ollama_client import aclose_shared_client

            try:
                await aclose_shared_client()
            except Exception:  # shutdown must not fail on cleanup
                log.debug("closing the Ollama client failed", exc_info=True)
            log.info(
                "Shutting down",
                extra={"uptime": format_duration(time.monotonic() - started)},
            )

    app = FastAPI(title=settings.APP_NAME, lifespan=_lifespan)
    app.state.obridge = build_state()
    app.state.relay_hub = RelayHub(app.state.obridge.registry)

    # OllaBridge's own request limit (Settings → Rate limits; off by default).
    # It counts model calls only (POST /v1/...), per client address and API
    # key, so the dashboard's own polling never spends a client's budget.
    # Added before CORS, so it runs inside it and a refused browser call still
    # carries the CORS headers that let the page read the 429.
    from ollabridge.core import rate_limits

    # Pure ASGI middleware, not ``@app.middleware("http")``: each of those runs
    # the request through BaseHTTPMiddleware, which adds a task group and a
    # memory stream per request (Starlette recommends pure ASGI for hot paths).
    class _InboundRateLimit:
        def __init__(self, inner):
            self.app = inner

        async def __call__(self, scope, receive, send):
            if (
                scope["type"] == "http"
                and scope.get("method") == "POST"
                and scope.get("path", "").startswith("/v1/")
            ):
                limit = rate_limits.current().inbound
                if limit.enabled:
                    request = Request(scope)
                    bucket, label = rate_limits.client_identity(
                        request.client.host if request.client else None,
                        request.headers.get("x-api-key"),
                        request.headers.get("authorization"),
                    )
                    wait = rate_limits.INBOUND.hit(
                        bucket, limit.requests_per_minute, label=label
                    )
                    if wait is not None:
                        retry_after = max(1, math.ceil(wait))
                        note_request(
                            reason=f"inbound rate limit ({limit.requests_per_minute}/minute)"
                        )
                        response = JSONResponse(
                            status_code=429,
                            content={
                                "detail": {
                                    "error": {
                                        "message": (
                                            f"OllaBridge's own request limit for this client "
                                            f"({limit.requests_per_minute}/minute) was reached. "
                                            f"Try again in {retry_after}s."
                                        ),
                                        "type": "rate_limit_error",
                                        "code": "rate_limited",
                                    }
                                }
                            },
                            headers={
                                "Retry-After": str(retry_after),
                                "X-RateLimit-Limit": str(limit.requests_per_minute),
                                "X-RateLimit-Remaining": "0",
                            },
                        )
                        await response(scope, receive, send)
                        return
            await self.app(scope, receive, send)

    app.add_middleware(_InboundRateLimit)

    origins = _parse_origins(settings.CORS_ORIGINS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins if origins else ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Request tracing: every request gets a request_id (honoring an incoming
    # X-Request-ID) and the id is echoed back so clients can correlate.
    # Trace records hold routing metadata only — never prompt content.
    from ollabridge.tracing.store import new_request_id

    class _RequestIdMiddleware:
        def __init__(self, inner):
            self.app = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            incoming = ""
            for name, value in scope.get("headers") or []:
                if name == b"x-request-id":
                    incoming = value.decode("latin-1").strip()
                    break
            rid = incoming or new_request_id()
            scope.setdefault("state", {})[
                "request_id"
            ] = rid  # request.state.request_id
            header = rid.encode("latin-1", "replace")

            async def send_with_id(message):
                if message["type"] == "http.response.start":
                    headers = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.lower() != b"x-request-id"
                    ]
                    headers.append((b"x-request-id", header))
                    message = {**message, "headers": headers}
                await send(message)

            # Every line logged while this request runs carries req=<id>, so a
            # failover warning deep in the router joins up with its request.
            with log_context(request_id=rid):
                await self.app(scope, receive, send_with_id)

    app.add_middleware(_RequestIdMiddleware)

    # Request size limit: reject oversized bodies up front (default 10 MiB,
    # override with MAX_REQUEST_BYTES; 0 disables the check).
    max_body = int(os.environ.get("MAX_REQUEST_BYTES", str(10 * 1024 * 1024)))

    class _RequestSizeLimit:
        def __init__(self, inner):
            self.app = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and max_body > 0:
                for name, value in scope.get("headers") or []:
                    if name == b"content-length":
                        length = value.decode("latin-1")
                        if length.isdigit() and int(length) > max_body:
                            response = JSONResponse(
                                status_code=413,
                                content={
                                    "detail": f"request body exceeds {max_body} bytes"
                                },
                            )
                            await response(scope, receive, send)
                            return
                        break
            await self.app(scope, receive, send)

    app.add_middleware(_RequestSizeLimit)

    # One access line per request, at the level it deserves (see
    # api/request_log.py). Added after the other middleware, so it is the
    # outermost one: it times the whole request and sees the final status.
    from ollabridge.api.request_log import RequestLogMiddleware

    app.add_middleware(RequestLogMiddleware)

    def _prepare_trace(request: Request, **fields: Any) -> Callable[[], None]:
        """Build this request's trace and usage records and return the writer.

        Everything that reads the request or its context runs here, on the
        event loop; the returned callable only does the SQLite writes, so it
        can run in a worker thread (see ``_record_trace_async``).
        """
        requested, resolved = fields.get("requested_model"), fields.get(
            "resolved_model"
        )
        # Not fallback_used: the trace sets it whenever the provider add-on is
        # loaded and local Ollama answered, even if no provider was a candidate.
        # The chat handler notes fallback itself when providers really failed.
        note_request(
            model=resolved or requested,
            requested=requested if requested and requested != resolved else None,
            tokens_in=fields.get("tokens_in"),
            tokens_out=fields.get("tokens_out"),
            error=fields.get("error_category"),
        )
        trace = None
        try:
            from ollabridge.tracing import TraceRecord

            rid = getattr(request.state, "request_id", "") or new_request_id()
            trace = TraceRecord(
                request_id=rid,
                path=str(request.url.path),
                client_type=request.headers.get("x-client-type") or None,
                cloud_relay=request.headers.get("x-ollabridge-relay") == "1",
                **fields,
            )
        except Exception:  # pragma: no cover - tracing must never break serving
            log.debug("trace building failed", exc_info=True)
        # Usage ledger (additive; usage/capture.py). Best-effort like the trace.
        from ollabridge.usage.capture import build_event_from_trace, store_event

        event = build_event_from_trace(request, fields)

        def write() -> None:
            if trace is not None:
                try:
                    from ollabridge.tracing import get_trace_store

                    get_trace_store().record(trace)
                except Exception:  # pragma: no cover - tracing must never break serving
                    log.debug("trace recording failed", exc_info=True)
            if event is not None:
                store_event(event)

        return write

    def _record_trace(request: Request, **fields: Any) -> None:
        """Best-effort metadata-only trace; failures never affect the request."""
        _prepare_trace(request, **fields)()

    async def _record_trace_async(request: Request, **fields: Any) -> None:
        """``_record_trace`` without blocking the event loop on SQLite."""
        await asyncio.to_thread(_prepare_trace(request, **fields))

    app.state.record_trace = _record_trace

    def _startup() -> None:
        init_db()
        app.state.flow_events = deque(maxlen=512)

        import asyncio

        cfg = rts.get_all()

        async def _init_nodes() -> None:
            await _reconfigure_nodes(app, cfg)

        asyncio.get_event_loop().create_task(_init_nodes())

        # Initialize addons: provider orchestration layer + HF catalog + secret store
        async def _init_providers() -> None:
            try:
                from pathlib import Path

                from ollabridge.addons.providers.hf_catalog.client import (
                    HuggingFaceCatalogClient,
                )
                from ollabridge.addons.providers.hf_catalog.snapshot import (
                    CatalogSnapshot,
                )
                from ollabridge.addons.providers.hf_catalog.sync import (
                    HFCatalogSyncService,
                )
                from ollabridge.addons.providers.secret_store import SecretStore
                from ollabridge.addons.providers.services.provider_seeder import (
                    reload_aliases,
                    seed_providers,
                )

                registry, provider_router = await seed_providers()
                app.state.provider_registry = registry
                app.state.provider_router = provider_router

                # Register saved dynamic sources (Open WebUI-compatible, …) so
                # their discovered models are servable immediately after restart.
                try:
                    from ollabridge.addons.providers.services.dynamic_source_sync import (
                        sync_all,
                    )

                    synced = await sync_all(app)
                    if synced:
                        log.info(
                            "Registered %d dynamic source(s) into the registry", synced
                        )
                except Exception as e:  # noqa: BLE001 - never block startup
                    log.warning("dynamic source sync at startup failed: %s", e)

                # Encrypted token store — survives restarts, decrypts on demand.
                store = SecretStore()
                app.state.secret_store = store

                # If a token is already saved, hot-load it into the HF adapter
                # so the user doesn't need to reconnect after a restart.
                hf_adapter = registry.get_adapter("huggingface-free")
                saved_token = store.get("huggingface")
                if hf_adapter is not None and saved_token:
                    hf_adapter.api_key = saved_token
                    saved_bill_to = store.get("huggingface_bill_to")
                    if hasattr(hf_adapter, "bill_to") and saved_bill_to:
                        hf_adapter.bill_to = saved_bill_to
                    log.info("Restored Hugging Face token from secret store")

                # HF catalog: snapshot + sync orchestrator.
                snapshot = CatalogSnapshot()
                snapshot.load()
                aliases_path = (
                    Path(__file__).resolve().parent.parent
                    / "addons"
                    / "providers"
                    / "catalog"
                    / "model_aliases.yaml"
                )
                hf_client = HuggingFaceCatalogClient(token=saved_token or None)

                def _reload():
                    return reload_aliases(registry, aliases_path)

                sync_service = HFCatalogSyncService(
                    snapshot=snapshot,
                    client=hf_client,
                    aliases_path=aliases_path,
                    registry_reload_hook=_reload,
                )
                app.state.hf_catalog_snapshot = snapshot
                app.state.hf_catalog_sync = sync_service

                log.info(
                    "Provider addon initialized: %d providers, %d aliases, "
                    "%d HF catalog rows (encrypted=%s)",
                    registry.provider_count,
                    len(registry.aliases),
                    snapshot.entry_count,
                    store.is_encrypted,
                )
            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RuntimeError,
                ImportError,
                ProviderError,
            ) as exc:
                log.warning("Provider addon init failed (non-fatal): %s", exc)
                app.state.provider_registry = None
                app.state.provider_router = None
                app.state.secret_store = None
                app.state.hf_catalog_snapshot = None
                app.state.hf_catalog_sync = None

        asyncio.get_event_loop().create_task(_init_providers())

        # Initialize cloud bridge manager and auto-connect if credentials exist
        from ollabridge.cloud.bridge_manager import CloudBridgeManager

        bridge_mgr = CloudBridgeManager(
            ollama_base_url=settings.OLLAMA_BASE_URL,
            homepilot_base_url=settings.HOMEPILOT_BASE_URL,
            homepilot_api_key=settings.HOMEPILOT_API_KEY,
            homepilot_enabled=settings.HOMEPILOT_ENABLED,
        )
        app.state.cloud_bridge = bridge_mgr
        asyncio.get_event_loop().create_task(bridge_mgr.try_auto_connect())

        # Initialize local model catalog (discovery, scoring, pull management)
        async def _init_local_catalog() -> None:
            try:
                from ollabridge.addons.local_catalog.client import LocalRuntimeClient
                from ollabridge.addons.local_catalog.health import (
                    LocalModelHealthChecker,
                )
                from ollabridge.addons.local_catalog.pulls import LocalPullManager
                from ollabridge.addons.local_catalog.repository import (
                    LocalCatalogRepository,
                )
                from ollabridge.addons.local_catalog.scheduler import (
                    LocalCatalogScheduler,
                )
                from ollabridge.addons.local_catalog.sync_service import (
                    LocalCatalogSyncService,
                )

                repo = LocalCatalogRepository()
                repo.load()
                svc = LocalCatalogSyncService(repository=repo)
                health = LocalModelHealthChecker(repository=repo)
                pulls = LocalPullManager(repository=repo)

                node_id = settings.LOCAL_NODE_ID or "local"

                def _provider():
                    # Resolved per tick: the URL saved on the Local Runtimes
                    # page wins over the env default, and a disabled local
                    # runtime is not probed at all.
                    if not rts.get("local_runtime_enabled", True):
                        return
                    yield node_id, LocalRuntimeClient(base_url=rts.ollama_base_url())

                scheduler = LocalCatalogScheduler(svc, _provider)
                await scheduler.start()

                app.state.local_catalog_repo = repo
                app.state.local_catalog_sync = svc
                app.state.local_catalog_health = health
                app.state.local_catalog_pulls = pulls
                app.state.local_catalog_scheduler = scheduler

                # Wire the bridge so cloud heartbeats use the catalog model list.
                bridge_mgr.set_local_catalog(repo, node_id=node_id)

                log.info(
                    "local catalog initialised: node=%s models_loaded=%d",
                    node_id,
                    len(repo.list_models(node_id)),
                )
            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RuntimeError,
                ImportError,
            ) as exc:
                log.warning("local catalog init failed (non-fatal): %s", exc)
                app.state.local_catalog_repo = None
                app.state.local_catalog_sync = None
                app.state.local_catalog_health = None
                app.state.local_catalog_pulls = None
                app.state.local_catalog_scheduler = None

        asyncio.get_event_loop().create_task(_init_local_catalog())

    if settings.RELAY_ENABLED:
        app.include_router(
            build_relay_router(
                registry=app.state.relay_hub.registry, hub=app.state.relay_hub
            )
        )

    from ollabridge.api.consumer_nodes import router as consumer_nodes_router
    from ollabridge.api.pair import router as pair_router
    from ollabridge.connectors.media_proxy import router as media_proxy_router

    app.include_router(pair_router)
    app.include_router(consumer_nodes_router)
    app.include_router(media_proxy_router)

    # World-State & Motion relay routes (additive — VR spatial awareness)
    from ollabridge.api.world_state import router as world_state_router

    app.include_router(world_state_router)

    # Trace relay routes (additive — embodiment trace → spatial memory)
    from ollabridge.api.trace_relay_routes import router as trace_relay_router

    app.include_router(trace_relay_router)

    # Avatar session proxy (additive — one socket from the browser to HomePilot).
    # The browser presents OllaBridge's credential; the proxy swaps in HomePilot's.
    from ollabridge.api.avatar_session import router as avatar_session_router

    app.include_router(avatar_session_router)

    # Cloud relay bridge (connect local GPU to OllaBridge Cloud)
    from ollabridge.api.cloud_routes import router as cloud_router

    app.include_router(cloud_router)

    # Local model catalog (discovery, scoring, pull, test)
    from ollabridge.addons.local_catalog.routes import router as local_catalog_router

    app.include_router(local_catalog_router)

    # Model library: search Ollama and Hugging Face, sizes, opt-in "fits this PC"
    from ollabridge.addons.local_catalog.library_routes import (
        router as model_library_router,
    )

    app.include_router(model_library_router)

    # Model copies: an installed model under a new name with its own context window
    from ollabridge.addons.local_catalog.variants_routes import (
        router as model_variants_router,
    )

    app.include_router(model_variants_router)

    # Decision requests (POST /v1/systemone), passed through to Ollama
    from ollabridge.api.systemone_routes import router as systemone_router

    app.include_router(systemone_router)

    # Providers admin API (HF connect/refresh, catalog browsing, alias map,
    # provider enable/disable, end-to-end model test)
    from ollabridge.api.providers_routes import router as providers_admin_router

    app.include_router(providers_admin_router)

    # External Sources API — generic add/test/rotate/remove for any supported
    # provider (OpenAI, Anthropic, Gemini, HF, …). Backs the Sources tab.
    from ollabridge.api.sources_routes import router as sources_router

    app.include_router(sources_router)

    # Per-model Access API — which models are visible where (this PC / cloud /
    # per-app) and the routing opt-in. Backs the "Models & Access" tab.
    from ollabridge.api.model_access_routes import router as model_access_router

    app.include_router(model_access_router)

    # "Set up Ollama" wizard — detect / install / start / first pull for the
    # local runtime from the dashboard. Additive; see ollama_setup_routes.
    from ollabridge.api.ollama_setup_routes import router as ollama_setup_router

    app.include_router(ollama_setup_router)

    # OpenAI-compatible image + video generation
    from ollabridge.api.media_routes import router as media_routes

    app.include_router(media_routes)

    # Settings → Rate limits: the inbound limit and per-provider pacing,
    # retry and cooldown (core/rate_limits.py, addons/providers/pacing.py).
    from ollabridge.api.rate_limit_routes import router as rate_limit_router

    app.include_router(rate_limit_router)

    # Usage intelligence: /v1/bi/* (local usage dashboard API) and
    # /otlp/v1/* (Claude Code telemetry in). Additive; see usage/routes.py.
    from ollabridge.usage.routes import router as usage_router

    app.include_router(usage_router)

    # Models → Testing: one-click health checks.
    from ollabridge.api.model_checks_routes import router as model_checks_router

    app.include_router(model_checks_router)

    # Create the PairingManager at startup when pairing is the effective mode —
    # from the env default OR a persisted UI override — so paired tokens
    # validate immediately after a restart.
    if rts.effective_auth_mode() == "pairing":
        from ollabridge.core.pairing import PairingCode, PairingManager

        mgr = PairingManager()
        initial_code = os.environ.pop("_OLLABRIDGE_INITIAL_PAIRING_CODE", "")
        if initial_code:
            import time as _time

            mgr._current_code = PairingCode(
                code=initial_code,
                created_at=_time.time(),
                ttl=settings.PAIRING_CODE_TTL_SECONDS,
            )
            log.info("Injected CLI pairing code into app PairingManager")

        app.state.pairing_manager = mgr
        set_pairing_manager(mgr)
        log.info("Pairing auth mode enabled — use /pair endpoints to pair devices")

    def _avatar_health() -> dict[str, Any]:
        """The ``avatar`` capability block, or nothing at all.

        Nothing at all is the important case: every OllaBridge released before the proxy
        omits this key, and the avatar client reads its absence as "this bridge cannot relay
        the session" — no handshake, no minimum version, and no upgrade required to keep
        working. So the block must be absent whenever the relay would not actually succeed,
        not merely when HomePilot is switched off.
        """
        try:
            from ollabridge.api.avatar_session import health_block

            block = health_block()
        except (ImportError, AttributeError, RuntimeError, OSError):
            return {}
        return {"avatar": block} if block else {}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        ok = True
        detail = "ok"
        try:
            nodes = await app.state.obridge.registry.list()
            ok = bool(nodes)
            detail = f"runtimes={len(nodes)}"
        except (AttributeError, RuntimeError, OSError) as e:
            ok = False
            detail = str(e)

        cfg = rts.get_all()
        return {
            "status": "ok" if ok else "degraded",
            "mode": settings.MODE,
            "default_model": cfg.get("default_model", settings.DEFAULT_MODEL),
            "auth_mode": rts.effective_auth_mode(),
            "detail": detail,
            "homepilot_enabled": cfg.get("homepilot_enabled", False),
            "local_runtime_enabled": cfg.get("local_runtime_enabled", True),
            # Up/down state of the local runtime as the gateway last saw it,
            # so monitoring reads it here instead of grepping the log.
            "local_runtime": ollama_reachability.snapshot(rts.ollama_base_url()),
            # Online/offline as remote providers see it (core/connectivity.py):
            # the dashboard shows "No network" from it, monitoring can alert on it.
            "network": network_state.snapshot(),
            **_avatar_health(),
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(
        req: ChatReq,
        request: Request,
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        model = req.model or rts.get("default_model", settings.DEFAULT_MODEL)
        t0 = time.time()
        prompt_tokens_est = sum(
            _estimate_tokens(_content_to_text(m.content)) for m in req.messages
        )
        trace_provider: str | None = None
        trace_device: str | None = None
        trace_fallback = False
        # Assistant tool_calls to return, when the upstream produced any.
        tool_calls: list[dict[str, Any]] = []

        try:
            payload_messages = [_message_to_wire(m) for m in req.messages]
            wants_images = any(
                message_content.has_images(m.content) for m in req.messages
            )
            decision = await app.state.obridge.router.choose_node(
                model=model, require_tools=bool(req.tools)
            )
            node = decision.node
            trace_device = node.node_id
            # The provider router overrides this when one of its providers answers.
            note_request(route=_route_label(node))

            # A tools request must never be answered by a backend that cannot
            # carry tool calls: silently dropping the field returns a confident
            # prose answer and the caller has no way to tell it happened. Only
            # reachable when `tools` is set, so pre-existing traffic is
            # untouched.
            #
            # Relay nodes self-report what they can do in their hello frame, so
            # a paired device running an older node is refused with an
            # actionable message instead of quietly degrading.
            if req.tools:
                node_caps = (node.meta or {}).get("capabilities") or []
                if node.connector == "relay_link" and "tools" not in node_caps:
                    raise HTTPException(
                        status_code=501,
                        detail={
                            "error": {
                                "message": (
                                    f"Paired device '{node.node_id}' does not "
                                    f"advertise tool calling. Upgrade the "
                                    f"OllaBridge node on that machine, or omit "
                                    f"'tools'."
                                ),
                                "type": "unsupported_capability",
                                "param": "tools",
                            }
                        },
                    )
                if node.connector == "homepilot":
                    raise HTTPException(
                        status_code=501,
                        detail={
                            "error": {
                                "message": (
                                    "Tool calling is not supported over the "
                                    "'homepilot' connector. Route this model to "
                                    "an Ollama runtime, or omit 'tools'."
                                ),
                                "type": "unsupported_capability",
                                "param": "tools",
                            }
                        },
                    )

            # Images, the same rule as tools: a route that cannot deliver them must say so
            # rather than answer as if the picture had never been sent. Direct endpoints and the
            # HomePilot persona connector carry text only today; the provider add-ons (Open
            # WebUI and the other OpenAI-compatible upstreams), local Ollama and paired devices
            # (in Ollama's shape, which a node passes straight to its Ollama) carry images.
            # Text-only requests never reach this branch.
            if wants_images and node.connector in ("direct_endpoint", "homepilot"):
                raise HTTPException(
                    status_code=501,
                    detail={
                        "error": {
                            "message": (
                                f"Model '{model}' is served through the '{node.connector}' "
                                f"route, which cannot carry images yet. Choose a model served "
                                f"by a provider (e.g. Open WebUI) or by local Ollama for "
                                f"image input."
                            ),
                            "type": "unsupported_capability",
                            "param": "messages.content.image_url",
                        }
                    },
                )

            if node.connector == "relay_link":
                relay_payload: dict[str, Any] = {
                    "model": model,
                    # A node hands `messages` to its Ollama as they are, so pictures travel in
                    # Ollama's shape (text + `images`); text-only payloads are unchanged.
                    "messages": (
                        [_message_to_ollama(m) for m in req.messages]
                        if wants_images and not req.tools
                        else payload_messages
                    ),
                }
                # Extra key only when present, so an older node sees the exact
                # payload it saw before.
                if req.tools:
                    relay_payload["tools"] = req.tools
                # The output cap, in the Ollama shape the node hands to its runtime. A node
                # older than this ignores the key, which is what it did with the cap before.
                if req.max_tokens is not None:
                    relay_payload["options"] = _ollama_options(req)
                frame = await app.state.relay_hub.request(
                    node.node_id,
                    "chat",
                    relay_payload,
                )
                if not frame.get("ok", True):
                    raise RuntimeError(frame.get("error") or "upstream error")
                frame_data = frame.get("data") or {}
                content = frame_data.get("content", "")
                tool_calls = _tool_calls_to_openai(frame_data.get("tool_calls") or [])

            elif node.connector == "direct_endpoint":
                direct_payload: dict[str, Any] = {
                    "model": model,
                    "messages": payload_messages,
                }
                if (
                    req.max_tokens is not None
                ):  # only when capped: the payload is otherwise unchanged
                    direct_payload["max_tokens"] = req.max_tokens
                data = await app.state.obridge.direct.chat(
                    base=node.endpoint or "",
                    payload=direct_payload,
                )
                content = data.get("content", "")

            elif node.connector == "homepilot":
                hp_connector = getattr(app.state, "homepilot_connector", None)
                if hp_connector is None:
                    from ollabridge.connectors.homepilot import HomePilotConnector

                    hp_connector = HomePilotConnector()
                    app.state.homepilot_connector = hp_connector

                hp_payload = {
                    "model": model,
                    "messages": payload_messages,
                    "api_key": (node.meta or {}).get("api_key", ""),
                    "client_type": request.headers.get("x-client-type", ""),
                }
                if req.temperature is not None:
                    hp_payload["temperature"] = req.temperature
                if req.max_tokens is not None:
                    hp_payload["max_tokens"] = req.max_tokens

                # --- Phase 2: Bridge session persistence ---
                # Resolve device identity and reuse existing HomePilot
                # conversation so Memory V2 continues naturally.
                device_id = _resolve_device_id(app, _key)
                bridge_session = None
                if device_id:
                    sessions = app.state.obridge.sessions
                    bridge_session = sessions.get_session(device_id, model)
                    if bridge_session:
                        hp_payload["conversation_id"] = (
                            bridge_session.homepilot_conversation_id
                        )
                        sessions.touch_session(device_id, model)

                data = await hp_connector.chat(
                    base=node.endpoint or "", payload=hp_payload
                )

                # Forward structured errors from HomePilot (e.g. persona unpublished)
                if data.get("error"):
                    raise HTTPException(
                        status_code=data.get("status_code", 502),
                        detail=data.get("error_body", {"detail": "upstream error"}),
                    )

                content = data.get("content", "")

                # Store session mapping if we got a conversation_id back
                if device_id and not bridge_session:
                    conv_id = (data.get("raw") or {}).get("conversation_id", "")
                    if not conv_id:
                        # Use a stable hash so the same device+model always
                        # maps to the same conversation lineage
                        conv_id = f"hp-{device_id}-{model}"
                    app.state.obridge.sessions.upsert_session(
                        device_id=device_id,
                        model=model,
                        homepilot_conversation_id=conv_id,
                    )

            else:
                # --- Addon: multi-provider routing ---
                # Try the additive provider layer before falling back to local Ollama.
                provider_router = getattr(app.state, "provider_router", None)
                addon_handled = False
                # Tool-bearing requests reach the provider too: the OpenAI-compatible
                # adapters forward `tools` / `tool_choice` upstream and hand back the
                # assistant's `tool_calls`. They used to be kept on local Ollama, which
                # cannot serve a provider-namespaced model at all — the client saw an
                # HTTP 500 wrapping a 404 from /api/chat whenever it offered tools.
                provider_candidates = (
                    provider_router.resolve(model) if provider_router else []
                )
                if provider_router and provider_candidates:
                    try:
                        extra: dict[str, Any] = {}
                        if req.tools:
                            extra["tools"] = req.tools
                        if req.tool_choice is not None:
                            extra["tool_choice"] = req.tool_choice
                        result_data = await provider_router.route_chat(
                            model,
                            payload_messages,
                            temperature=req.temperature,
                            max_tokens=req.max_tokens,
                            **extra,
                        )
                        # Keep the provider's own usage block for the usage
                        # ledger; nothing about the response changes.
                        from ollabridge.usage.context import note_raw_usage

                        note_raw_usage(result_data.get("usage"))
                        choices = result_data.get("choices", [])
                        if choices:
                            message_data = choices[0].get("message", {}) or {}
                            content = message_data.get("content") or ""
                            tool_calls = [
                                c
                                for c in (message_data.get("tool_calls") or [])
                                if isinstance(c, dict)
                            ]
                            addon_handled = True
                    except Exception as addon_exc:
                        failure = _provider_failure(
                            addon_exc, model, has_tools=bool(req.tools)
                        )
                        if failure is not None and (
                            failure["code"] == "tools_unsupported"
                            or _provider_namespaced(model, provider_candidates)
                        ):
                            # The provider serves this model and said no (rate limit, bad
                            # request, credentials, outage): report that, with its status,
                            # instead of re-sending the request to local Ollama, which has no
                            # such model and would turn it into a 500 wrapping a 404.
                            network_failure = failure["code"] in _NETWORK_CODES
                            # An outage is logged once by the network monitor; each request
                            # that fails fast during it is only its own access line.
                            log.log(
                                logging.DEBUG if network_failure else logging.WARNING,
                                "Provider failure for model=%s reported to the client as HTTP %s (%s): %s",
                                model,
                                failure["status"],
                                failure["code"],
                                addon_exc,
                            )
                            note_request(error=failure["code"])
                            error_body = {
                                "message": failure["message"],
                                "type": failure.get("type")
                                or (
                                    "rate_limit_error"
                                    if failure["code"] == "rate_limited"
                                    else (
                                        "invalid_request_error"
                                        if failure["status"] == 400
                                        else "provider_error"
                                    )
                                ),
                                "code": failure["code"],
                            }
                            if failure.get("param"):
                                error_body["param"] = failure["param"]
                            headers: dict[str, str] | None = None
                            if failure["code"] == "rate_limited" or network_failure:
                                # Tell well-behaved clients how long to back off.
                                headers = {
                                    "Retry-After": str(
                                        max(
                                            1,
                                            math.ceil(failure.get("retry_after") or 5),
                                        )
                                    )
                                }
                            if network_failure:
                                headers["X-OllaBridge-Network"] = (
                                    "offline"
                                    if failure["code"] == "network_offline"
                                    else "lost"
                                )
                            raise HTTPException(
                                status_code=failure["status"],
                                detail={"error": error_body},
                                headers=headers,
                            ) from addon_exc
                        log.debug(
                            "Addon providers exhausted for model=%s, falling back to Ollama: %s",
                            model,
                            addon_exc,
                        )
                        # Only here was a provider really tried and abandoned; local
                        # Ollama serves it now, so the log line names that route again.
                        note_request(fallback=True, route=_route_label(node))

                if addon_handled:
                    trace_provider = "provider-addon"
                if not addon_handled:
                    trace_fallback = bool(provider_router)
                    trace_provider = "ollama-local"
                    if req.tools:
                        # Tool-aware path. Ollama's /api/chat carries `tools`
                        # and returns message.tool_calls.
                        import httpx as _httpx

                        from ollabridge.providers.ollama_client import chat_message

                        try:
                            message = await chat_message(
                                model=model,
                                messages=[_message_to_ollama(m) for m in req.messages],
                                tools=req.tools,
                                options=_ollama_options(req),
                            )
                        except _httpx.HTTPStatusError as local_exc:
                            # Ollama's own words, as the client's status: a model without tool
                            # support (400 "… does not support tools") must read as
                            # tools_unsupported so the client retries without tools, and a
                            # model that is not installed as 404 — not both as a bare 500.
                            local_failure = _local_ollama_failure(local_exc, model)
                            if local_failure is None:
                                raise
                            raise HTTPException(
                                status_code=local_failure["status"],
                                detail={"error": local_failure["error"]},
                            ) from local_exc
                        content = message.get("content", "") or ""
                        tool_calls = _tool_calls_to_openai(
                            message.get("tool_calls") or []
                        )
                    else:
                        # Unchanged pre-existing path — except that a message with
                        # images is sent in Ollama's own shape (text + `images`),
                        # since Ollama does not read OpenAI content parts.
                        from ollabridge.providers.ollama_client import (
                            chat as ollama_chat,
                        )

                        content = await ollama_chat(
                            model=model,
                            messages=(
                                [_message_to_ollama(m) for m in req.messages]
                                if wants_images
                                else payload_messages
                            ),
                            # The output cap as num_predict; None when uncapped, which
                            # leaves Ollama's payload exactly as it was.
                            options=_ollama_options(req),
                        )

            if node.connector == "homepilot":
                trace_provider = "homepilot"

            latency = int((time.time() - t0) * 1000)

            await _log_request_async(request, model=model, latency_ms=latency, ok=True)

            _record_flow_event(
                app,
                path=str(request.url.path),
                model=model,
                ok=True,
                latency_ms=latency,
                prompt_tokens_est=prompt_tokens_est,
                completion_tokens_est=_estimate_tokens(content),
            )

            await _record_trace_async(
                request,
                requested_model=req.model or None,
                resolved_model=model,
                provider=trace_provider,
                device=trace_device,
                fallback_used=trace_fallback,
                tokens_in=prompt_tokens_est,
                tokens_out=_estimate_tokens(content),
                latency_ms=latency,
                estimated_cost_usd=(
                    0.0 if trace_provider in (None, "ollama-local") else None
                ),
                ok=True,
            )

            # --- Phase 1A: Normalize response text ---
            # Strip delivery artifacts (JSON wrappers, [show:] tags) that
            # non-web clients cannot render.
            content = _normalize_content(content)

            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": content,
            }
            choice: dict[str, Any] = {"index": 0, "message": assistant_message}
            if tool_calls:
                # OpenAI wire format: content is null on a tool-call turn.
                assistant_message["content"] = content or None
                assistant_message["tool_calls"] = tool_calls
                choice["finish_reason"] = "tool_calls"

            result: dict[str, Any] = {
                "id": "ollabridge-chat",
                "object": "chat.completion",
                # The OpenAI fields clients read back: without ``model`` Open WebUI's title task
                # failed (KeyError: 'model') on every chat.
                "created": int(t0),
                "model": model,
                "choices": [choice],
            }

            # Attach persona context when client opts in via header
            include_ctx = request.headers.get(
                "x-include-persona-context", ""
            ).lower() in ("true", "1", "yes")
            if include_ctx and node.connector == "homepilot":
                bridge = _get_memory_bridge(app)
                ctx = await bridge.fetch_context(
                    base=node.endpoint or "",
                    model=model,
                    api_key=(node.meta or {}).get("api_key", ""),
                )
                result["x_persona_context"] = ctx.to_dict()

            # --- Phase 4: Rewrite HomePilot attachment URLs to proxy URLs ---
            # If the upstream HomePilot response included x_attachments,
            # forward them through the OllaBridge media proxy.
            raw_data = data if node.connector == "homepilot" else {}
            upstream_attachments = (raw_data.get("raw") or {}).get("x_attachments", [])
            if upstream_attachments:
                from ollabridge.connectors.media_proxy import rewrite_attachment_urls

                result["x_attachments"] = rewrite_attachment_urls(upstream_attachments)

            # Forward x_directives if present
            upstream_directives = (raw_data.get("raw") or {}).get("x_directives")
            if upstream_directives:
                result["x_avatar_directives"] = upstream_directives

            if req.stream:
                from fastapi.responses import StreamingResponse

                return StreamingResponse(  # type: ignore[return-value]
                    iter(_sse_chunks(result)),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )
            return result

        except (
            HTTPException,
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RuntimeError,
            ProviderError,
            asyncio.TimeoutError,
        ) as e:
            latency = int((time.time() - t0) * 1000)
            await _log_request_async(request, model=model, latency_ms=latency, ok=False)

            _record_flow_event(
                app,
                path=str(request.url.path),
                model=model,
                ok=False,
                latency_ms=latency,
                prompt_tokens_est=prompt_tokens_est,
                completion_tokens_est=0,
            )

            await _record_trace_async(
                request,
                requested_model=req.model or None,
                resolved_model=model,
                provider=trace_provider,
                device=trace_device,
                fallback_used=trace_fallback,
                tokens_in=prompt_tokens_est,
                latency_ms=latency,
                ok=False,
                error_category=_error_category(e),
            )

            # Redact any credential-shaped content before it reaches the client;
            # an unreachable Ollama becomes a 502 that names the URL it tried.
            raise _upstream_http_error(e)

    # ------------------------------------------------------------------
    # Persona context endpoint — read-only bridge to HomePilot memory
    # ------------------------------------------------------------------

    @app.get("/v1/persona/context/{model:path}")
    async def persona_context(
        model: str,
        request: Request,
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        """Return lightweight persona context for a HomePilot model.

        Clients (e.g. 3D-Avatar-Chatbot on Oculus Quest) call this once
        on model selection to get voice parameters, emotional baseline,
        user facts, and preferences — everything needed to personalise
        the avatar without re-fetching on every chat turn.
        """
        # Find the HomePilot node that serves this model
        try:
            decision = await app.state.obridge.router.choose_node(model=model)
            node = decision.node
        except (RuntimeError, ValueError, LookupError):
            return {"ok": False, "context": {}, "error": "no_node_for_model"}

        if node.connector != "homepilot":
            return {"ok": False, "context": {}, "error": "not_a_persona_model"}

        bridge = _get_memory_bridge(app)
        ctx = await bridge.fetch_context(
            base=node.endpoint or "",
            model=model,
            api_key=(node.meta or {}).get("api_key", ""),
        )

        return {"ok": True, "context": ctx.to_dict()}

    @app.post("/v1/embeddings")
    async def embeddings(
        req: EmbeddingsReq,
        request: Request,
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        model = req.model or rts.get(
            "default_embed_model", settings.DEFAULT_EMBED_MODEL
        )
        t0 = time.time()
        prompt_tokens_est = _estimate_tokens(req.input)

        try:
            decision = await app.state.obridge.router.choose_node(model=model)
            node = decision.node
            note_request(route=_route_label(node))

            if node.connector == "relay_link":
                frame = await app.state.relay_hub.request(
                    node.node_id,
                    "embeddings",
                    {"model": model, "input": req.input},
                )
                if not frame.get("ok", True):
                    raise RuntimeError(frame.get("error") or "upstream error")
                vec = (frame.get("data") or {}).get("embedding", [])

            elif node.connector == "direct_endpoint":
                data = await app.state.obridge.direct.embeddings(
                    base=node.endpoint or "",
                    payload={"model": model, "input": req.input},
                )
                vec = data.get("embedding", [])

            else:
                from ollabridge.providers.ollama_client import (
                    embeddings as ollama_embed,
                )

                vec = await ollama_embed(model=model, text=req.input)

            latency = int((time.time() - t0) * 1000)
            await _log_request_async(request, model=model, latency_ms=latency, ok=True)

            _record_flow_event(
                app,
                path=str(request.url.path),
                model=model,
                ok=True,
                latency_ms=latency,
                prompt_tokens_est=prompt_tokens_est,
                completion_tokens_est=0,
            )

            await _record_trace_async(
                request,
                requested_model=req.model or None,
                resolved_model=model,
                device=node.node_id,
                tokens_in=prompt_tokens_est,
                latency_ms=latency,
                ok=True,
            )

            return {
                "object": "list",
                "data": [{"object": "embedding", "embedding": vec, "index": 0}],
                "model": model,
            }

        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RuntimeError,
            ProviderError,
            asyncio.TimeoutError,
        ) as e:
            latency = int((time.time() - t0) * 1000)
            await _log_request_async(request, model=model, latency_ms=latency, ok=False)

            _record_flow_event(
                app,
                path=str(request.url.path),
                model=model,
                ok=False,
                latency_ms=latency,
                prompt_tokens_est=prompt_tokens_est,
                completion_tokens_est=0,
            )

            await _record_trace_async(
                request,
                requested_model=req.model or None,
                resolved_model=model,
                tokens_in=prompt_tokens_est,
                latency_ms=latency,
                ok=False,
                error_category=_error_category(e),
            )

            raise _upstream_http_error(e)

    @app.get("/admin/recent")
    async def admin_recent(_key: str = Depends(require_api_key)) -> dict[str, Any]:
        from sqlmodel import select

        with session() as s:
            rows = s.exec(
                select(RequestLog).order_by(RequestLog.ts.desc()).limit(200)
            ).all()
            return {"recent": [r.model_dump() for r in rows]}

    @app.get("/admin/runtimes")
    async def admin_runtimes(_key: str = Depends(require_api_key)) -> dict[str, Any]:
        nodes = await app.state.obridge.registry.list()
        return {"runtimes": [n.__dict__ for n in nodes]}

    @app.post("/admin/enroll")
    async def admin_enroll(_key: str = Depends(require_api_key)) -> dict[str, Any]:
        tok = create_join_token()
        return {"token": tok.token, "expires_at": tok.expires_at.isoformat()}

    @app.get("/admin/connection-info")
    async def admin_connection_info(
        request: Request,
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        cfg = rts.get_all()
        host = request.headers.get("host", f"localhost:{settings.PORT}")
        scheme = request.headers.get("x-forwarded-proto", "http")
        base_url = f"{scheme}://{host}/v1"

        keys = [k.strip() for k in settings.API_KEYS.split(",") if k.strip()]
        api_key = keys[0] if keys else ""
        api_key_masked = (
            api_key[:8] + "..." + api_key[-4:] if len(api_key) > 12 else api_key
        )
        # Only an admin principal may read the gateway's own key; a paired
        # device sees the masked form.
        if not is_admin_principal(_key):
            api_key = api_key_masked

        model_names: list[str] = []
        try:
            nodes = await app.state.obridge.registry.list()
            for node in nodes:
                if not node.healthy:
                    continue
                if node.connector == "homepilot":
                    hp_connector = getattr(app.state, "homepilot_connector", None)
                    if hp_connector:
                        hp_key = ""
                        if isinstance(node.meta, dict):
                            hp_key = str(node.meta.get("api_key") or "")
                        data = await hp_connector.models(
                            base=node.endpoint or "", api_key=hp_key
                        )
                        model_names.extend(
                            m.get("id", "") for m in data.get("data", [])
                        )
                elif node.connector == "local_ollama":
                    from ollabridge.providers.ollama_client import (
                        list_models as ollama_list,
                    )

                    model_names.extend(await ollama_list())
        except (AttributeError, TypeError, RuntimeError, OSError):
            pass

        return {
            "base_url": base_url,
            "api_key": api_key,
            "api_key_masked": api_key_masked,
            "default_model": cfg.get("default_model", settings.DEFAULT_MODEL),
            "auth_mode": rts.effective_auth_mode(),
            "models": model_names[:20],
        }

    @app.get("/admin/settings")
    async def admin_get_settings(
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        cfg = rts.get_all()
        if cfg.get("homepilot_api_key"):
            cfg["homepilot_api_key_set"] = True
            cfg["homepilot_api_key"] = "***"
        else:
            cfg["homepilot_api_key_set"] = False
        return cfg

    @app.put("/admin/settings")
    async def admin_put_settings(
        request: Request, _key: str = Depends(require_api_key)
    ) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (ValueError, TypeError, ClientDisconnect):
            raise HTTPException(status_code=400, detail="Expected JSON body")

        if isinstance(payload, dict) and isinstance(payload.get("patch"), dict):
            payload = payload["patch"]

        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=422, detail="Settings patch must be a JSON object"
            )

        updates = {k: v for k, v in payload.items() if k in ALLOWED_SETTINGS_KEYS}
        if not updates:
            raise HTTPException(
                status_code=422, detail="No valid settings fields provided"
            )

        if "homepilot_api_key" in payload:
            updates["homepilot_api_key"] = payload.get("homepilot_api_key", "")

        try:
            SettingsPatch(**updates)
        except (ValueError, TypeError) as e:
            raise HTTPException(status_code=422, detail=str(e))

        new_cfg = rts.update(updates)
        await _reconfigure_nodes(app, new_cfg)
        return {"ok": True, "settings": new_cfg}

    @app.put("/admin/auth-mode")
    async def admin_set_auth_mode(
        request: Request, _key: str = Depends(require_api_key)
    ) -> dict[str, Any]:
        """Switch the authentication mode live — no restart required.

        Accepts either an explicit ``{"mode": "required|local-trust|pairing"}``
        or the UI's composable toggles ``{"local_trust": bool, "pairing": bool}``
        layered on the always-on API-key baseline. The choice is persisted in the
        runtime store and read per-request by ``require_api_key``.
        """
        try:
            payload = await request.json()
        except (ValueError, TypeError, ClientDisconnect):
            raise HTTPException(status_code=400, detail="Expected JSON body")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="Body must be a JSON object")

        mode = (
            str(payload.get("mode") or payload.get("auth_mode") or "").lower().strip()
        )
        if not mode:
            # Compose from toggles. Pairing is a superset that already trusts
            # loopback, so it wins when both are on.
            pairing_on = bool(payload.get("pairing"))
            local_trust_on = bool(payload.get("local_trust"))
            mode = (
                "pairing"
                if pairing_on
                else ("local-trust" if local_trust_on else "required")
            )
        if mode not in {"required", "local-trust", "pairing"}:
            raise HTTPException(
                status_code=422,
                detail="mode must be one of: required, local-trust, pairing",
            )

        # Lockout guard: the bundled UI authenticates via loopback trust and
        # sends no API key. If this request itself was authorised by local-trust
        # (``__local_trust__``) and the new mode is ``required``, applying it
        # would 401 the very next admin call and lock the user out of the UI.
        if _key == "__local_trust__" and mode == "required":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Disabling Local Trust from a keyless local session would lock "
                    "this UI out. Configure an API key in your client first, or keep "
                    "Local Trust or Device Pairing enabled."
                ),
            )

        rts.set_auth_mode(mode)

        # When enabling pairing, make sure a PairingManager exists so paired
        # tokens validate immediately (it reloads persisted devices from disk).
        if mode == "pairing" and getattr(app.state, "pairing_manager", None) is None:
            from ollabridge.core.pairing import PairingManager

            mgr = PairingManager()
            app.state.pairing_manager = mgr
            set_pairing_manager(mgr)

        log.info("Auth mode changed to '%s' via admin API (no restart)", mode)
        return {
            "ok": True,
            "auth_mode": mode,
            "local_trust": mode in ("local-trust", "pairing"),
            "pairing": mode == "pairing",
        }

    @app.post("/admin/source-health")
    async def admin_source_health(
        probe: SourceHealthReq,
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        source = (probe.source or "").strip().lower()
        base = (probe.base_url or "").strip()

        if source not in {"ollama", "homepilot"}:
            raise HTTPException(status_code=422, detail="Unsupported source")
        if not base:
            raise HTTPException(status_code=422, detail="base_url is required")

        async with httpx.AsyncClient(timeout=12) as client:
            try:
                if source == "ollama":
                    url = f"{base.rstrip('/')}/api/tags"
                    r = await client.get(url)
                    r.raise_for_status()
                    data = r.json()
                    models = [
                        m.get("name")
                        for m in (data.get("models") or [])
                        if m.get("name")
                    ]
                    return {
                        "ok": True,
                        "source": source,
                        "reachable": True,
                        "status_code": r.status_code,
                        "message": f"Connected — {len(models)} model(s) discovered",
                        "models": models[:20],
                    }

                headers = {}
                if probe.api_key:
                    headers["Authorization"] = f"Bearer {probe.api_key}"
                    headers["X-API-Key"] = probe.api_key

                url = f"{base.rstrip('/')}/v1/models"
                r = await client.get(url, headers=headers)
                r.raise_for_status()
                data = r.json()
                models = [m.get("id") for m in (data.get("data") or []) if m.get("id")]
                return {
                    "ok": True,
                    "source": source,
                    "reachable": True,
                    "status_code": r.status_code,
                    "message": f"Connected — {len(models)} persona model(s) discovered",
                    "models": models[:20],
                }

            except httpx.HTTPStatusError as e:
                status = e.response.status_code
                if status in {401, 403}:
                    message = "Authentication failed — check your API key"
                elif status == 404:
                    message = "Endpoint not found — verify the base URL"
                else:
                    message = f"HTTP {status} from source"

                return {
                    "ok": False,
                    "source": source,
                    "reachable": False,
                    "status_code": status,
                    "message": message,
                    "models": [],
                }

            except httpx.ConnectError:
                return {
                    "ok": False,
                    "source": source,
                    "reachable": False,
                    "message": "Connection refused — is the service running?",
                    "models": [],
                }

            except httpx.TimeoutException:
                return {
                    "ok": False,
                    "source": source,
                    "reachable": False,
                    "message": "Timed out while reaching the source",
                    "models": [],
                }

            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RuntimeError,
            ) as e:
                return {
                    "ok": False,
                    "source": source,
                    "reachable": False,
                    "message": f"Unexpected error: {e}",
                    "models": [],
                }

    @app.get("/admin/flow-metrics")
    async def admin_flow_metrics(
        _key: str = Depends(require_api_key),
    ) -> dict[str, Any]:
        return _compute_flow_metrics(app)

    async def collect_models() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Every model this gateway can serve now, plus the sources that could
        not be listed (``[{source, name, reason}]``). Shared by ``/v1/models``
        and the Usage page's inventory (usage/model_usage.py)."""
        all_models: list[dict[str, Any]] = []
        unreachable: list[dict[str, Any]] = []
        nodes = await app.state.obridge.registry.list()

        for node in nodes:
            if not node.healthy:
                unreachable.append(
                    {
                        "source": node.connector or "ollama",
                        "name": node.node_id,
                        "reason": "unhealthy",
                    }
                )
                continue
            try:
                if node.connector == "homepilot":
                    hp_connector = getattr(app.state, "homepilot_connector", None)
                    if hp_connector:
                        hp_key = ""
                        if isinstance(node.meta, dict):
                            hp_key = str(node.meta.get("api_key") or "")
                        data = await hp_connector.models(
                            base=node.endpoint or "", api_key=hp_key
                        )
                        for m in data.get("data", []):
                            if isinstance(m, dict):
                                all_models.append(
                                    _stamp_model_source(
                                        m,
                                        source=MODEL_SOURCE_HOMEPILOT,
                                        display_name="HomePilot",
                                        owned_by="homepilot",
                                    )
                                )

                elif node.connector == "relay_link":
                    frame = await app.state.relay_hub.request(
                        node.node_id, "models", {}
                    )
                    for m in (frame.get("data") or {}).get("data", []):
                        if isinstance(m, dict):
                            all_models.append(
                                _stamp_model_source(
                                    m,
                                    source=MODEL_SOURCE_RELAY,
                                    display_name=f"Relay node {node.node_id}",
                                    owned_by="relay",
                                )
                            )

                elif node.connector == "direct_endpoint":
                    data = await app.state.obridge.direct.models(
                        base=node.endpoint or ""
                    )
                    for m in data.get("data", []):
                        if isinstance(m, dict):
                            all_models.append(
                                _stamp_model_source(
                                    m,
                                    source=MODEL_SOURCE_DIRECT,
                                    display_name=node.endpoint or node.node_id,
                                    owned_by="direct_endpoint",
                                )
                            )

                else:
                    from ollabridge.providers.ollama_client import (
                        list_models as ollama_list,
                    )

                    models = await ollama_list()
                    for m_name in models:
                        all_models.append(
                            _stamp_model_source(
                                {"id": m_name, "object": "model"},
                                source=MODEL_SOURCE_OLLAMA,
                                display_name="Ollama",
                                owned_by="ollama",
                            )
                        )

            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RuntimeError,
                ProviderError,
            ) as e:
                log.warning("Failed to list models from node %s: %s", node.node_id, e)
                unreachable.append(
                    {
                        "source": node.connector or "ollama",
                        "name": node.node_id,
                        "reason": "list_failed",
                    }
                )

        # Dynamic addon providers (e.g. an Open WebUI-compatible source) expose
        # discovered, namespaced models. Include the registered ones so they are
        # both listable here and servable via /v1/chat/completions.
        registry = getattr(app.state, "provider_registry", None)
        if registry is not None:
            try:
                for cfg in registry.list_enabled():
                    if not getattr(cfg, "dynamic_models", False):
                        continue
                    adapter = registry.get_adapter(cfg.id)
                    if adapter is None:
                        continue
                    source, source_name = _dynamic_provider_source(cfg)
                    try:
                        for m in await adapter.list_models():
                            if isinstance(m, dict):
                                # The registry id, which the usage ledger
                                # records as ``provider`` (an OllaBridge extra).
                                m.setdefault("provider_id", cfg.id)
                                all_models.append(
                                    _stamp_model_source(
                                        m, source=source, display_name=source_name
                                    )
                                )
                    except Exception as e:  # noqa: BLE001
                        log.warning(
                            "dynamic provider %s model list failed: %s", cfg.id, e
                        )
                        unreachable.append(
                            {
                                "source": source,
                                "name": source_name,
                                "provider_id": cfg.id,
                                "reason": "list_failed",
                            }
                        )

                # External accounts connected in Sources and switched on for
                # routing serve their selected model through this gateway, so
                # list it here too — otherwise the model is offered to paired
                # devices via the cloud manifest while being invisible to a
                # client asking this machine what it can run.
                from ollabridge.addons.providers.services import (
                    dynamic_source_sync as dss,
                )

                all_models.extend(dss.byok_runtime_models(registry, all_models))
            except Exception as e:  # noqa: BLE001
                log.warning("dynamic provider enumeration failed: %s", e)
                unreachable.append(
                    {
                        "source": "providers",
                        "name": "Providers",
                        "reason": "list_failed",
                    }
                )

        return all_models, unreachable

    app.state.collect_models = collect_models

    @app.get("/v1/models")
    async def list_models(
        response: Response, _key: str = Depends(require_api_key)
    ) -> dict[str, Any]:
        all_models, _unreachable = await collect_models()
        if not all_models:
            response.headers["X-OllaBridge-Warning"] = "models_unavailable"

        return {"object": "list", "data": all_models}

    ui_dir = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist"
    ui_available = ui_dir.is_dir() and (ui_dir / "index.html").is_file()

    from fastapi.responses import FileResponse, RedirectResponse, Response

    # Root: send visitors straight to the dashboard so clicking the bare URL
    # (http://localhost:11435) just works instead of returning 404. When the
    # UI has not been built, return a small JSON pointer rather than a 404.
    @app.get("/", include_in_schema=False)
    async def root():
        if ui_available:
            return RedirectResponse(url="/ui/")
        return JSONResponse(
            {
                "name": settings.APP_NAME,
                "status": "ok",
                "api": "/v1",
                "health": "/health",
                "docs": "/docs",
                "ui": "not built — run `make ui-build` to enable the dashboard",
            }
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        ico = ui_dir / "favicon.ico"
        if ui_available and ico.is_file():
            return FileResponse(ico)
        return Response(status_code=204)

    if ui_available:
        # index.html must never be cached: it references hashed asset files
        # (index-<hash>.js). If the browser serves a stale index.html it points
        # at an old bundle and the user sees the previous UI even after a
        # rebuild. The hashed assets themselves are safe to cache forever.
        _NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}
        _IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}

        @app.get("/ui/{full_path:path}", include_in_schema=False)
        async def ui_spa(full_path: str):
            file = ui_dir / full_path
            if file.is_file() and file.name != "index.html":
                headers = _IMMUTABLE if "/assets/" in f"/{full_path}" else None
                return FileResponse(file, headers=headers)
            return FileResponse(ui_dir / "index.html", headers=_NO_CACHE)

    return app


app = create_app()
