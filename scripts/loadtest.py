"""Load test on the DEV adapters: SQLite, in-memory limits, demo model, in-process ASGI.

Numbers describe this code on this machine with a stand-in model that answers instantly. They are
NOT production numbers: no network, no real model latency, no Postgres, no multiple replicas.
They are useful for spotting regressions in the platform's own overhead (retrieval, guardrails,
policy, audit, SQL) and for finding where the dev stack saturates.

    python scripts/loadtest.py --requests 600 --concurrency 20 --out docs/loadtest.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aiplatform.bootstrap import build_app  # noqa: E402
from aiplatform.cli import seed_demo  # noqa: E402
from aiplatform.config import Settings  # noqa: E402

QUESTIONS = [
    "How many days of annual leave do I get?",
    "How do I reset my VPN password?",
    "What is the parental leave policy?",
    "Can I work remotely from another country?",
    "How do I request a new laptop?",
    "What is the expense reimbursement limit for travel?",
]


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


async def worker(
    c: httpx.AsyncClient, jobs: asyncio.Queue[int], kind: str, out: list[tuple[float, int]]
) -> None:
    while True:
        try:
            i = jobs.get_nowait()
        except asyncio.QueueEmpty:
            return
        who = {"x-tenant-id": "acme", "x-user-id": f"user{i % 50}", "x-roles": "employee"}
        started = time.perf_counter()
        if kind == "chat":
            r = await c.post(
                "/v1/chat", json={"message": QUESTIONS[i % len(QUESTIONS)]}, headers=who
            )
        elif kind == "agent":
            r = await c.post("/v1/agent/runs", json={"message": "Show ticket T-1"}, headers=who)
        else:
            async with c.stream(
                "POST",
                "/v1/chat/stream",
                json={"message": QUESTIONS[i % len(QUESTIONS)]},
                headers=who,
            ) as r:
                async for _ in r.aiter_bytes():
                    pass
        out.append((time.perf_counter() - started, r.status_code))


async def run_phase(app: Any, kind: str, requests: int, concurrency: int) -> dict[str, Any]:
    jobs: asyncio.Queue[int] = asyncio.Queue()
    for i in range(requests):
        jobs.put_nowait(i)
    results: list[tuple[float, int]] = []
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", timeout=60) as c:
        started = time.perf_counter()
        await asyncio.gather(*(worker(c, jobs, kind, results) for _ in range(concurrency)))
        wall = time.perf_counter() - started
    lat = [r[0] * 1000 for r in results]
    codes: dict[str, int] = {}
    for _, code in results:
        codes[str(code)] = codes.get(str(code), 0) + 1
    return {
        "endpoint": kind,
        "requests": requests,
        "concurrency": concurrency,
        "wall_s": round(wall, 2),
        "throughput_rps": round(requests / wall, 1),
        "latency_ms": {
            "mean": round(statistics.fmean(lat), 1),
            "p50": round(pct(lat, 0.50), 1),
            "p95": round(pct(lat, 0.95), 1),
            "p99": round(pct(lat, 0.99), 1),
            "max": round(max(lat), 1),
        },
        "status_codes": codes,
    }


async def main(requests: int, concurrency: int, out: Path | None) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="aip-load-"))
    settings = Settings(
        env="dev",
        llm_provider="demo",
        db_url=f"sqlite:///{tmp / 'load.sqlite3'}",
        ingest_root=ROOT / "evals" / "corpus",
        memory_enabled=False,
        router_enabled=False,
        cache_enabled=False,
        rate_limit_burst=100000,
        rate_limit_per_min=10_000_000,
        tenant_rate_limit_burst=100000,
        tenant_rate_limit_per_min=10_000_000,
        daily_token_quota=0,
        tenant_daily_token_budget=0,
        policy_path=ROOT / "config" / "policy.yaml",
        guardrails_path=ROOT / "config" / "guardrails.yaml",
        tools_manifest_path=ROOT / "config" / "tools" / "tickets.yaml",
        prompts_dir=ROOT / "prompts",
    )
    await seed_demo(settings, ROOT / "evals" / "corpus")
    app = build_app(settings)
    await run_phase(app, "chat", 30, 5)  # warm-up, discarded
    phases = [
        await run_phase(app, kind, requests, concurrency) for kind in ("chat", "stream", "agent")
    ]
    report = {
        "label": "DEV ADAPTERS, NOT PRODUCTION: SQLite, in-process ASGI, instant stand-in model",
        "python": platform.python_version(),
        "machine": f"{platform.system()} {platform.machine()}",
        "phases": phases,
    }
    text = json.dumps(report, indent=2)
    print(text)
    if out:
        await asyncio.to_thread(out.write_text, text + "\n", encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", type=int, default=600)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    asyncio.run(main(a.requests, a.concurrency, a.out))
