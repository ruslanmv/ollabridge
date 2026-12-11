"""Start an isolated OllaBridge gateway for a benchmark run."""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def isolated_env(home: Path, ollama_url: str, model: str, api_key: str,
                 extra_env: dict | None = None) -> dict:
    """The gateway's environment, with every state location inside ``home``.

    Changing HOME alone is not enough: OLLABRIDGE_HOME, DATA_DIR and
    DATABASE_URL take precedence over it, so a developer's exported values
    would make the benchmark read real configuration and write into real
    databases (where the privacy check would not look).
    """
    state = home / ".ollabridge"
    return {
        **os.environ,
        "HOME": str(home),
        "OLLABRIDGE_HOME": str(state),
        "DATA_DIR": str(state),
        "DATABASE_URL": f"sqlite:///{state / 'ollabridge.sqlite'}",
        "OLLAMA_BASE_URL": ollama_url,
        "DEFAULT_MODEL": model,
        "API_KEYS": api_key,
        "AUTH_MODE": "required",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        **(extra_env or {}),
    }


@contextmanager
def gateway(ollama_url: str, model: str, *, extra_env: dict | None = None):
    """Run ``ollabridge start --no-setup`` against ``ollama_url`` in a throwaway HOME.

    Yields ``(base_url, api_key, home, log_path)``. The process and its HOME are
    removed afterwards, so runs never read or leave user configuration.
    """
    home = Path(tempfile.mkdtemp(prefix="ollabridge-bench-"))
    port = free_port()
    api_key = f"bench-{secrets.token_urlsafe(16)}"
    env = isolated_env(home, ollama_url, model, api_key, extra_env)
    log_path = home / "gateway.log"
    log = log_path.open("w")
    proc = subprocess.Popen(
        ["ollabridge", "start", "--no-setup", "--no-open", "--port", str(port)],
        env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"gateway exited early:\n{log_path.read_text()[-2000:]}")
            try:
                if httpx.get(f"{base}/health", timeout=2, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("gateway did not become healthy within 60 s")
            time.sleep(0.25)
        yield base, api_key, home, log_path
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
