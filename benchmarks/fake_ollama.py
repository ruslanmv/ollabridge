"""A minimal, deterministic stand-in for Ollama, for benchmarks, CI and end-to-end tests.

It implements what the OllaBridge gateway and the Cloud call: the Ollama API
(``/api/tags``, ``/api/version``, ``/api/chat``, ``/api/embeddings``) and the
OpenAI-compatible subset (``/v1/models``, ``/v1/chat/completions``). It answers
with fixed content after an optional delay, so with no model and no network it
isolates the gateway's own overhead and gives the same answer on every machine.

For end-to-end tests (ECO-005) it can also:

- carry an instance ``name`` that appears in every answer, so a test can see
  which machine replied;
- serve a chosen ``model`` id;
- stream (NDJSON for ``/api/chat``, SSE for ``/v1/chat/completions``);
- stop after the first streamed chunk (``die_after_first_chunk``);
- record every request it receives (``log``), so a test can prove a prompt
  never reached it.

Run standalone:
  python benchmarks/fake_ollama.py --port 11500 --delay-ms 0
  python benchmarks/fake_ollama.py --port 11501 --name A --model fake-a --log /tmp/a.jsonl
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL = "bench-model:latest"
REPLY = "OK"


def reply_for(name: str | None) -> str:
    """The fixed answer: ``OK`` for benchmarks, ``OK from <name>`` for named instances."""
    return f"{REPLY} from {name}" if name else REPLY


def make_handler(
    delay_s: float,
    *,
    name: str | None = None,
    model: str = MODEL,
    log: Path | None = None,
    die_after_first_chunk: bool = False,
):
    answer = reply_for(name)
    log_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep benchmark output clean
            pass

        def setup(self):
            super().setup()
            # Without TCP_NODELAY a response split into header and body writes
            # waits ~40 ms for a delayed ACK, which would swamp what we measure.
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def _record(self, body: dict | None) -> None:
            if log is None:
                return
            entry = {"t": time.time(), "method": self.command, "path": self.path, "body": body}
            with log_lock, log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode()
            head = (f"HTTP/1.1 {status} {'OK' if status == 200 else 'Not Found'}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode()
            self.wfile.write(head + body)  # one write: headers and body together

        def _stream(self, content_type: str, chunks: list[bytes]) -> None:
            """Send chunks with chunked transfer encoding, then end the response
            (or drop the connection after the first chunk)."""
            self.wfile.write(
                (f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n"
                 "Transfer-Encoding: chunked\r\n\r\n").encode()
            )
            for i, chunk in enumerate(chunks):
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                if die_after_first_chunk and i == 0:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
            self.wfile.write(b"0\r\n\r\n")

        def do_GET(self):
            self._record(None)
            if self.path.startswith("/api/tags"):
                self._json({"models": [{"name": model, "model": model, "size": 1, "details": {}}]})
            elif self.path.startswith("/api/version"):
                self._json({"version": "0.0.0-fake"})
            elif self.path.startswith("/v1/models"):
                self._json({"object": "list", "data": [{"id": model, "object": "model", "owned_by": "fake"}]})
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
            self._record(req)
            if delay_s:
                time.sleep(delay_s)
            stream = bool(req.get("stream"))
            if self.path.startswith("/api/chat"):
                if stream:
                    words = answer.split(" ")
                    lines = [
                        json.dumps({"model": req.get("model", model), "created_at": "2026-01-01T00:00:00Z",
                                    "message": {"role": "assistant",
                                                "content": (w if i == 0 else " " + w)},
                                    "done": False}).encode() + b"\n"
                        for i, w in enumerate(words)
                    ]
                    lines.append(json.dumps({"model": req.get("model", model), "done": True,
                                             "done_reason": "stop", "message": {"role": "assistant", "content": ""},
                                             "prompt_eval_count": 8, "eval_count": len(words)}).encode() + b"\n")
                    self._stream("application/x-ndjson", lines)
                    return
                self._json({
                    "model": req.get("model", model),
                    "created_at": "2026-01-01T00:00:00Z",
                    "message": {"role": "assistant", "content": answer},
                    "done": True, "done_reason": "stop",
                    "prompt_eval_count": 8, "eval_count": 1,
                })
            elif self.path.startswith("/v1/chat/completions"):
                cid = f"chatcmpl-fake-{int(time.time() * 1000)}"
                if stream:
                    words = answer.split(" ")
                    events = [
                        b"data: " + json.dumps({
                            "id": cid, "object": "chat.completion.chunk", "model": req.get("model", model),
                            "choices": [{"index": 0, "delta": {"content": (w if i == 0 else " " + w)},
                                         "finish_reason": None}]}).encode() + b"\n\n"
                        for i, w in enumerate(words)
                    ]
                    events.append(b"data: " + json.dumps({
                        "id": cid, "object": "chat.completion.chunk", "model": req.get("model", model),
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}).encode() + b"\n\n")
                    events.append(b"data: [DONE]\n\n")
                    self._stream("text/event-stream", events)
                    return
                self._json({
                    "id": cid, "object": "chat.completion", "created": int(time.time()),
                    "model": req.get("model", model),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": answer},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9},
                })
            elif self.path.startswith("/api/embeddings") or self.path.startswith("/api/embed"):
                self._json({"embedding": [0.0] * 8, "embeddings": [[0.0] * 8]})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(
    port: int,
    delay_ms: float = 0.0,
    *,
    name: str | None = None,
    model: str = MODEL,
    log: Path | str | None = None,
    die_after_first_chunk: bool = False,
) -> ThreadingHTTPServer:
    """Start the fake server in a daemon thread and return it (``.shutdown()`` to stop)."""
    handler = make_handler(
        delay_ms / 1000.0, name=name, model=model,
        log=Path(log) if log else None, die_after_first_chunk=die_after_first_chunk,
    )
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=11500)
    ap.add_argument("--delay-ms", type=float, default=0.0)
    ap.add_argument("--name", default=None, help="instance name shown in every answer")
    ap.add_argument("--model", default=MODEL, help="model id this instance serves")
    ap.add_argument("--log", default=None, help="append every request to this JSONL file")
    ap.add_argument("--die-after-first-chunk", action="store_true",
                    help="drop the connection after the first streamed chunk")
    args = ap.parse_args()
    handler = make_handler(
        args.delay_ms / 1000.0, name=args.name, model=args.model,
        log=Path(args.log) if args.log else None, die_after_first_chunk=args.die_after_first_chunk,
    )
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"fake ollama on http://127.0.0.1:{args.port} (model {args.model}, name {args.name})", flush=True)
    srv.serve_forever()
