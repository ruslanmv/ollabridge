"""Gateway overhead: the same chat request sent directly to Ollama and
through OllaBridge, at several concurrency levels.

Writes every sample, a summary per series and the environment to a JSON file.
Nothing is published from here: the numbers are only as good as the machine
they were measured on, so the raw file is the result.

Examples:
  # Deterministic, no model needed (what CI runs):
  python benchmarks/gateway_overhead.py --fake --requests 200 --out results.json
  # Against a real Ollama:
  python benchmarks/gateway_overhead.py --ollama http://127.0.0.1:11434 --model llama3.2:1b
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gateway import free_port, gateway

PROMPT = [{"role": "user", "content": "Reply with exactly: OK"}]


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(samples: list[dict]) -> dict:
    ok = [s["ms"] for s in samples if s["ok"]]
    return {
        "requests": len(samples), "ok": len(ok), "errors": len(samples) - len(ok),
        "mean_ms": round(statistics.fmean(ok), 3) if ok else None,
        "p50_ms": round(_pct(ok, 0.50), 3) if ok else None,
        "p95_ms": round(_pct(ok, 0.95), 3) if ok else None,
        "p99_ms": round(_pct(ok, 0.99), 3) if ok else None,
        "max_ms": round(max(ok), 3) if ok else None,
    }


async def run_series(client: httpx.AsyncClient, url: str, body: dict, headers: dict,
                     requests: int, concurrency: int) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)
    samples: list[dict] = []

    async def one(i: int) -> None:
        async with sem:
            t0 = time.perf_counter()
            try:
                r = await client.post(url, json=body, headers=headers)
                ok = r.status_code == 200
                status = r.status_code
            except httpx.HTTPError as exc:
                ok, status = False, type(exc).__name__
            samples.append({"i": i, "ms": (time.perf_counter() - t0) * 1000, "ok": ok, "status": status})

    await asyncio.gather(*(one(i) for i in range(requests)))
    return sorted(samples, key=lambda s: s["i"])


def _code_under_test_commit() -> str | None:
    """The git commit of the OllaBridge package that is installed and running,
    not of this benchmark folder (they differ when measuring another version)."""
    try:
        import ollabridge

        cwd = Path(ollabridge.__file__).resolve().parent
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=False, cwd=cwd).stdout.strip()
        return out or None
    except (ImportError, OSError):
        return None


def environment(mode: str, ollama: str, model: str) -> dict:
    commit = _code_under_test_commit()
    try:
        version = metadata.version("ollabridge")
    except metadata.PackageNotFoundError:
        version = None
    return {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "ollabridge_version": version, "git_commit": commit,
        "python": platform.python_version(), "platform": platform.platform(),
        "machine": platform.machine(), "cpu_count": os.cpu_count(),
        "upstream_mode": mode, "upstream_url": ollama if mode == "ollama" else "fake",
        "model": model,
    }


async def main_async(args) -> dict:
    fake = None
    if args.fake:
        from fake_ollama import MODEL, serve

        port = free_port()
        fake = serve(port, delay_ms=args.fake_delay_ms)
        ollama, model, mode = f"http://127.0.0.1:{port}", MODEL, "fake"
    else:
        ollama, model, mode = args.ollama.rstrip("/"), args.model, "ollama"

    # The same generation cap on both paths: the gateway turns max_tokens into
    # Ollama's options.num_predict, so the direct call must ask for the same.
    max_tokens = 8
    direct_body = {"model": model, "messages": PROMPT, "stream": False,
                   "options": {"num_predict": max_tokens}}
    gw_body = {"model": model, "messages": PROMPT, "stream": False, "max_tokens": max_tokens}
    results = {"environment": environment(mode, ollama, model),
               "settings": {"requests": args.requests, "warmup": args.warmup,
                            "concurrency": args.concurrency, "fake_delay_ms": args.fake_delay_ms},
               "series": []}
    try:
        with gateway(ollama, model) as (base, key, _home, _log):
            auth = {"Authorization": f"Bearer {key}"}
            limits = httpx.Limits(max_connections=max(args.concurrency), max_keepalive_connections=max(args.concurrency))
            async with httpx.AsyncClient(timeout=args.timeout, limits=limits, trust_env=False) as client:
                targets = [("direct", f"{ollama}/api/chat", direct_body, {}),
                           ("gateway", f"{base}/v1/chat/completions", gw_body, auth)]
                for name, url, body, headers in targets:  # warm both paths
                    await run_series(client, url, body, headers, args.warmup, 1)
                for c in args.concurrency:
                    for name, url, body, headers in targets:
                        samples = await run_series(client, url, body, headers, args.requests, c)
                        results["series"].append({"path": name, "concurrency": c,
                                                  "summary": summarize(samples), "samples": samples})
    finally:
        if fake:
            fake.shutdown()

    by = {(s["path"], s["concurrency"]): s["summary"] for s in results["series"]}
    results["overhead"] = [
        {"concurrency": c,
         "p50_ms": _diff(by[("gateway", c)]["p50_ms"], by[("direct", c)]["p50_ms"]),
         "p95_ms": _diff(by[("gateway", c)]["p95_ms"], by[("direct", c)]["p95_ms"])}
        for c in args.concurrency
    ]
    return results


def _diff(a, b):
    return None if a is None or b is None else round(a - b, 3)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--fake", action="store_true", help="use the bundled fake Ollama (no model)")
    src.add_argument("--ollama", help="a real Ollama base URL, e.g. http://127.0.0.1:11434")
    ap.add_argument("--model", default="", help="model name (required with --ollama)")
    ap.add_argument("--requests", type=int, default=200, help="requests per series")
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 8])
    ap.add_argument("--fake-delay-ms", type=float, default=0.0)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--out", default="gateway_overhead.json")
    args = ap.parse_args()
    if args.ollama and not args.model:
        ap.error("--model is required with --ollama")

    results = asyncio.run(main_async(args))
    Path(args.out).write_text(json.dumps(results, indent=2))
    print(f"{'path':8} {'conc':>4} {'ok':>5} {'p50 ms':>9} {'p95 ms':>9} {'p99 ms':>9}")
    for s in results["series"]:
        m = s["summary"]
        print(f"{s['path']:8} {s['concurrency']:>4} {m['ok']:>5} {m['p50_ms']!s:>9} {m['p95_ms']!s:>9} {m['p99_ms']!s:>9}")
    for o in results["overhead"]:
        print(f"gateway overhead @ concurrency {o['concurrency']}: p50 +{o['p50_ms']} ms, p95 +{o['p95_ms']} ms")
    print(f"raw results: {args.out}")
    errors = sum(s["summary"]["errors"] for s in results["series"])
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
