# Benchmarks

Reproducible measurements of what OllaBridge itself costs, and checks of what
it promises. Everything here runs on one machine with no accounts. The raw
JSON a run writes is the result: numbers depend on the hardware, so compare
runs from the same machine, and never publish a figure without its raw file.

## What is measured

| Benchmark | Command | Gates CI? |
|---|---|---|
| Privacy: a canary prompt is not persisted, and no outbound connections are made in local mode | `python benchmarks/privacy_check.py` | yes |
| Gateway overhead: the same chat request sent directly to Ollama and through the gateway, at several concurrency levels | `python benchmarks/gateway_overhead.py --fake` | no (latency on shared runners is noisy; it fails only on request errors) |

Both start their own gateway (`ollabridge start --no-setup`) in a throwaway
`HOME`, on a free port, with a generated API key, and remove it afterwards.

### `--fake` vs a real Ollama
`benchmarks/fake_ollama.py` answers the endpoints the gateway calls
(`/api/tags`, `/api/chat`, `/api/embeddings`) in well under a millisecond,
with fixed content. That isolates the gateway's own overhead and gives the
same answer on every machine. To include model time:

```bash
python benchmarks/gateway_overhead.py --ollama http://127.0.0.1:11434 --model llama3.2:1b --requests 100
```

### Method
- Warm-up requests on both paths first (default 20), then N requests per
  series (default 200) at each concurrency level.
- Each sample is wall-clock time for one non-streaming request, measured with
  `time.perf_counter()` from a client on the same machine.
- Reported: p50, p95, p99, mean, max, error count, and the overhead (gateway
  minus direct) at p50 and p95. The JSON also holds every sample and the
  environment: OllaBridge version, commit of the code under test, Python,
  platform, CPU count.
- Compare versions by running both, back to back, at least three times each,
  and comparing medians across trials.

## Results: gateway performance work, 2026-12-11

Fake upstream, 300 requests × 3 trials per version, run back to back on one
machine (Linux container, 4 vCPU, Python 3.13). `before` is `ultimate`
`81e7f04`, `after` is the performance commit. Medians across trials, in
milliseconds. Per-trial data: `docs/evidence/2026-12-11-gateway-performance.json`.

| Concurrency | Metric | Before | After | Change |
|---|---|---|---|---|
| 1 | p50 | 16.0 | 6.1 | 2.6× faster |
| 1 | p95 | 24.6 | 7.8 | 3.1× faster |
| 1 | p99 | 29.3 | 9.5 | 3.1× faster |
| 8 | p50 | 123.1 | 41.0 | 3.0× faster |
| 8 | p95 | 146.3 | 51.7 | 2.8× faster |
| 8 | p99 | 183.6 | 111.9 | 1.6× faster |

These are the gateway's own costs against an instant upstream. With a real
model the model dominates, so the end-to-end gain is smaller in proportion;
under concurrent load, a gateway that no longer serializes requests is what
matters.

What changed, found with a sampling profiler (py-spy) under 8-way load:
1. **One pooled HTTP client per event loop** for Ollama calls, instead of one
   per request. Each new client built an SSL context (loading the CA bundle)
   and opened a new TCP connection: about half the gateway's CPU.
2. **SQLite telemetry:** WAL with `synchronous=NORMAL` (no fsync per commit,
   still atomic), and connections closed deterministically. The writes run in
   a worker thread, so a slow disk never stalls the event loop.
3. **Pure ASGI middleware** for request IDs, size limits and inbound rate
   limits, instead of `@app.middleware("http")`, which adds a task group and
   stream per request.
4. **`sniffio` declared as a dependency:** httpcore imports it on every
   request, and when it was missing the failing import searched the
   filesystem each time.

Privacy check on the same build: the canary prompt was not found in any file
the gateway wrote, and no outbound connection was attempted.

## Not yet measured (protocol)

These need the cloud relay or a second machine, and run only with the
maintainer's approval:

- **Remote relay latency:** the same request through
  `OllaBridge Cloud → relay → local node → Ollama` versus local. Report p50/p95
  and the added hop latency, with the relay region and the client region.
- **Reconnect:** time from a dropped relay WebSocket to the node serving again
  (kill the connection, measure until the first successful request). Report
  the distribution over at least 20 drops, and requests lost during the gap.
- **Streaming:** time to first token and tokens per second through the
  gateway versus directly, with a real model.
