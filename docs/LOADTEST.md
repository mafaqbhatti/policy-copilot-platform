# Load test (dev adapters, NOT production)

Command: `python scripts/loadtest.py --requests 600 --concurrency 20 --out docs/loadtest.json`
(and `--requests 200 --concurrency 1 --out docs/loadtest_c1.json`). Raw results are the two JSON files.

## What was measured
The full request path (policy, guardrails, retrieval, audit, SQL, SSE framing) in one process, over an
in-process ASGI transport, on **SQLite**, the **keyword demo model** (instant, no network), no cache,
limits switched off, 50 simulated users in one tenant, the 15-document sample corpus. Machine: 2 CPU
cores, Python 3.12.3, Linux x86_64. Each run is preceded by 30 discarded warm-up requests.

| endpoint | concurrency | requests | req/s | p50 ms | p95 ms | p99 ms | status codes |
|---|---|---|---|---|---|---|---|
| chat | 1 (service time) | 200 | 127.9 | 7.8 | 9.5 | 11.0 | {'200': 200} |
| stream | 1 (service time) | 200 | 73.3 | 14.0 | 18.4 | 21.6 | {'200': 200} |
| agent | 1 (service time) | 200 | 46.7 | 19.9 | 26.7 | 36.6 | {'200': 200} |
| chat | 20 | 600 | 91.5 | 212.6 | 322.2 | 374.5 | {'200': 600} |
| stream | 20 | 600 | 59.2 | 325.1 | 482.4 | 575.2 | {'200': 600} |
| agent | 20 | 600 | 44.0 | 405.5 | 713.4 | 1177.8 | {'200': 600} |

## How to read these numbers
- With concurrency 1 the figures are the platform's own overhead per request: about 8 ms for
  `/v1/chat`, 14 ms for the stream, 20 ms for an agent run with one tool call.
- With 20 concurrent clients throughput does not grow (about 90 req/s for chat): the single process
  is CPU bound, so extra concurrency only adds queueing. Latency then rises roughly in proportion
  (20 clients / 90 req/s is about 220 ms), which is what p50 shows. Scale by adding replicas, not clients.
- Every request returned 200 (no errors, no timeouts) in all phases.
- A real deployment adds model latency (typically hundreds of milliseconds to seconds per call, which
  dominates these figures), PostgreSQL round trips, network hops, and cache hits that skip the model.
  None of that is measured here.

## What this does not show
- Production capacity, PostgreSQL behaviour under load, Redis cache or limiter cost, multi-replica
  scaling, or behaviour with a real provider (rate limits, retries, breaker trips).
- Run-to-run variation: a second run on the same machine differed by about 5 to 15 percent in
  throughput and more in p99. Treat differences under about 20 percent as noise.
- The agent phase uses one read-only tool call. Approval flows and writes are not load tested.
