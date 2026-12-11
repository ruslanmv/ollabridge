"""Privacy check: does a local gateway keep prompts and stay off the network?

The README promises "no telemetry, no prompt logging" for the local mode.
This checks both claims against a real gateway process:

1. Prompt persistence: a unique canary is sent in a chat request (and
   returned in the reply). Afterwards every file the gateway wrote under its
   isolated HOME, and its log, is searched for the canary, including binary
   files such as SQLite databases.
2. Outbound connections: HTTP(S)_PROXY points at a local trap that records
   every connection attempt. The fake upstream is on localhost (NO_PROXY), so
   any recorded attempt is the gateway reaching out on its own.

Limitation: a client that ignores the proxy variables, or opens raw sockets,
would not be seen by the trap; (1) is unaffected by that.

Exit code 0 means both checks passed. Writes a JSON report with --out.
"""

from __future__ import annotations

import argparse
import json
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gateway import free_port, gateway  # noqa: E402
from fake_ollama import MODEL, serve  # noqa: E402


class ProxyTrap:
    """Accepts connections, records the request line, and closes."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self.port = free_port()
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", self.port))
        self._sock.listen(16)
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    first = conn.recv(4096).split(b"\r\n", 1)[0].decode("latin-1", "replace")
                except OSError:
                    first = "(no request line)"
                self.attempts.append(first)

    def close(self) -> None:
        self._sock.close()


def find_canary(root: Path, canary: bytes) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if path.is_file():
            try:
                if canary in path.read_bytes():
                    hits.append(str(path.relative_to(root)))
            except OSError:
                continue
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--settle-s", type=float, default=3.0,
                    help="seconds to wait after the request so background writers can flush")
    ap.add_argument("--out", default="privacy_check.json")
    args = ap.parse_args()

    canary = f"CANARY-{secrets.token_hex(12)}"
    upstream_port = free_port()
    fake = serve(upstream_port)
    trap = ProxyTrap()
    proxy = f"http://127.0.0.1:{trap.port}"
    env = {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "http_proxy": proxy, "https_proxy": proxy}
    report: dict = {"canary_prefix": canary[:14], "checks": {}}
    try:
        with gateway(f"http://127.0.0.1:{upstream_port}", MODEL, extra_env=env) as (base, key, home, log):
            r = httpx.post(f"{base}/v1/chat/completions", trust_env=False, timeout=30,
                           headers={"Authorization": f"Bearer {key}"},
                           json={"model": MODEL, "max_tokens": 8,
                                 "messages": [{"role": "user", "content": f"Remember {canary}"}]})
            report["request_status"] = r.status_code
            time.sleep(args.settle_s)
            hits = find_canary(home, canary.encode())
            report["checks"]["prompt_not_persisted"] = {"passed": not hits, "files_with_canary": hits}
    finally:
        fake.shutdown()
        trap.close()
    report["checks"]["no_outbound_connections"] = {"passed": not trap.attempts, "attempts": trap.attempts}

    ok = report.get("request_status") == 200 and all(c["passed"] for c in report["checks"].values())
    report["passed"] = ok
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(f"request status: {report.get('request_status')}")
    for name, c in report["checks"].items():
        print(f"{name}: {'PASS' if c['passed'] else 'FAIL'}")
        for k, v in c.items():
            if k != "passed" and v:
                print(f"    {k}: {v}")
    print(f"report: {args.out}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
