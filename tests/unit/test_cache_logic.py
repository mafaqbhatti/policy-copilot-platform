from __future__ import annotations

import random

import pytest

from aiplatform.cache.exact import CachedAnswer, cacheability
from aiplatform.cache.keys import exact_key, roles_digest, scope_digest, tenant_token
from aiplatform.cache.semantic import SemanticCache, cosine
from aiplatform.gateway import FakeLLMProvider
from aiplatform.gateway.types import ChatParams, Message

M = [Message(role="system", content="sys"), Message(role="user", content="How many days?")]


def key(**over: object) -> str:
    args: dict[str, object] = {
        "tenant_id": "acme", "roles": ["employee"], "messages": M, "params": ChatParams(model="m"),
        "prompt_hash": "p1", "corpus_version": 3, "chunk_ids": ["c1", "c2"],
    }  # fmt: skip
    args.update(over)
    return exact_key(**args)  # type: ignore[arg-type]


def test_key_is_stable_and_whitespace_insensitive() -> None:
    assert key() == key()
    spaced = [M[0], Message(role="user", content="  How many   days?\n")]
    assert key(messages=spaced) == key()
    assert key(roles=["employee", "employee"]) == key()


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "globex"},
        {"roles": ["employee", "it"]},
        {"roles": ["exec"]},
        {"params": ChatParams(model="other")},
        {"params": ChatParams(model="m", temperature=0.7)},
        {"params": ChatParams(model="m", max_tokens=10)},
        {"prompt_hash": "p2"},
        {"corpus_version": 4},
        {"chunk_ids": ["c1"]},
        {"messages": [*M, Message(role="user", content="and more?")]},
        {"messages": [M[0], Message(role="user", content="how many days?")]},  # case matters
    ],
)
def test_every_input_that_can_change_the_answer_changes_the_key(change: dict[str, object]) -> None:
    assert key(**change) != key()


def test_key_never_contains_message_text_and_tenant_tokens_are_safe() -> None:
    assert "days" not in key() and key().startswith("exact:acme:")
    assert tenant_token("a b/../c") != "a b/../c" and ":" not in tenant_token("x:y")
    assert roles_digest(["b", "a"]) == roles_digest(["a", "b"])


def test_cacheability_rules() -> None:
    assert cacheability(tools_offered=False, memory_used=False).ok
    assert cacheability(tools_offered=True, memory_used=False).reason == "tools"
    assert cacheability(tools_offered=False, memory_used=True).reason == "memory"
    assert not cacheability(tools_offered=False, memory_used=False, canned=True).ok


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def answer(text: str = "a") -> CachedAnswer:
    return CachedAnswer(message=text, provider="fake", model="m")


def scope(**over: object) -> str:
    args = {"model": "m", "prompt_hash": "p", "corpus_version": 1, "roles": ["employee"]}
    args.update(over)
    return "acme:" + scope_digest(**args)  # type: ignore[arg-type]


async def test_semantic_hit_needs_scope_chunks_and_similarity() -> None:
    clock = Clock()
    cache = SemanticCache(
        FakeLLMProvider(), "e", threshold=0.8, ttl_s=100, clock=clock, audit_sample_rate=0.0
    )
    q = "how many days of annual leave do employees get each year"
    _, vec = await cache.lookup(scope(), q, ["c1"])
    assert vec is not None
    cache.store(scope(), vec, ["c1"], answer("twenty five"))
    hit, _ = await cache.lookup(scope(), q + " please", ["c1"])
    assert hit is not None and hit.answer.message == "twenty five" and hit.similarity >= 0.8
    assert not hit.audit
    miss_cases = [
        (scope(roles=["employee", "it"]), q, ["c1"]),  # other access level
        (scope(corpus_version=2), q, ["c1"]),  # corpus changed
        (scope(prompt_hash="p2"), q, ["c1"]),  # prompt changed
        (scope(model="m2"), q, ["c1"]),
        (
            "globex:"
            + scope_digest(model="m", prompt_hash="p", corpus_version=1, roles=["employee"]),
            q,
            ["c1"],
        ),
        (scope(), q, ["c2"]),  # different retrieval, citations would not match
        (scope(), "what is the vpn multi factor policy", ["c1"]),  # dissimilar
    ]
    for sc, text, chunks in miss_cases:
        found, _ = await cache.lookup(sc, text, chunks)
        assert found is None, (sc, text, chunks)
    clock.now = 101
    expired, _ = await cache.lookup(scope(), q, ["c1"])
    assert expired is None
    assert cache.hits == 1


async def test_semantic_audit_sampling_is_controllable_and_bounded() -> None:
    always = SemanticCache(FakeLLMProvider(), "e", threshold=0.8, audit_sample_rate=1.0)
    never = SemanticCache(FakeLLMProvider(), "e", threshold=0.8, audit_sample_rate=0.0)
    for c in (always, never):
        _, vec = await c.lookup(scope(), "leave days policy", ["c1"])
        assert vec is not None
        c.store(scope(), vec, ["c1"], answer())
    hit_a, _ = await always.lookup(scope(), "leave days policy", ["c1"])
    hit_n, _ = await never.lookup(scope(), "leave days policy", ["c1"])
    assert hit_a is not None and hit_a.audit and hit_n is not None and not hit_n.audit
    seeded = SemanticCache(
        FakeLLMProvider(), "e", threshold=0.8, audit_sample_rate=0.5, rng=random.Random(7)
    )
    _, vec = await seeded.lookup(scope(), "leave days policy", ["c1"])
    assert vec is not None
    seeded.store(scope(), vec, ["c1"], answer())
    flags = [
        (await seeded.lookup(scope(), "leave days policy", ["c1"]))[0].audit for _ in range(40)
    ]  # type: ignore[union-attr]
    assert 5 < sum(flags) < 35


async def test_semantic_capacity_limits_and_failures() -> None:
    cache = SemanticCache(FakeLLMProvider(), "e", threshold=0.8, max_per_scope=2, max_scopes=2)
    for i in range(5):
        cache.store(scope(), [1.0, 0.0], [f"c{i}"], answer(str(i)))
    assert len(cache._scopes[scope()]) == 2
    for i in range(4):
        cache.store(scope(corpus_version=10 + i), [1.0], ["c"], answer())
    assert len(cache._scopes) == 2

    class Broken(FakeLLMProvider):
        async def embed(self, *a: object, **k: object):  # type: ignore[no-untyped-def,override]
            raise RuntimeError("embedding service down")

    down = SemanticCache(Broken(), "e")
    assert await down.lookup(scope(), "x", []) == (None, None)
    assert cosine([1, 0], [1, 0, 0]) == 0.0 and cosine([0, 0], [1, 1]) == 0.0
    with pytest.raises(ValueError):
        SemanticCache(FakeLLMProvider(), "e", threshold=0.2)
