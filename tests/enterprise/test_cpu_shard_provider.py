"""CPU Shard LLM: your own CPU cluster as an OllaBridge provider.

cpu-shard-llm (https://github.com/ruslanmv/cpu-shard-llm) serves one open
model across CPU-only hosts behind ``/v1/models`` and ``/v1/chat/completions``.
Its address and key belong to the user: ``CPU_SHARD_BASE_URL`` and
``CPU_SHARD_API_KEY``, or a "CPU Shard LLM" entry in the Sources UI.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import threading

import pytest

from ollabridge.addons.providers.services.provider_loader import load_aliases, load_provider_seed
from ollabridge.addons.providers.services.provider_seeder import _create_adapter
from ollabridge.provider_ops import set_secret
from ollabridge.providers_meta import PROVIDER_CATALOG, ProviderRecord, upsert_record

KEY = "cpu-shard-test-key-0123456789"


@pytest.fixture(autouse=True)
def _no_cluster_env(monkeypatch):
    monkeypatch.delenv("CPU_SHARD_BASE_URL", raising=False)
    monkeypatch.delenv("CPU_SHARD_API_KEY", raising=False)


def _seed():
    return {p.id: p for p in load_provider_seed()}["cpu-shard"]


def test_seed_alias_and_sources_catalog():
    config = _seed()
    assert config.kind == "openai_compatible"
    assert config.category.value == "local"
    assert (config.base_url_env, config.credential_env) == ("CPU_SHARD_BASE_URL", "CPU_SHARD_API_KEY")
    assert config.timeout_s == 600
    assert list(config.models) == ["cpu-mesh"]
    aliases = load_aliases()
    assert [(c.provider, c.model) for c in aliases["cpu-shard"]] == [("cpu-shard", "cpu-mesh")]
    for name, candidates in aliases.items():
        if name != "cpu-shard":
            assert "cpu-shard" not in {c.provider for c in candidates}, name
    spec = PROVIDER_CATALOG["cpu-shard"]
    assert spec.env_var == "CPU_SHARD_API_KEY" and spec.models_path == "/v1/models"


def test_inert_until_configured():
    adapter = _create_adapter(_seed())
    assert adapter.has_credential is False
    assert adapter.base_url == ""


def test_environment_configures_it(monkeypatch):
    monkeypatch.setenv("CPU_SHARD_BASE_URL", "https://owner-cpu-shard-pipe-0.hf.space/")
    monkeypatch.setenv("CPU_SHARD_API_KEY", KEY)
    adapter = _create_adapter(_seed())
    assert adapter.base_url == "https://owner-cpu-shard-pipe-0.hf.space"
    assert adapter._chat_url() == "https://owner-cpu-shard-pipe-0.hf.space/v1/chat/completions"
    assert adapter.timeout == 600.0
    assert adapter.has_credential is True


def test_a_sources_entry_configures_it():
    upsert_record(ProviderRecord(name="cpu-shard", kind="cpu-shard", base_url="http://192.168.1.10:8090/"))
    set_secret("cpu-shard", KEY)
    adapter = _create_adapter(_seed())
    assert adapter.base_url == "http://192.168.1.10:8090"
    assert adapter.api_key == KEY


def test_environment_wins_over_sources(monkeypatch):
    upsert_record(ProviderRecord(name="cpu-shard", kind="cpu-shard", base_url="http://old-host:8090"))
    monkeypatch.setenv("CPU_SHARD_BASE_URL", "http://new-host:8090")
    assert _create_adapter(_seed()).base_url == "http://new-host:8090"


class _Cluster(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list = []

    def log_message(self, *args):
        pass

    def _reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._reply(401, {"error": {"message": "invalid API key"}})
        self._reply(200, {"object": "list", "data": [{"id": "cpu-mesh", "object": "model"}]})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._reply(401, {"error": {"message": "invalid API key"}})
        type(self).seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self._reply(200, {"id": "chatcmpl-1", "object": "chat.completion", "model": "cpu-mesh",
                          "choices": [{"index": 0, "finish_reason": "stop",
                                       "message": {"role": "assistant", "content": "Rayleigh scattering."}}],
                          "usage": {"prompt_tokens": 14, "completion_tokens": 4, "total_tokens": 18}})


def test_chat_and_health_against_a_cluster(monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Cluster)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("CPU_SHARD_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CPU_SHARD_API_KEY", KEY)
        adapter = _create_adapter(_seed())

        async def run():
            return (await adapter.health_check(), await adapter.list_models(),
                    await adapter.chat("cpu-mesh", [{"role": "user", "content": "Why is the sky blue?"}],
                                       max_tokens=8, temperature=0))

        healthy, models, reply = asyncio.run(run())
        assert healthy is True
        assert [m["id"] for m in models] == ["cpu-mesh"]
        assert reply["choices"][0]["message"]["content"] == "Rayleigh scattering."
        assert _Cluster.seen[-1]["model"] == "cpu-mesh"
    finally:
        server.shutdown()
        server.server_close()
