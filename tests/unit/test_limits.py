from __future__ import annotations

import httpx

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider
from aiplatform.limits.factory import build_limits
from aiplatform.limits.quota import InMemoryQuotaStore
from aiplatform.limits.rate import InMemoryRateLimiter
from tests.integration.test_memory_api import ROOT, hdr


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_token_bucket_burst_then_refill() -> None:
    clock = Clock()
    rl = InMemoryRateLimiter(per_minute=60, burst=3, clock=clock)
    assert [rl.check("k").allowed for _ in range(3)] == [True, True, True]
    blocked = rl.check("k")
    assert not blocked.allowed and blocked.retry_after_s == 1
    clock.t += 1.0
    assert rl.check("k").allowed and not rl.check("k").allowed
    clock.t += 1000  # never exceeds the burst after a long idle period
    assert [rl.check("k").allowed for _ in range(4)] == [True, True, True, False]


def test_buckets_are_independent_per_key_and_bounded() -> None:
    clock = Clock()
    rl = InMemoryRateLimiter(per_minute=60, burst=1, clock=clock, max_keys=10)
    assert rl.check("a").allowed and not rl.check("a").allowed
    assert rl.check("b").allowed
    clock.t += 1000
    for i in range(50):
        rl.check(f"k{i}")
    assert len(rl._buckets) <= 51  # idle full buckets are evicted, memory stays bounded


async def test_quota_store_accumulates_per_tenant_and_user() -> None:
    q = InMemoryQuotaStore()
    await q.add("acme", "alice", 100)
    await q.add("acme", "alice", 50)
    await q.add("acme", "bob", 7)
    await q.add("globex", "alice", 999)
    assert await q.used("acme", "alice") == 150
    assert await q.used("acme", "bob") == 7
    assert await q.used("globex", "alice") == 999


def make_client(**overrides: object) -> httpx.AsyncClient:
    settings = Settings(env="test", prompts_dir=ROOT / "prompts", memory_enabled=False, **overrides)  # type: ignore[arg-type]
    app = create_app(settings, llm=FakeLLMProvider(), limits=build_limits(settings))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_rate_limit_returns_429_with_retry_after_and_isolates_users() -> None:
    async with make_client(rate_limit_per_min=60, rate_limit_burst=2) as c:
        ok = [
            await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("alice")) for _ in range(2)
        ]
        assert [r.status_code for r in ok] == [200, 200]
        limited = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("alice"))
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1
        stream = await c.post("/v1/chat/stream", json={"message": "hi"}, headers=hdr("alice"))
        assert stream.status_code == 429
        other = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("bob"))
        assert other.status_code == 200  # another user is unaffected


async def test_tenant_rate_limit_applies_across_users() -> None:
    async with make_client(tenant_rate_limit_per_min=60, tenant_rate_limit_burst=2) as c:
        a = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("alice"))
        b = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("bob"))
        c3 = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("carol"))
        assert (a.status_code, b.status_code, c3.status_code) == (200, 200, 429)
        other_tenant = await c.post(
            "/v1/chat", json={"message": "hi"}, headers=hdr("dave", "globex")
        )
        assert other_tenant.status_code == 200


async def test_daily_token_quota_blocks_after_usage_is_recorded() -> None:
    async with make_client(daily_token_quota=5) as c:
        first = await c.post("/v1/chat", json={"message": "hello there friend"}, headers=hdr())
        assert first.status_code == 200 and first.json()["usage"]["total_tokens"] >= 5
        second = await c.post("/v1/chat", json={"message": "again"}, headers=hdr())
        assert second.status_code == 429 and second.json()["detail"] == "daily token quota exceeded"
        assert int(second.headers["retry-after"]) >= 1
        streamed = await c.post("/v1/chat/stream", json={"message": "again"}, headers=hdr())
        assert streamed.status_code == 429
        assert (
            await c.post("/v1/chat", json={"message": "hi"}, headers=hdr("bob"))
        ).status_code == 200


async def test_quota_counts_streamed_turns_too() -> None:
    async with make_client(daily_token_quota=5) as c:
        s = await c.post("/v1/chat/stream", json={"message": "hello there friend"}, headers=hdr())
        assert s.status_code == 200
        blocked = await c.post("/v1/chat", json={"message": "again"}, headers=hdr())
        assert blocked.status_code == 429


async def test_quota_zero_disables_the_quota() -> None:
    async with make_client(daily_token_quota=0) as c:
        for _ in range(3):
            assert (
                await c.post("/v1/chat", json={"message": "hi"}, headers=hdr())
            ).status_code == 200


async def test_tenant_budget_caps_everyone_in_the_tenant_but_not_other_tenants() -> None:
    async with make_client(daily_token_quota=0, tenant_daily_token_budget=5) as c:
        first = await c.post("/v1/chat", json={"message": "hello there friend"}, headers=hdr())
        assert first.status_code == 200
        for user in ("alice", "bob", "carol"):  # a different user in the same tenant is capped too
            r = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr(user))
            assert (
                r.status_code == 429 and r.json()["detail"] == "tenant daily token budget exhausted"
            )
            assert int(r.headers["retry-after"]) >= 1
        other = await c.post(
            "/v1/chat", json={"message": "hi"}, headers=hdr("dan", tenant="globex")
        )
        assert other.status_code == 200


async def test_tenant_budget_zero_disables_it_and_quota_store_sums_per_tenant() -> None:
    q = InMemoryQuotaStore()
    await q.add("acme", "alice", 10)
    await q.add("acme", "bob", 5)
    await q.add("globex", "alice", 99)
    assert await q.tenant_used("acme") == 15 and await q.tenant_used("globex") == 99
    assert await q.delete_user("acme", "alice") == 1
    assert await q.tenant_used("acme") == 5
    async with make_client(daily_token_quota=0, tenant_daily_token_budget=0) as c:
        for _ in range(3):
            r = await c.post("/v1/chat", json={"message": "hi"}, headers=hdr())
            assert r.status_code == 200
