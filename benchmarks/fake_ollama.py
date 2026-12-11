"""A minimal, deterministic stand-in for Ollama, for benchmarks and CI.

It implements only what the OllaBridge gateway calls (``/api/tags``,
``/api/version``, ``/api/chat``, ``/api/embeddings``) and answers with fixed
content after an optional delay. With no model and no network it isolates the
gateway's own overhead, and it gives the same answer on every machine.

Run standalone:  python benchmarks/fake_ollama.py --port 11500 --delay-ms 0
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "bench-model:latest"
REPLY = "OK"


def make_handler(delay_s: float):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep benchmark output clean
            pass

        def setup(self):
            super().setup()
            # Without TCP_NODELAY a response split into header and body writes
            # waits ~40 ms for a delayed ACK, which would swamp what we measure.
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode()
            head = (f"HTTP/1.1 {status} {'OK' if status == 200 else 'Not Found'}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode()
            self.wfile.write(head + body)  # one write: headers and body together

        def do_GET(self):
            if self.path.startswith("/api/tags"):
                self._json({"models": [{"name": MODEL, "model": MODEL, "size": 1, "details": {}}]})
            elif self.path.startswith("/api/version"):
                self._json({"version": "0.0.0-fake"})
            elif self.path in ("/", ""):
                body = b"Ollama is running"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(length) or b"{}")
            if delay_s:
                time.sleep(delay_s)
            if self.path.startswith("/api/chat"):
                self._json({
                    "model": req.get("model", MODEL),
                    "created_at": "2026-01-01T00:00:00Z",
                    "message": {"role": "assistant", "content": REPLY},
                    "done": True, "done_reason": "stop",
                    "prompt_eval_count": 8, "eval_count": 1,
                })
            elif self.path.startswith("/api/embeddings") or self.path.startswith("/api/embed"):
                self._json({"embedding": [0.0] * 8, "embeddings": [[0.0] * 8]})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(port: int, delay_ms: float = 0.0) -> ThreadingHTTPServer:
    """Start the fake server in a daemon thread and return it (``.shutdown()`` to stop)."""
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(delay_ms / 1000.0))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=11500)
    ap.add_argument("--delay-ms", type=float, default=0.0)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.delay_ms / 1000.0))
    print(f"fake ollama on http://127.0.0.1:{args.port} (model {MODEL})")
    srv.serve_forever()
