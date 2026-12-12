"""The benchmark harness must be able to fail: its detectors are tested here.

A privacy check that cannot see a leaked prompt, or an outbound connection,
would pass forever and prove nothing.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))

import _gateway
import fake_ollama
import gateway_overhead
import privacy_check


def test_canary_is_found_in_text_and_in_a_sqlite_database(tmp_path):
    canary = b"CANARY-0123456789abcdef"
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_bytes(b"request " + canary + b" done")
    db = sqlite3.connect(tmp_path / "data.db")
    db.execute("create table t (x text)")
    db.execute("insert into t values (?)", (canary.decode(),))
    db.commit()
    db.close()
    (tmp_path / "clean.txt").write_text("nothing here")
    assert sorted(privacy_check.find_canary(tmp_path, canary)) == ["data.db", "logs/app.log"]


def test_proxy_trap_records_an_outbound_attempt():
    trap = privacy_check.ProxyTrap()
    try:
        with pytest.raises(httpx.HTTPError):
            httpx.get("http://telemetry.example.invalid/ping", proxy=f"http://127.0.0.1:{trap.port}", timeout=3)
        for _ in range(50):
            if trap.attempts:
                break
            import time
            time.sleep(0.05)
        assert trap.attempts and "telemetry.example.invalid" in trap.attempts[0]
    finally:
        trap.close()


def test_fake_ollama_answers_what_the_gateway_calls():
    port = gateway_overhead.free_port()
    server = fake_ollama.serve(port)
    try:
        base = f"http://127.0.0.1:{port}"
        tags = httpx.get(f"{base}/api/tags", trust_env=False).json()
        assert tags["models"][0]["name"] == fake_ollama.MODEL
        chat = httpx.post(f"{base}/api/chat", trust_env=False,
                          json={"model": fake_ollama.MODEL, "messages": [], "stream": False}).json()
        assert chat["message"]["content"] == fake_ollama.REPLY and chat["done"] is True
    finally:
        server.shutdown()


def test_percentiles_and_summary():
    samples = [{"ms": float(v), "ok": True} for v in range(1, 101)] + [{"ms": 0.0, "ok": False}]
    summary = gateway_overhead.summarize(samples)
    assert (summary["requests"], summary["ok"], summary["errors"]) == (101, 100, 1)
    assert summary["p50_ms"] == pytest.approx(50.5)
    assert summary["p99_ms"] == pytest.approx(99.01)
    assert gateway_overhead.summarize([])["p50_ms"] is None


def test_gateway_state_stays_inside_the_throwaway_home(tmp_path, monkeypatch):
    """Exported OLLABRIDGE_HOME / DATA_DIR / DATABASE_URL must not leak through."""
    monkeypatch.setenv("OLLABRIDGE_HOME", "/home/someone/.ollabridge")
    monkeypatch.setenv("DATA_DIR", "/srv/real-data")
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod/db")
    env = _gateway.isolated_env(tmp_path, "http://127.0.0.1:1", "m", "k")
    for name in ("OLLABRIDGE_HOME", "DATA_DIR"):
        assert env[name].startswith(str(tmp_path)), name
    assert env["DATABASE_URL"] == f"sqlite:///{tmp_path / '.ollabridge' / 'ollabridge.sqlite'}"
    assert env["HOME"] == str(tmp_path)


def test_fake_ollama_named_instance_streams_and_logs(tmp_path):
    """The ECO-005 options: instance name, model id, streaming and a request log."""
    port = gateway_overhead.free_port()
    log = tmp_path / "requests.jsonl"
    server = fake_ollama.serve(port, name="A", model="fake-a", log=log)
    try:
        base = f"http://127.0.0.1:{port}"
        assert httpx.get(f"{base}/api/tags").json()["models"][0]["name"] == "fake-a"
        chat = httpx.post(f"{base}/api/chat", json={"model": "fake-a", "messages": [], "stream": False}).json()
        assert chat["message"]["content"] == "OK from A"

        lines = httpx.post(f"{base}/api/chat", json={"model": "fake-a", "messages": [], "stream": True}).text
        parts = [json.loads(line) for line in lines.splitlines() if line.strip()]
        assert "".join(p["message"]["content"] for p in parts) == "OK from A"
        assert parts[-1]["done"] is True

        sse = httpx.post(f"{base}/v1/chat/completions",
                         json={"model": "fake-a", "messages": [], "stream": True}).text
        assert sse.rstrip().endswith("data: [DONE]")
        oai = httpx.post(f"{base}/v1/chat/completions", json={"model": "fake-a", "messages": []}).json()
        assert oai["choices"][0]["message"]["content"] == "OK from A"

        logged = [json.loads(line) for line in log.read_text().splitlines()]
        assert [e["path"] for e in logged] == ["/api/tags", "/api/chat", "/api/chat",
                                               "/v1/chat/completions", "/v1/chat/completions"]
    finally:
        server.shutdown()


def test_fake_ollama_can_die_after_the_first_chunk():
    port = gateway_overhead.free_port()
    server = fake_ollama.serve(port, name="A", die_after_first_chunk=True)
    try:
        with pytest.raises(httpx.HTTPError):
            httpx.post(f"http://127.0.0.1:{port}/api/chat",
                       json={"model": "m", "messages": [], "stream": True}).read()
    finally:
        server.shutdown()
