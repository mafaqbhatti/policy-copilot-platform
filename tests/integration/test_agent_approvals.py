"""Human approval lifecycle, end to end through the HTTP API."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import sqlalchemy as sa

from aiplatform.agent.approvals import WebhookNotifier
from aiplatform.db.engine import make_engine
from aiplatform.db.schema import approvals
from aiplatform.gateway import FakeLLMProvider, FakeStep
from tests.integration.agent_helpers import (
    ALICE,
    BOB,
    CAROL,
    GLOBEX_ADMIN,
    IVY,
    IVY2,
    ROOT_ADMIN,
    advance,
    call,
    client,
    db_url,
    decide,
    get_ticket,
    hdr,
    make_app,
    run,
    seed,
    tool_step,
)


def close_script(ticket: str = "T-1") -> list[FakeStep]:
    return [tool_step(call("tickets_close", ticket_id=ticket)), FakeStep(text="Ticket closed.")]


async def status_of(url: str, tid: str = "T-1") -> str:
    t = await get_ticket(url, "acme", "root", {"it-agent"}, tid)
    return str(t.status) if t is not None else "deleted"


async def test_close_waits_for_a_second_person_then_runs_exactly_once(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(close_script())
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE, "please close T-1")
        assert out["state"] == "awaiting_approval" and out["approval"]["tool"] == "tickets_close"
        approval = out["approval"]
        assert approval["arguments"] == {"ticket_id": "T-1"} and len(approval["args_hash"]) == 64
        assert await status_of(url) == "open"  # nothing happened yet
        assert len(llm.calls) == 1  # the model is not asked again until a human decides
        assert (await c.get("/v1/approvals", headers=ALICE)).status_code == 403
        listed = (await c.get("/v1/approvals", headers=IVY)).json()
        assert [a["approval_id"] for a in listed] == [approval["approval_id"]]
        done = await decide(c, IVY, approval)
        assert done.status_code == 200, done.text
        body = done.json()
        assert body["state"] == "completed" and body["message"] == "Ticket closed."
        assert await status_of(url) == "closed"
        assert (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()[
            "state"
        ] == "completed"
        again = await decide(c, IVY2, approval)
        assert again.status_code == 409
        assert (await c.get("/v1/approvals", headers=IVY)).json() == []
    actions = [(e.action, e.decision) for e in await app.state.audit.list("acme")]
    for expected in [
        ("approval.request", "pending"),
        ("approval.decide", "approved"),
        ("tool.invoke", "ok"),
    ]:
        assert expected in actions
    assert (
        sum(
            1
            for e in await app.state.audit.list("acme")
            if e.action == "tool.invoke" and e.resource == "tickets_close" and e.decision == "ok"
        )
        == 1
    )


async def test_rejection_ends_the_call_and_the_model_is_told(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider([*close_script()[:1], FakeStep(text="Not closed, an agent declined.")])
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
        res = await decide(c, IVY, out["approval"], "reject", reason="still investigating")
    assert res.json()["state"] == "completed"
    assert await status_of(url) == "open"
    assert any(
        "approval_rejected" in m.content for m in llm.calls[1]["messages"] if m.role == "tool"
    )


async def test_nobody_approves_their_own_request(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()))
    async with client(app) as c:
        out = await run(c, IVY, "close T-1")  # an agent asks; agents may normally approve
        assert out["state"] == "awaiting_approval"
        assert (await c.get("/v1/approvals", headers=IVY)).json() == []  # hidden from the requester
        refused = await decide(c, IVY, out["approval"])
        assert refused.status_code == 403
        assert await status_of(url) == "open"
        assert (await decide(c, IVY2, out["approval"])).status_code == 200
    assert await status_of(url) == "closed"
    assert any(
        e.decision == "refused" and e.actor_id == "ivy" for e in await app.state.audit.list("acme")
    )


async def test_wrong_role_wrong_tenant_and_unknown_ids_look_the_same(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()))
    async with client(app) as c:
        out = await run(c, ALICE)
        for who in (BOB, ALICE, CAROL, GLOBEX_ADMIN):
            r = await decide(c, who, out["approval"])
            assert r.status_code == 404, (who, r.text)
        ghost = await c.post(
            "/v1/approvals/nope/decision",
            json={"decision": "approve", "args_hash": "0" * 64},
            headers=IVY,
        )
        assert ghost.status_code == 404
        assert (await c.get("/v1/approvals", headers=GLOBEX_ADMIN)).json() == []
    assert await status_of(url) == "open"


async def test_a_decision_must_echo_the_hash_of_what_the_human_reviewed(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()))
    async with client(app) as c:
        out = await run(c, ALICE)
        bad = await decide(c, IVY, out["approval"], args_hash="f" * 64)
        assert bad.status_code == 409
        short = await decide(c, IVY, out["approval"], args_hash="abc")
        assert short.status_code == 422
        assert (await c.get("/v1/approvals", headers=IVY)).json()[0]["status"] == "pending"
        assert (await decide(c, IVY, out["approval"])).status_code == 200


async def test_arguments_edited_in_the_database_are_never_executed(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script("T-1")))
    async with client(app) as c:
        out = await run(c, ALICE)
        engine = make_engine(url)
        with engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE approvals SET arguments = :a"), {"a": '{"ticket_id": "T-2"}'}
            )
        res = await decide(c, IVY, out["approval"])
        assert res.status_code == 409 and "hash" in res.json()["detail"]
    assert await status_of(url, "T-1") == "open" and await status_of(url, "T-2") == "open"


async def test_two_approvers_racing_produce_one_execution(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()))
    async with client(app) as c:
        out = await run(c, ALICE)
        results = await asyncio.gather(
            *[decide(c, w, out["approval"]) for w in (IVY, IVY2, IVY, IVY2)]
        )
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) == 1 and set(codes) <= {200, 409}, codes
    closes = [
        e
        for e in await app.state.audit.list("acme")
        if e.action == "tool.invoke" and e.decision == "ok"
    ]
    assert len(closes) == 1 and await status_of(url) == "closed"


async def test_delete_needs_an_admin_and_an_agent_cannot_approve_it(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [tool_step(call("tickets_delete", ticket_id="T-3")), FakeStep(text="Deleted.")]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, IVY, "delete T-3")
        assert out["state"] == "awaiting_approval"
        assert (await decide(c, IVY2, out["approval"])).status_code == 403
        assert (await c.get("/v1/approvals", headers=IVY2)).json() == []
        assert (await decide(c, ROOT_ADMIN, out["approval"])).status_code == 200
    assert await status_of(url, "T-3") == "deleted"


async def test_unanswered_requests_expire_and_the_run_finishes_without_acting(
    tmp_path: Path,
) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider([*close_script()[:1], FakeStep(text="It was not approved in time.")])
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
        advance(app, datetime.now(UTC) + timedelta(hours=2))
        late = await decide(c, IVY, out["approval"])
        assert late.status_code == 409 and "expired" in late.json()["detail"]
        final = (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()
    assert final["state"] == "completed" and final["message"] == "It was not approved in time."
    assert await status_of(url) == "open"
    assert any(
        "approval_expired" in m.content for m in llm.calls[1]["messages"] if m.role == "tool"
    )
    assert any(e.action == "approval.expire" for e in await app.state.audit.list("acme"))


async def test_decision_survives_a_restart_and_the_run_resumes_once(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app1 = make_app(url, FakeLLMProvider(close_script()))
    async with client(app1) as c:
        out = await run(c, ALICE)
    # the approver decides, then the process dies before the run is resumed
    from aiplatform.api.context import RequestContext  # noqa: PLC0415

    ivy = RequestContext(
        tenant_id="acme", user_id="ivy", roles=frozenset({"it-agent"}), trace_id="t"
    )
    await app1.state.agent.approvals.decide(
        ivy, out["approval"]["approval_id"], "approve", out["approval"]["args_hash"]
    )
    assert await status_of(url) == "open"
    llm2 = FakeLLMProvider([FakeStep(text="Ticket closed after restart.")])
    app2 = make_app(url, llm2)
    async with client(app2) as c:
        got = (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()
        assert got["state"] == "completed" and got["message"] == "Ticket closed after restart."
        again = (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()
        assert again["state"] == "completed"
    assert await status_of(url) == "closed"
    assert len(llm2.calls) == 1  # resumed once, not re-run


async def test_a_call_that_died_mid_execution_is_never_repeated(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [*close_script()[:1], FakeStep(text="I cannot tell whether it was closed.")]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
        engine = make_engine(url)
        past = datetime.now(UTC) - timedelta(hours=1)
        with engine.begin() as conn:  # as if a worker had claimed it, then crashed
            conn.execute(sa.update(approvals).values(status="executing", executing_since=past))
        final = (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()
    assert final["state"] == "completed"
    assert await status_of(url) == "open"
    assert any("outcome_unknown" in m.content for m in llm.calls[1]["messages"] if m.role == "tool")
    assert any(e.action == "approval.indeterminate" for e in await app.state.audit.list("acme"))


async def test_a_finished_call_is_not_executed_again_after_a_crash_before_resume(
    tmp_path: Path,
) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider([*close_script()[:1], FakeStep(text="Closed, as recorded.")])
    app = make_app(url, llm)
    async with client(app) as c:
        out = await run(c, ALICE)
        engine = make_engine(url)
        with engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE approvals SET status='executed', decided_by='ivy', result=:r"),
                {"r": '{"ok": true, "content": "{\\"status\\": \\"closed\\"}"}'},
            )
        final = (await c.get(f"/v1/agent/runs/{out['run_id']}", headers=ALICE)).json()
    assert final["state"] == "completed"
    assert (
        await status_of(url) == "open"
    )  # the stored result was used, the tool was not called again


async def test_reminders_go_out_once_through_the_webhook_without_arguments(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()), approval_reminder_after_s=60)
    seen: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        import json  # noqa: PLC0415

        seen.append(json.loads(req.content))
        return httpx.Response(200)

    hook = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app.state.agent.approvals._notifier = WebhookNotifier("http://hook.test/x", client=hook)
    async with client(app) as c:
        await run(c, ALICE)
        assert [s["event"] for s in seen] == ["approval.requested"]
        advance(app, datetime.now(UTC) + timedelta(minutes=5))
        await c.get("/v1/approvals", headers=IVY)
        await c.get("/v1/approvals", headers=IVY)
    assert [s["event"] for s in seen] == ["approval.requested", "approval.reminder"]
    assert all("arguments" not in s and "T-1" not in str(s) for s in seen)


async def test_webhook_failure_never_blocks_the_run(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider(close_script()))
    hook = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    app.state.agent.approvals._notifier = WebhookNotifier("http://hook.test/x", client=hook)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "awaiting_approval"


async def test_tenant_isolation_for_identical_ticket_ids(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    app = make_app(url, FakeLLMProvider([*close_script()[:1], *close_script()[:1]]))
    async with client(app) as c:
        a = await run(c, ALICE)
        g = await run(c, hdr("carol", "employee", "globex"))
        assert a["approval"]["args_hash"] != g["approval"]["args_hash"]
        assert (await decide(c, GLOBEX_ADMIN, a["approval"])).status_code == 404
        assert (await c.get("/v1/approvals", headers=hdr("giv", "it-agent", "globex"))).json()[0][
            "approval_id"
        ] == g["approval"]["approval_id"]
