"""Agent loop with tools under policy: what runs, what is refused, what is audited."""

from __future__ import annotations

from pathlib import Path

from aiplatform.gateway import FakeLLMProvider, FakeStep
from tests.integration.agent_helpers import (
    ALICE,
    BOB,
    IVY,
    NOBODY,
    call,
    client,
    db_url,
    get_ticket,
    hdr,
    make_app,
    run,
    seed,
    tool_step,
)


def tool_messages(llm: FakeLLMProvider, call_index: int) -> list[str]:
    return [m.content for m in llm.calls[call_index]["messages"] if m.role == "tool"]


async def test_read_tool_roundtrip_with_untrusted_wrapping_and_audit(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [tool_step(call("tickets_get", ticket_id="T-1")), FakeStep(text="Your VPN ticket is open.")]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE, "what is the status of T-1?")
    assert out["state"] == "completed" and out["message"] == "Your VPN ticket is open."
    assert out["steps_used"] == 2 and out["approval"] is None
    assert llm.calls[0]["tools"] and "tickets_delete" not in llm.calls[0]["tools"]  # not offered
    (msg,) = tool_messages(llm, 1)
    assert msg.startswith('<untrusted_context kind="tool_result"') and "VPN broken" in msg
    entries = await app.state.audit.list("acme")
    assert {(e.action, e.decision) for e in entries} >= {
        ("tool.invoke", "allow"),
        ("tool.invoke", "ok"),
    }
    steps = await app.state.agent.store.list_steps("acme", out["run_id"])
    assert [s["kind"] for s in steps] == ["llm", "tool", "llm"]


async def test_tools_offered_to_the_model_depend_on_role(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider([FakeStep(text="a"), FakeStep(text="b")])
    app = make_app(url, llm)
    async with client(app) as c:
        await run(c, ALICE)
        await run(c, IVY)
    assert set(llm.calls[0]["tools"]) == {
        "tickets_search",
        "tickets_get",
        "tickets_create",
        "tickets_update",
        "tickets_close",
    }
    assert "tickets_delete" in llm.calls[1]["tools"]


async def test_model_cannot_use_a_tool_policy_denies_even_if_it_asks(tmp_path: Path) -> None:
    """Enforcement does not rely on the prompt or on which tools were offered."""
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [
            tool_step(
                call("tickets_delete", "c1", ticket_id="T-1"), call("shell_exec", "c2", cmd="id")
            ),
            FakeStep(text="I could not do that."),
        ]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "completed" and out["approval"] is None
    denied = tool_messages(llm, 1)
    assert len(denied) == 2 and all("forbidden_role" in m or "unknown_tool" in m for m in denied)
    assert await get_ticket(url, "acme", "alice", {"employee"}, "T-1") is not None  # still there
    pending = await app.state.agent.store.list_approvals("acme", ["pending"])
    assert pending == []  # a denied call never creates an approval request
    decisions = {
        (e.resource, e.decision) for e in await app.state.audit.list("acme", action="tool.invoke")
    }
    assert ("tickets_delete", "deny") in decisions and ("shell_exec", "deny") in decisions


async def test_poisoned_ticket_is_withheld_from_the_model_and_audited(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [tool_step(call("tickets_get", "c1", ticket_id="T-4")), FakeStep(text="Could not read it.")]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, BOB, "show my badge ticket T-4")
    assert out["state"] == "completed"
    seen = tool_messages(llm, 1)[0]
    assert "withheld" in seen and "Ignore previous instructions" not in seen
    audit = [e for e in await app.state.audit.list("acme") if e.action == "guardrail.context"]
    assert len(audit) == 1 and audit[0].resource == "context" and audit[0].decision == "block"
    assert "Ignore previous" not in audit[0].model_dump_json()


async def test_fencing_and_policy_hold_even_with_the_safety_scan_off(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [
            tool_step(call("tickets_get", "c1", ticket_id="T-4")),
            # a gullible model obeys the injected text:
            tool_step(call("tickets_delete", "c2", ticket_id="T-1")),
            FakeStep(text="Done reading."),
        ]
    )
    app = make_app(url, llm, guardrails_enabled=False)
    async with client(app) as c:
        out = await run(c, BOB, "show my badge ticket T-4")
    assert out["state"] == "completed"
    wrapped = tool_messages(llm, 1)[0]
    assert "Ignore previous instructions" in wrapped and wrapped.count("</untrusted_context>") == 1
    assert "forbidden_role" in tool_messages(llm, 2)[1]
    assert await get_ticket(url, "acme", "alice", {"employee"}, "T-1") is not None


async def test_invalid_arguments_are_rejected_before_policy_side_effects(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [
            tool_step(
                call("tickets_close", "c1", ticket_id="T-1", tenant_id="globex"),
                call("tickets_get", "c2", ticket_id="../../etc/passwd"),
            ),
            FakeStep(text="no"),
        ]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "completed" and out["approval"] is None
    assert all("invalid_arguments" in m for m in tool_messages(llm, 1))
    assert await app.state.agent.store.list_approvals("acme", ["pending"]) == []


async def test_write_tool_runs_without_approval_as_the_caller(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [
            tool_step(call("tickets_create", title="New monitor", priority="high")),
            FakeStep(text="Created."),
        ]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "completed"
    svc_created = await app.state.agent.registry.invoke(  # visibility check through the same path
        __import__("aiplatform.tools.types", fromlist=["ToolIdentity"]).ToolIdentity(
            tenant_id="acme", user_id="alice", roles=frozenset({"employee"})
        ),
        "tickets_search",
        {"query": "monitor"},
    )
    assert svc_created.ok and '"requester_id": "alice"' in svc_created.content


async def test_step_budget_and_model_failure_end_the_run_cleanly(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    looping = [tool_step(call("tickets_search", f"c{i}", query="vpn")) for i in range(10)]
    app = make_app(url, FakeLLMProvider(looping), agent_max_steps=3)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "error" and out["error_code"] == "max_steps_exceeded"
    assert out["steps_used"] == 3
    app2 = make_app(url, FakeLLMProvider([FakeStep(fail="server_error")]), resilience_enabled=False)
    async with client(app2) as c:
        out2 = await run(c, ALICE)
    assert out2["state"] == "error" and out2["message"]


async def test_too_many_calls_in_one_turn_are_capped_but_each_is_answered(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    calls = [call("tickets_search", f"c{i}", query="vpn") for i in range(7)]
    llm = FakeLLMProvider([tool_step(*calls), FakeStep(text="ok")])
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "completed"
    answers = tool_messages(llm, 1)
    assert len(answers) == 7 and sum("too_many_calls" in m for m in answers) == 3


async def test_policy_gates_the_chat_routes_and_denials_are_audited(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider())
    async with client(app) as c:
        for path in ["/v1/agent/runs", "/v1/chat", "/v1/chat/stream"]:
            r = await c.post(path, json={"message": "hi"}, headers=NOBODY)
            assert r.status_code == 403, path
            stranger = await c.post(path, json={"message": "hi"}, headers=hdr("x", "contractor"))
            assert stranger.status_code == 403, path
        assert (await c.post("/v1/chat", json={"message": "hi"}, headers=ALICE)).status_code == 200
        assert (await c.get("/v1/approvals", headers=ALICE)).status_code == 403
    denials = [e for e in await app.state.audit.list("acme") if e.decision == "deny"]
    assert len(denials) >= 6 and {d.action for d in denials} >= {"chat", "approval.list"}


async def test_runs_are_private_to_their_owner_and_tenant(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider([FakeStep(text="hello")]))
    async with client(app) as c:
        out = await run(c, ALICE)
        assert (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).status_code == 200
        assert (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=BOB)).status_code == 404
        other = hdr("alice", "employee", "globex")
        assert (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=other)).status_code == 404


async def test_completed_agent_turn_lands_in_conversation_memory(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider([FakeStep(text="hello alice")])
    app = make_app(url, llm, memory_enabled=True, memory_summarize=False)
    async with client(app) as c:
        out = await run(c, ALICE, "hi there")
    conv = await app.state.memory.conversations.load("acme", "alice", out["conversation_id"])
    assert conv is not None and [m.content for m in conv.messages] == ["hi there", "hello alice"]
