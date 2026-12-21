"""Quota-respecting live load ramp as the dedicated `probe` persona.

Measures the initial `/healthz` cold-start time separately from steady-state request latency
(p50, p95, p99, error count) and writes `docs/metrics/loadtest_<YYYY-MM-DD>.json`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROMPTS = (
    "How many days of annual leave do employees receive?",
    "What is the daily meal cap while travelling?",
    "How do I reset my VPN password?",
)


def _pct(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return round(s[0], 2)
    rank = (pct / 100.0) * (len(s) - 1)
    lo, hi = math.floor(rank), math.ceil(rank)
    if lo == hi:
        return round(s[lo], 2)
    w = rank - lo
    return round(s[lo] * (1.0 - w) + s[hi] * w, 2)


def run_live_loadtest(
    api_url: str,
    *,
    requests_count: int = 12,
    concurrency: int = 3,
    stream_requests: int = 5,
    auth_mode: str = "oidc",
    supabase_url: str = "",
    supabase_anon_key: str = "",
    probe_email: str = "probe@demo.policycopilot.local",
    probe_password: str = "",
    out_dir: Path = ROOT / "docs" / "metrics",
    api_client: httpx.Client | None = None,
    supabase_client: httpx.Client | None = None,
) -> tuple[dict[str, Any], Path]:
    if requests_count < 1 or requests_count > 100:
        raise ValueError("requests_count must be between 1 and 100 to respect demo quotas")
    if concurrency < 1 or concurrency > 10:
        raise ValueError("concurrency must be between 1 and 10")

    base = api_url.rstrip("/")
    owns = api_client is None
    http = api_client or httpx.Client(timeout=65.0)
    try:
        # Step 1: measure cold-start wake separately via /healthz
        t_cold = time.perf_counter()
        wake = http.get(f"{base}/healthz")
        wake.raise_for_status()
        cold_start_ms = round((time.perf_counter() - t_cold) * 1000.0, 2)

        # Step 2: authenticate as probe persona
        if auth_mode == "dev_header":
            headers = {
                "X-Tenant-Id": "acme",
                "X-User-Id": "probe-user",
                "X-Roles": "employee,probe",
            }
        else:
            sb_http = supabase_client or http
            tok = sb_http.post(
                f"{supabase_url.rstrip('/')}/auth/v1/token",
                params={"grant_type": "password"},
                headers={"apikey": supabase_anon_key, "Content-Type": "application/json"},
                json={"email": probe_email, "password": probe_password},
            )
            tok.raise_for_status()
            jwt_token = str(tok.json().get("access_token") or "")
            if not jwt_token:
                raise RuntimeError("Supabase returned no access_token for probe user")
            headers = {"Authorization": f"Bearer {jwt_token}"}

        # Step 3: modest concurrent ramp
        latencies: list[float] = []
        errors = 0
        quota_stopped = False

        def one_call(idx: int) -> tuple[float, int]:
            prompt = DEFAULT_PROMPTS[idx % len(DEFAULT_PROMPTS)]
            t0 = time.perf_counter()
            r = http.post(f"{base}/v1/chat", headers=headers, json={"message": prompt})
            return (time.perf_counter() - t0) * 1000.0, r.status_code

        t_ramp = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(one_call, i) for i in range(requests_count)]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    ms, status = fut.result()
                    if status == 429:
                        quota_stopped = True
                        errors += 1
                    elif status >= 400:
                        errors += 1
                    else:
                        latencies.append(ms)
                except Exception:
                    errors += 1
        total_s = round(time.perf_counter() - t_ramp, 3)

        # Step 4: measure streaming TTFT (time to first token frame on /v1/chat/stream)
        ttft_samples: list[float] = []
        for idx in range(max(0, stream_requests)):
            prompt = DEFAULT_PROMPTS[idx % len(DEFAULT_PROMPTS)]
            t_stream = time.perf_counter()
            try:
                with http.stream(
                    "POST", f"{base}/v1/chat/stream", headers=headers, json={"message": prompt}
                ) as resp:
                    if resp.status_code >= 400:
                        if resp.status_code == 429:
                            quota_stopped = True
                        errors += 1
                        continue
                    for line in resp.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw:
                            continue
                        try:
                            evt = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(evt, dict) and evt.get("type") == "token":
                            ttft_samples.append((time.perf_counter() - t_stream) * 1000.0)
                            break
            except Exception:
                errors += 1
    finally:
        if owns:
            http.close()

    now = datetime.now(UTC)
    date_str = now.strftime("%Y-%m-%d")
    report: dict[str, Any] = {
        "date": date_str,
        "generated_at": now.isoformat(),
        "api_url": base,
        "traffic_source": "probe",
        "requests_attempted": requests_count,
        "requests_succeeded": len(latencies),
        "concurrency": concurrency,
        "duration_s": total_s,
        "cold_start_ms": cold_start_ms,
        "latency_ms": {
            "p50": _pct(latencies, 50),
            "p95": _pct(latencies, 95),
            "p99": _pct(latencies, 99),
        },
        "ttft_ms": {
            "n": len(ttft_samples),
            "p50": _pct(ttft_samples, 50),
            "p95": _pct(ttft_samples, 95),
        },
        "error_count": errors,
        "quota_limit_hit": quota_stopped,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"loadtest_{date_str}.json"
    out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report, out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a modest probe-persona load ramp.")
    parser.add_argument("--api-url", default=os.environ.get("LIVE_API_URL", ""))
    parser.add_argument("--requests", type=int, default=12)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--stream-requests", type=int, default=5)
    parser.add_argument("--auth-mode", choices=["oidc", "dev_header"], default="oidc")
    parser.add_argument("--supabase-url", default=os.environ.get("SUPABASE_URL", ""))
    parser.add_argument("--supabase-anon-key", default=os.environ.get("SUPABASE_ANON_KEY", ""))
    parser.add_argument(
        "--probe-email",
        default=os.environ.get("PROBE_EMAIL", "probe@demo.policycopilot.local"),
    )
    parser.add_argument("--probe-password", default=os.environ.get("PROBE_USER_PASSWORD", ""))
    parser.add_argument("--out-dir", type=Path, default=ROOT / "docs" / "metrics")
    args = parser.parse_args(argv)

    if not args.api_url:
        print("error: provide --api-url or set LIVE_API_URL", file=sys.stderr)
        return 2
    if args.auth_mode == "oidc" and (
        not args.supabase_url or not args.supabase_anon_key or not args.probe_password
    ):
        print(
            "error: OIDC mode requires SUPABASE_URL, SUPABASE_ANON_KEY, and PROBE_USER_PASSWORD",
            file=sys.stderr,
        )
        return 2

    report, out_path = run_live_loadtest(
        args.api_url,
        requests_count=args.requests,
        concurrency=args.concurrency,
        stream_requests=args.stream_requests,
        auth_mode=args.auth_mode,
        supabase_url=args.supabase_url,
        supabase_anon_key=args.supabase_anon_key,
        probe_email=args.probe_email,
        probe_password=args.probe_password,
        out_dir=args.out_dir,
    )
    ttft = report.get("ttft_ms", {})
    print(
        f"wrote {out_path} cold_start_ms={report['cold_start_ms']} "
        f"p50={report['latency_ms']['p50']} p95={report['latency_ms']['p95']} "
        f"p99={report['latency_ms']['p99']} ttft_p50={ttft.get('p50')} "
        f"ttft_p95={ttft.get('p95')} errors={report['error_count']}"
    )
    return 1 if report["error_count"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
