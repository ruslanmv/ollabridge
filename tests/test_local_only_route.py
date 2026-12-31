import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
import typer
from typer.testing import CliRunner

from ollabridge.cli.policies import route_app
from ollabridge.policies.bound import Binding, BoundChat, Unavailable

PRIVATE = "private-prompt-sentinel"
MESSAGES = [{"role": "user", "content": PRIVATE}]
MODEL = "fixture:1"
REPLY = {
    "model": MODEL,
    "choices": [{"message": {"content": "Hello"}}],
    "usage": {"completion_tokens": 2},
}


def binding(**extra):
    data = {
        "profile": "fast",
        "request_id": "req-1",
        "attempt_id": "try-1",
        "model": MODEL,
        "permitted_providers": ["groq", "local"],
        "remaining_tokens": 4,
        "timeout_ms": 1000,
        "inventory": [
            {
                "provider": "local",
                "models": [MODEL],
                "device_tags": ["gpu"],
                "features": ["streaming"],
                "url": "http://127.0.0.1:11434/v1/chat/completions",
            },
            {
                "provider": "groq",
                "models": [MODEL],
                "features": ["streaming"],
                "url": "https://hosted.invalid/v1/chat/completions",
            },
        ],
    }
    return Binding.model_validate({**data, **extra})


@pytest.mark.parametrize("profile,limit", [("local-private", 10), ("fast", 2)])
def test_http_timeout_uses_the_approved_deadline(profile, limit):
    observed = []

    def endpoint(request):
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, json=REPLY)

    chat = BoundChat(
        binding(profile=profile, timeout_ms=10_000),
        transport=httpx.MockTransport(endpoint),
    )
    with patch("ollabridge.policies.bound.monotonic", return_value=123.0):
        assert asyncio.run(chat.chat(MESSAGES)) == REPLY
    (timeouts,) = observed
    assert timeouts == dict.fromkeys(("connect", "read", "write", "pool"), limit)


def test_cli_and_attempt_use_same_snapshot(tmp_path):
    grant = binding()
    snapshot = tmp_path / "grant.json"
    snapshot.write_text(grant.model_dump_json())
    app = typer.Typer()
    app.add_typer(route_app, name="route")
    result = CliRunner().invoke(
        app, ["route", "explain", "fast", "--binding", str(snapshot), "--json"]
    )
    assert result.exit_code == 0, result.output
    seen = []

    def success(request):
        seen.append(request.url.host)
        assert json.loads(request.content)["max_tokens"] == 4
        assert request.headers["x-attempt-id"] == "try-1"
        return httpx.Response(200, json=REPLY)

    chat = BoundChat(grant, transport=httpx.MockTransport(success))
    assert json.loads(result.stdout) == chat.explain()
    assert chat.explain()["eligible"] == ["local"] and not chat.receipts
    assert asyncio.run(chat.chat(MESSAGES)) == REPLY
    assert seen == ["127.0.0.1"]
    assert (
        chat.receipts[0]["model"] == MODEL
        and chat.receipts[0]["completion_tokens"] == 2
    )
    assert PRIVATE not in json.dumps(chat.receipts)
    with pytest.raises(Unavailable):
        asyncio.run(chat.chat(MESSAGES))
    assert len(seen) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "fixture"},
        {"profile": "unknown"},
        {"permitted_providers": ["groq"]},
        {
            "local_only": False,
            "profile": "local-private",
            "permitted_providers": ["groq"],
        },
    ],
)
def test_unavailable_never_guesses_or_probes(changes):
    def forbidden(*args):
        pytest.fail("unexpected probe")

    chat = BoundChat(
        binding(**changes),
        credential=forbidden,
        transport=httpx.MockTransport(forbidden),
    )
    assert chat.explain()["eligible"] == []
    with pytest.raises(Unavailable):
        asyncio.run(chat.chat(MESSAGES))
    assert not chat.receipts


@pytest.mark.parametrize("allow_hosted", [False, True])
def test_outage_and_explicit_fallback(allow_hosted):
    seen = []

    def endpoint(request):
        seen.append(request.url.host)
        if request.url.host == "127.0.0.1":
            raise httpx.ConnectError(PRIVATE)
        return httpx.Response(200, json=REPLY)

    chat = BoundChat(
        binding(local_only=not allow_hosted), transport=httpx.MockTransport(endpoint)
    )
    if allow_hosted:
        assert asyncio.run(chat.chat(MESSAGES)) == REPLY
        assert seen == ["127.0.0.1", "hosted.invalid"]
        assert chat.receipts[1]["provider"] == "groq"
        assert len({r["attempt_id"] for r in chat.receipts}) == 2
    else:
        with pytest.raises(Unavailable):
            asyncio.run(chat.chat(MESSAGES))
        assert seen == ["127.0.0.1"]
    assert chat.receipts[0]["reason"] == "connect_failed"
    assert PRIVATE not in json.dumps(chat.receipts)


@pytest.mark.parametrize(
    "reply",
    [dict(REPLY, model="substitute"), dict(REPLY, usage={"completion_tokens": 5}), {}],
)
def test_no_second_attempt_after_response(reply):
    chat = BoundChat(
        binding(local_only=False),
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=reply)),
    )
    with pytest.raises(Unavailable):
        asyncio.run(chat.chat(MESSAGES))
    assert len(chat.receipts) == 1


@pytest.mark.parametrize("mode", ["cancel", "drop", "complete", "timeout", "close"])
def test_stream_lifetime(mode):
    async def run():
        closed = asyncio.Event()
        waiting = asyncio.Event()

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"model":"fixture:1","choices":[{"delta":{"content":"hi"}}]}\n\n'
                waiting.set()
                if mode == "drop":
                    return
                if mode == "complete":
                    yield b'data: {"model":"fixture:1","choices":[{"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                    return
                await asyncio.Event().wait()

            async def aclose(self):
                closed.set()

        transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=Body()))
        grant = binding(
            streaming=True,
            local_only=False,
            timeout_ms=150 if mode == "timeout" else 1000,
        )
        chat = BoundChat(grant, transport=transport)
        stream = chat.stream(MESSAGES)
        assert (await anext(stream))["model"] == MODEL
        if mode == "cancel":
            pending = asyncio.create_task(anext(stream))
            await waiting.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        elif mode == "close":
            await stream.aclose()
        elif mode == "complete":
            assert len([part async for part in stream]) == 1
        else:
            with pytest.raises(Unavailable, match="interrupted"):
                await anext(stream)
        assert closed.is_set() and len(chat.receipts) == 1
        expected = {
            "cancel": "cancelled",
            "close": "cancelled",
            "complete": "completed",
        }.get(mode, "interrupted")
        assert chat.receipts[0]["reason"] == expected

    asyncio.run(asyncio.wait_for(run(), 2))


def test_no_local_redirect_or_hosted_local_inventory():
    bad = binding().model_dump()
    bad["inventory"][0]["url"] = "https://hosted.invalid"
    with pytest.raises(ValueError):
        Binding.model_validate(bad)
    seen = []

    def redirect(request):
        seen.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://hosted.invalid"})

    with pytest.raises(Unavailable):
        asyncio.run(
            BoundChat(binding(), transport=httpx.MockTransport(redirect)).chat(MESSAGES)
        )
    assert seen == ["127.0.0.1"]


def test_credential_failure_is_redacted_before_any_send():
    def unavailable(name):
        raise KeyError(PRIVATE)

    chat = BoundChat(binding(), credential=unavailable)
    with pytest.raises(Unavailable) as error:
        asyncio.run(chat.chat(MESSAGES))
    assert PRIVATE not in str(error.value) and not chat.receipts


def test_binding_explanation_for_authorized_fallback(tmp_path):
    grant = binding(local_only=False)
    snapshot = tmp_path / "binding.json"
    snapshot.write_text(grant.model_dump_json())
    app = typer.Typer()
    app.add_typer(route_app, name="route")
    result = CliRunner().invoke(
        app, ["route", "explain", "fast", "--binding", str(snapshot), "--json"]
    )
    assert json.loads(result.stdout)["eligible"] == ["local", "groq"]
