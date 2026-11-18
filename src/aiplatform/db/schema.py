"""Portable relational schema (SQLAlchemy Core). tenant_id is on every table and in every key.

The Postgres adapter layers Row-Level Security, a tsvector index and (when available) a pgvector
column on top of this schema (see db/postgres_ddl.py).
"""

from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

documents = sa.Table(
    "documents",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("doc_id", sa.String(64), nullable=False),
    sa.Column("collection", sa.String(128), nullable=False),
    sa.Column("source", sa.String(512), nullable=False),
    sa.Column("title", sa.String(512), nullable=False, server_default=""),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "doc_id"),
    sa.UniqueConstraint("tenant_id", "source", name="uq_documents_tenant_source"),
)

chunks = sa.Table(
    "chunks",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("doc_id", sa.String(64), nullable=False),
    sa.Column("collection", sa.String(128), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("heading", sa.String(512), nullable=False, server_default=""),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("embedding", sa.JSON, nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "chunk_id"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "doc_id"],
        ["documents.tenant_id", "documents.doc_id"],
        ondelete="CASCADE",
    ),
)
sa.Index("ix_chunks_tenant_doc", chunks.c.tenant_id, chunks.c.doc_id)
sa.Index("ix_chunks_tenant_collection", chunks.c.tenant_id, chunks.c.collection)

chunk_roles = sa.Table(
    "chunk_roles",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("role", sa.String(64), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "chunk_id", "role"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "chunk_id"],
        ["chunks.tenant_id", "chunks.chunk_id"],
        ondelete="CASCADE",
    ),
)
sa.Index("ix_chunk_roles_lookup", chunk_roles.c.tenant_id, chunk_roles.c.role)

ingest_jobs = sa.Table(
    "ingest_jobs",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("job_id", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("source_root", sa.String(512), nullable=False),
    sa.Column("report", sa.JSON, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("tenant_id", "job_id"),
)

corpus_state = sa.Table(
    "corpus_state",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("version", sa.Integer, nullable=False, server_default="0"),
    sa.PrimaryKeyConstraint("tenant_id"),
)

conversations = sa.Table(
    "conversations",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("conversation_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("summary", sa.Text, nullable=False, server_default=""),
    sa.Column("summarized_upto", sa.Integer, nullable=False, server_default="0"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "conversation_id"),
)
sa.Index("ix_conversations_user", conversations.c.tenant_id, conversations.c.user_id)

conversation_messages = sa.Table(
    "conversation_messages",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("conversation_id", sa.String(64), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("role", sa.String(16), nullable=False),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("tool_calls", sa.JSON, nullable=False),
    sa.Column("tool_call_id", sa.String(128), nullable=True),
    sa.Column("name", sa.String(128), nullable=True),
    sa.Column("run_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "conversation_id", "seq"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.conversation_id"],
        ondelete="CASCADE",
    ),
)

memory_facts = sa.Table(
    "memory_facts",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("fact_id", sa.String(64), nullable=False),
    sa.Column("scope", sa.String(16), nullable=False),  # "user" | "tenant"
    sa.Column("user_id", sa.String(64), nullable=False, server_default=""),  # "" for tenant scope
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("source", sa.String(16), nullable=False),  # "user" | "extractor" | "admin"
    sa.Column("source_conversation_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("source_run_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("tenant_id", "fact_id"),
)
sa.Index("ix_memory_facts_owner", memory_facts.c.tenant_id, memory_facts.c.user_id)

tickets = sa.Table(
    "tickets",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("ticket_id", sa.String(64), nullable=False),
    sa.Column("title", sa.String(200), nullable=False),
    sa.Column("description", sa.Text, nullable=False, server_default=""),
    sa.Column("status", sa.String(16), nullable=False),  # open | in_progress | closed
    sa.Column("priority", sa.String(16), nullable=False),  # low | normal | high
    sa.Column("requester_id", sa.String(64), nullable=False),
    sa.Column("assignee_id", sa.String(64), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "ticket_id"),
)
sa.Index("ix_tickets_requester", tickets.c.tenant_id, tickets.c.requester_id)

usage_counters = sa.Table(
    "usage_counters",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("day", sa.String(10), nullable=False),  # UTC date, YYYY-MM-DD
    sa.Column("tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("requests", sa.Integer, nullable=False, server_default="0"),
    sa.PrimaryKeyConstraint("tenant_id", "user_id", "day"),
)

usage_records = sa.Table(
    "usage_records",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("run_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("model", sa.String(128), nullable=False, server_default=""),
    sa.Column("provider", sa.String(64), nullable=False, server_default=""),
    sa.Column("prompt_tokens", sa.Integer, nullable=False, server_default="0"),
    sa.Column("completion_tokens", sa.Integer, nullable=False, server_default="0"),
    sa.Column("cost_estimate_usd", sa.Float, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "run_id"),
)
sa.Index("ix_usage_records_user", usage_records.c.tenant_id, usage_records.c.user_id)

audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("audit_id", sa.String(64), nullable=False),
    sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    sa.Column("actor_id", sa.String(64), nullable=False),
    sa.Column("actor_roles", sa.JSON, nullable=False),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("resource", sa.String(128), nullable=False, server_default=""),
    sa.Column("decision", sa.String(32), nullable=False),
    sa.Column("rule_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("run_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("args_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("trace_id", sa.String(64), nullable=False, server_default=""),
    sa.Column("detail", sa.JSON, nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "audit_id"),
)
sa.Index("ix_audit_ts", audit_log.c.tenant_id, audit_log.c.ts)

agent_runs = sa.Table(
    "agent_runs",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("run_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("roles", sa.JSON, nullable=False),  # roles the requester held when the run started
    sa.Column("conversation_id", sa.String(64), nullable=False),
    sa.Column("trace_id", sa.String(64), nullable=False, server_default=""),
    # running | awaiting_approval | completed | error | cancelled
    sa.Column("state", sa.String(24), nullable=False),
    sa.Column("user_text", sa.Text, nullable=False),
    sa.Column("messages", sa.JSON, nullable=False),  # the working transcript, incl. tool calls
    sa.Column("pending_calls", sa.JSON, nullable=False),  # tool calls not yet executed
    sa.Column("steps_used", sa.Integer, nullable=False, server_default="0"),
    sa.Column("final_text", sa.Text, nullable=False, server_default=""),
    sa.Column("error_code", sa.String(48), nullable=False, server_default=""),
    sa.Column("prompt_tokens", sa.Integer, nullable=False, server_default="0"),
    sa.Column("completion_tokens", sa.Integer, nullable=False, server_default="0"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "run_id"),
)

run_steps = sa.Table(
    "run_steps",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("run_id", sa.String(64), nullable=False),
    sa.Column("step_no", sa.Integer, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),  # llm | tool | approval
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("args_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("detail", sa.JSON, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "run_id", "step_no"),
)

approvals = sa.Table(
    "approvals",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("approval_id", sa.String(64), nullable=False),
    sa.Column("run_id", sa.String(64), nullable=False),
    sa.Column("tool_call_id", sa.String(128), nullable=False),
    sa.Column("tool", sa.String(64), nullable=False),
    sa.Column("arguments", sa.JSON, nullable=False),
    sa.Column("args_hash", sa.String(64), nullable=False),
    sa.Column("requested_by", sa.String(64), nullable=False),
    sa.Column("approver_roles", sa.JSON, nullable=False),
    sa.Column("separation_of_duties", sa.Boolean, nullable=False),
    # pending | approved | executing | executed | rejected | expired | indeterminate
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("decided_by", sa.String(64), nullable=False, server_default=""),
    sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("decision_reason", sa.String(500), nullable=False, server_default=""),
    sa.Column("result", sa.JSON, nullable=True),  # tool outcome once executed
    sa.Column("executing_since", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("tenant_id", "approval_id"),
)
sa.Index("ix_approvals_status", approvals.c.tenant_id, approvals.c.status)

request_metrics = sa.Table(
    "request_metrics",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("metric_id", sa.String(64), nullable=False),
    sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    sa.Column("route", sa.String(64), nullable=False),
    sa.Column("status", sa.Integer, nullable=False),
    sa.Column("latency_ms", sa.Float, nullable=False),
    sa.Column("ttft_ms", sa.Float, nullable=True),
    sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),
    sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),
    sa.Column("cost_estimate_usd", sa.Float, nullable=True),
    sa.Column("cache_hit", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("model", sa.String(128), nullable=False, server_default=""),
    sa.Column("fallback_used", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("guardrail_action", sa.String(32), nullable=False, server_default="allow"),
    sa.Column("refusal", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("tool_call", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("approval_wait_s", sa.Float, nullable=True),
    sa.Column("traffic_source", sa.String(16), nullable=False, server_default="visitor"),
    sa.PrimaryKeyConstraint("tenant_id", "metric_id"),
)
sa.Index("ix_request_metrics_ts", request_metrics.c.tenant_id, request_metrics.c.ts)

TENANT_TABLES = (
    "documents",
    "chunks",
    "chunk_roles",
    "ingest_jobs",
    "corpus_state",
    "conversations",
    "conversation_messages",
    "memory_facts",
    "tickets",
    "usage_counters",
    "usage_records",
    "audit_log",
    "agent_runs",
    "run_steps",
    "approvals",
    "request_metrics",
)
