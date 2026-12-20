"""Idempotently provision the 4 demo personas + 1 probe user in Supabase Auth and `public.profiles`.

Run locally ONLY — never give SUPABASE_SERVICE_ROLE_KEY to Render or Vercel.
Public sign-ups stay DISABLED in Supabase Auth; only these five seeded accounts exist.

Required environment variables:
  SUPABASE_URL               e.g. https://<project-ref>.supabase.co
  SUPABASE_SERVICE_ROLE_KEY  service-role key from Supabase Dashboard (never committed or logged)
  DEMO_USER_PASSWORD         shared password for the 4 demo personas (one-click switcher)
Optional:
  PROBE_USER_PASSWORD        dedicated password for the probe user (defaults to DEMO_USER_PASSWORD)
  DEMO_TENANT_ID             tenant id for seeded profiles (default: acme)

# VERIFY: Supabase Admin REST endpoints (/auth/v1/admin/users, /rest/v1/profiles) live.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class DemoPersona:
    key: str
    email: str
    display_name: str
    roles: tuple[str, ...]
    is_probe: bool = False


DEMO_PERSONAS: tuple[DemoPersona, ...] = (
    DemoPersona(
        key="employee",
        email="employee@demo.policycopilot.local",
        display_name="Alice Chen (Employee)",
        roles=("employee",),
    ),
    DemoPersona(
        key="it-agent",
        email="it-agent@demo.policycopilot.local",
        display_name="Ivy Patel (IT Agent)",
        roles=("employee", "it-agent"),
    ),
    DemoPersona(
        key="it-admin",
        email="it-admin@demo.policycopilot.local",
        display_name="Ada Okafor (IT Admin)",
        roles=("employee", "it-agent", "it-admin", "tenant-admin"),
    ),
    DemoPersona(
        key="exec",
        email="exec@demo.policycopilot.local",
        display_name="Erin Sato (Executive)",
        roles=("employee", "exec"),
    ),
    DemoPersona(
        key="probe",
        email="probe@demo.policycopilot.local",
        display_name="Synthetic Probe",
        roles=("employee",),
        is_probe=True,
    ),
)


@dataclass(frozen=True)
class SeedSummary:
    created: int
    updated: int
    profiles_upserted: int


def _list_existing_users(http: httpx.Client, base: str, headers: dict[str, str]) -> dict[str, str]:
    """Return {lowercase_email: user_id} across paginated Supabase Auth Admin user listing."""
    users_by_email: dict[str, str] = {}
    page = 1
    while True:
        resp = http.get(
            f"{base}/auth/v1/admin/users",
            params={"page": str(page), "per_page": "200"},
            headers=headers,
        )
        resp.raise_for_status()
        payload = resp.json()
        batch = payload.get("users", []) if isinstance(payload, dict) else []
        for item in batch:
            email = str(item.get("email") or "").lower()
            uid = str(item.get("id") or "")
            if email and uid:
                users_by_email[email] = uid
        if len(batch) < 200:
            break
        page += 1
    return users_by_email


def seed_supabase_demo(
    supabase_url: str,
    service_role_key: str,
    demo_password: str,
    *,
    probe_password: str | None = None,
    tenant_id: str = "acme",
    personas: tuple[DemoPersona, ...] = DEMO_PERSONAS,
    client: httpx.Client | None = None,
    timeout_s: float = 15.0,
) -> SeedSummary:
    base = supabase_url.rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("supabase_url must start with https:// or http://")
    if not service_role_key or not demo_password:
        raise ValueError("service_role_key and demo_password are required")

    headers = {
        "apikey": service_role_key,
        "Content-Type": "application/json",
    }
    if not service_role_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {service_role_key}"
    owns = client is None
    http = client or httpx.Client(timeout=timeout_s)
    created = 0
    updated = 0
    profile_rows: list[dict[str, object]] = []
    try:
        existing = _list_existing_users(http, base, headers)
        for persona in personas:
            pw = (probe_password or demo_password) if persona.is_probe else demo_password
            app_meta = {
                "tenant_id": tenant_id,
                "roles": list(persona.roles),
                "is_probe": persona.is_probe,
                "persona_key": persona.key,
            }
            uid = existing.get(persona.email.lower())
            if uid is None:
                r = http.post(
                    f"{base}/auth/v1/admin/users",
                    headers=headers,
                    json={
                        "email": persona.email,
                        "password": pw,
                        "email_confirm": True,
                        "app_metadata": app_meta,
                        "user_metadata": {"display_name": persona.display_name},
                    },
                )
                r.raise_for_status()
                body = r.json()
                uid = str(body.get("id") or body.get("user", {}).get("id") or "")
                if not uid:
                    raise RuntimeError(f"Supabase did not return user id for {persona.email}")
                created += 1
            else:
                r = http.put(
                    f"{base}/auth/v1/admin/users/{uid}",
                    headers=headers,
                    json={
                        "password": pw,
                        "email_confirm": True,
                        "app_metadata": app_meta,
                        "user_metadata": {"display_name": persona.display_name},
                    },
                )
                r.raise_for_status()
                updated += 1

            profile_rows.append(
                {
                    "user_id": uid,
                    "tenant_id": tenant_id,
                    "roles": list(persona.roles),
                    "display_name": persona.display_name,
                    "is_probe": persona.is_probe,
                }
            )

        up = http.post(
            f"{base}/rest/v1/profiles",
            headers={**headers, "Prefer": "resolution=merge-duplicates,return=minimal"},
            params={"on_conflict": "user_id"},
            json=profile_rows,
        )
        up.raise_for_status()
    finally:
        if owns:
            http.close()

    return SeedSummary(created=created, updated=updated, profiles_upserted=len(profile_rows))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently seed demo personas and probe user in Supabase Auth + profiles."
    )
    parser.add_argument("--tenant", default=os.environ.get("DEMO_TENANT_ID", "acme"))
    args = parser.parse_args(argv)

    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    demo_pw = os.environ.get("DEMO_USER_PASSWORD", "").strip()
    probe_pw = os.environ.get("PROBE_USER_PASSWORD", "").strip() or None

    if not url or not key or not demo_pw:
        print(
            "error: set SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and DEMO_USER_PASSWORD in env",
            file=sys.stderr,
        )
        return 2

    summary = seed_supabase_demo(
        url,
        key,
        demo_pw,
        probe_password=probe_pw,
        tenant_id=args.tenant,
    )
    print(
        f"tenant={args.tenant} created={summary.created} "
        f"updated={summary.updated} profiles_upserted={summary.profiles_upserted}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
