"""Verify Supabase Data API (PostgREST) denies anon reads and writes on every application table.

Reads `SUPABASE_URL` and `SUPABASE_ANON_KEY` from the environment (or `--url` / `--anon-key` flags).
Never prints credentials. Exits 0 only if every table rejects both GET and POST with 401/403/404.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass

import httpx

from aiplatform.db.schema import TENANT_TABLES

DENIED_STATUSES = frozenset({401, 403, 404})
CHECKED_TABLES: tuple[str, ...] = (*TENANT_TABLES, "profiles")


@dataclass(frozen=True)
class TableCheckResult:
    table: str
    get_status: int
    post_status: int

    @property
    def ok(self) -> bool:
        return self.get_status in DENIED_STATUSES and self.post_status in DENIED_STATUSES


def check_data_api_lockdown(
    supabase_url: str,
    anon_key: str,
    *,
    tables: tuple[str, ...] = CHECKED_TABLES,
    client: httpx.Client | None = None,
    timeout_s: float = 10.0,
) -> list[TableCheckResult]:
    """Query PostgREST for each table using the anon key and return per-table status codes."""
    base = supabase_url.rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("supabase_url must start with https:// or http://")
    if not anon_key:
        raise ValueError("anon_key must be non-empty")

    headers = {
        "apikey": anon_key,
        "Authorization": f"Bearer {anon_key}",
        "Accept": "application/json",
    }
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout_s)
    results: list[TableCheckResult] = []
    try:
        for table in tables:
            url = f"{base}/rest/v1/{table}"
            get_resp = http.get(url, params={"select": "*", "limit": "1"}, headers=headers)
            post_resp = http.post(
                url,
                json={"tenant_id": "security-probe"},
                headers={**headers, "Content-Type": "application/json"},
            )
            results.append(
                TableCheckResult(
                    table=table,
                    get_status=get_resp.status_code,
                    post_status=post_resp.status_code,
                )
            )
    finally:
        if owns_client:
            http.close()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Supabase PostgREST denies anon read/write access on all app tables."
    )
    parser.add_argument("--url", default=os.environ.get("SUPABASE_URL", ""))
    parser.add_argument("--anon-key", default=os.environ.get("SUPABASE_ANON_KEY", ""))
    args = parser.parse_args(argv)
    if not args.url or not args.anon_key:
        print(
            "error: provide --url and --anon-key or set SUPABASE_URL and SUPABASE_ANON_KEY",
            file=sys.stderr,
        )
        return 2

    results = check_data_api_lockdown(args.url, args.anon_key)
    failures = [r for r in results if not r.ok]
    for r in results:
        status = "OK" if r.ok else "EXPOSED"
        print(f"[{status}] {r.table}: GET={r.get_status} POST={r.post_status}")
    if failures:
        print(
            f"FAIL: {len(failures)} table(s) accessible via Supabase Data API",
            file=sys.stderr,
        )
        return 1
    print(f"OK: all {len(results)} tables denied anon GET and POST via Supabase Data API")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
