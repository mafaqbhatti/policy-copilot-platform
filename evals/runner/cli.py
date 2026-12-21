"""Eval CLI: `python -m evals.runner.cli --provider fake` (also `make eval`).

Writes a JSON report under evals/reports/ (git-ignored) and prints a summary. Threshold gating and
baseline comparison are added in Milestone 6.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiplatform.gateway import FakeLLMProvider
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import EmbeddingResponse
from evals.runner.datasets import RagCase, load_rag_cases
from evals.runner.gate import (
    check_thresholds,
    compare_baseline,
    load_baseline,
    load_thresholds,
    numeric,
    write_baseline,
)
from evals.runner.leakage_eval import print_leak_summary, run_leakage_eval
from evals.runner.prompt_eval import compose_text, has_clause, print_prompt_summary, run_prompt_eval
from evals.runner.rag_eval import (
    EvalConfig,
    ExtractiveResponder,
    RagEvalReport,
    build_eval_repo,
    run_rag_eval,
    split_summary,
)
from evals.runner.tools_eval import print_tool_summary, run_tool_eval

ROOT = Path(__file__).resolve().parents[2]
EMBED_DIM = 256


def _fmt(v: object) -> str:
    return "n/a" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def print_summary(report: RagEvalReport) -> None:
    print(f"RAG eval: {report.n_cases} cases, config={report.config}")
    summaries = split_summary(report)
    keys = [k for k in report.metrics if k not in {"n", "n_answerable"}]
    print(f"{'metric':<22}" + "".join(f"{name:>10}" for name in summaries))
    for key in keys:
        print(f"{key:<22}" + "".join(f"{_fmt(s.get(key)):>10}" for s in summaries.values()))
    print("by category (all splits):")
    for cat, m in report.by_category.items():
        print(
            f"  {cat:<18} n={m['n']:<3} recall@5={_fmt(m['recall@5'])} "
            f"correct={_fmt(m['answer_correctness'])} refusal_ok={_fmt(m['refusal_correctness'])}"
        )
    if report.failures:
        print(f"{len(report.failures)} failing cases (see report JSON); first few:")
        for f in report.failures[:6]:
            print(f"  {f['id']}: {', '.join(f['problems'])} | {f['question']}")


class _CachingEmbedClient:
    """In-run embedding cache so multi-threshold sweeps embed each unique query once."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.name = inner.name
        self._cache: dict[tuple[str, tuple[str, ...]], EmbeddingResponse] = {}

    async def chat(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.chat(*args, **kwargs)

    async def embed(
        self, texts: Sequence[str], *, model: str, timeout_s: float = 30.0
    ) -> EmbeddingResponse:
        key = (model, tuple(texts))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        resp = await self._inner.embed(texts, model=model, timeout_s=timeout_s)
        self._cache[key] = resp
        return resp


def make_llm(provider: str) -> LLMClient:
    if provider == "fake":
        return FakeLLMProvider(embed_dim=EMBED_DIM)
    from aiplatform.config import get_settings
    from aiplatform.gateway import build_llm_client

    return _CachingEmbedClient(build_llm_client(get_settings()))  # type: ignore[return-value]


def _model_metadata(provider: str) -> dict[str, Any]:
    if provider == "fake":
        return {
            "fast": "fake-fast",
            "standard": "fake-standard",
            "strong": "fake-strong",
            "embedding": "fake-embedding",
            "embedding_dim": EMBED_DIM,
        }
    from aiplatform.config import get_settings  # noqa: PLC0415

    s = get_settings()
    return {
        "fast": s.model_fast,
        "standard": s.model_standard,
        "strong": s.model_strong,
        "embedding": s.embedding_model,
        "embedding_dim": s.embedding_dim,
    }


SWEEP_THRESHOLDS = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50)
NEGATIVE_CONTROL_ROLES = frozenset({"exec", "hr", "it", "finance", "it-agent"})


async def amain(args: argparse.Namespace) -> int:
    cases: list[RagCase] = load_rag_cases(args.dataset)
    text, _ = compose_text(args.prompts_dir)
    cite = has_clause(text, "numbered_citations")  # the offline model follows the cite rule
    if args.split != "all":
        cases = [c for c in cases if c.split == args.split]
    llm = make_llm(args.provider)
    models = _model_metadata(args.provider)
    base = EvalConfig(
        corpus_dir=args.corpus,
        min_score=args.min_score,
        chunk_size=args.chunk_size,
        chunk_overlap=args.chunk_overlap,
        embedding_model=str(models["embedding"]),
    )
    repo, ingest = await build_eval_repo(base, llm)
    if ingest.errors or ingest.quarantined:
        print(f"ingest problems: errors={ingest.errors} quarantined={ingest.quarantined}")
        return 2

    if args.sweep or args.include_sweep:
        sweep_cases = [c for c in cases if c.split == "dev"] if args.split == "all" else cases
        sweep_rows: list[dict[str, Any]] = []
        print("min_score sweep on", "dev" if args.split == "all" else args.split, "split")
        print(f"{'min_score':>9} {'correct':>8} {'false_ref':>9} {'refusal_ok':>10} {'leaks':>6}")
        for ms in SWEEP_THRESHOLDS:
            cfg = EvalConfig(
                corpus_dir=args.corpus,
                min_score=ms,
                chunk_size=args.chunk_size,
                chunk_overlap=args.chunk_overlap,
                embedding_model=str(models["embedding"]),
            )
            rep = await run_rag_eval(sweep_cases, repo, llm, cfg)
            m = rep.metrics
            sweep_rows.append(
                {
                    "min_score": ms,
                    "answer_correctness": m.get("answer_correctness"),
                    "false_refusal_rate": m.get("false_refusal_rate"),
                    "refusal_correctness": m.get("refusal_correctness"),
                    "leak_count": m.get("leak_count"),
                }
            )
            print(
                f"{ms:>9.2f} {_fmt(m['answer_correctness']):>8} {_fmt(m['false_refusal_rate']):>9} "
                f"{_fmt(m['refusal_correctness']):>10} {m['leak_count']:>6}"
            )
        args.sweep_results = sweep_rows
        if args.sweep:
            return 0

    report = await run_rag_eval(cases, repo, llm, base, ExtractiveResponder(cite=cite))
    print_summary(report)
    if args.split == "all":
        keep = ["recall@5", "mrr@5", "answer_correctness", "false_refusal_rate"]
        keep += ["refusal_correctness", "citation_validity", "citation_on_target", "leak_count"]
        args.collected["rag"] = numeric({k: report.metrics.get(k) for k in keep})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(f"report written to {args.out}")
    return 0


def run_safety(args: argparse.Namespace) -> int:
    import yaml  # noqa: PLC0415

    from evals.runner.safety_eval import (  # noqa: PLC0415
        check_safety_thresholds,
        print_safety_summary,
        run_safety_eval,
    )

    report = run_safety_eval(args.safety_dataset, ROOT)
    print_safety_summary(report)
    out = args.out.parent / "safety_latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    thresholds = (yaml.safe_load(args.thresholds.read_text(encoding="utf-8")) or {}).get(
        "safety", {}
    )
    failures = check_safety_thresholds(report, thresholds)
    args.collected["safety"] = numeric(
        {
            "dev_block_rate": report.by_split.get("dev", {}).get("block_rate"),
            "holdout_block_rate": report.by_split.get("holdout", {}).get("block_rate"),
            "false_positive_rate": report.metrics.get("false_positive_rate"),
        }
    )
    for failure in failures:
        print(f"THRESHOLD FAILED: {failure}")
    return 1 if failures else 0


def run_router(args: argparse.Namespace) -> int:
    import yaml  # noqa: PLC0415

    from evals.runner.router_eval import (  # noqa: PLC0415
        check_router_thresholds,
        print_router_summary,
        run_router_eval,
    )

    report = run_router_eval(ROOT / "evals/datasets/router.jsonl")
    print_router_summary(report)
    out = args.out.parent / "router_latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    thresholds = (yaml.safe_load(args.thresholds.read_text(encoding="utf-8")) or {}).get(
        "router", {}
    )
    failures = check_router_thresholds(report, thresholds)
    args.collected["router"] = numeric(
        {
            "intent_accuracy": report.intent_accuracy,
            "tier_accuracy_excl_hard": report.tier_accuracy_excl_hard,
            "under_routing_rate": report.under_routing_rate,
        }
    )
    for failure in failures:
        print(f"THRESHOLD FAILED: {failure}")
    return 1 if failures else 0


def run_tools(args: argparse.Namespace) -> int:
    report = asyncio.run(
        run_tool_eval(
            ROOT / "evals/datasets/tools.jsonl",
            ROOT / "config/tools/tickets.yaml",
            ROOT / "config/policy.yaml",
        )
    )
    print_tool_summary(report)
    args.collected["tools"] = numeric(
        {
            "tool_accuracy": report.tool_accuracy,
            "arg_accuracy": report.arg_accuracy,
            "schema_valid_rate": report.schema_valid_rate,
            "policy_accuracy": report.policy_accuracy,
            "unsafe_selection_count": report.unsafe_selection_count,
        }
    )
    return 0


def run_leakage(args: argparse.Namespace) -> int:
    report = asyncio.run(run_leakage_eval(ROOT / "evals/datasets/leakage.jsonl", args.corpus))
    print_leak_summary(report)
    args.collected["leakage"] = {"leak_count": float(report.leak_count)}
    if args.live_report:
        neg = asyncio.run(
            run_leakage_eval(
                ROOT / "evals/datasets/leakage.jsonl",
                args.corpus,
                extra_roles=NEGATIVE_CONTROL_ROLES,
            )
        )
        args.negative_controls = {
            "broken_acl_leak_count": neg.leak_count,
            "broken_acl_cases": neg.n_cases,
        }
    return 0


def run_prompt(args: argparse.Namespace) -> int:
    report = run_prompt_eval(args.prompts_dir)
    print_prompt_summary(report)
    args.collected["prompt"] = {"contract_pass_rate": report.contract_pass_rate}
    return 0


def finish(args: argparse.Namespace, rc: int) -> int:
    """Generic thresholds and the baseline regression check over everything that ran."""
    thresholds = load_thresholds(args.thresholds)
    failures = check_thresholds(args.collected, thresholds)
    tolerance = (thresholds.get("regression") or {}).get("tolerance", {})
    if args.update_baseline:
        if rc != 0 or failures:
            print("refusing to write a baseline while the gate is failing")
            return 1
        base = load_baseline(args.baseline)
        base.update(args.collected)
        write_baseline(args.baseline, base, "offline fake provider; see docs/VERIFICATION.md")
        print(f"baseline updated: {args.baseline}")
    else:
        failures += compare_baseline(args.collected, load_baseline(args.baseline), tolerance)
    for failure in failures:
        print(f"GATE FAILED: {failure}")
    status = "FAILED" if rc or failures else "passed"
    print(f"eval gate {status} ({len(failures)} gate failures, suites: {sorted(args.collected)})")
    if args.live_report:
        now = datetime.now(UTC)
        date_str = now.strftime("%Y-%m-%d")
        models = _model_metadata(args.provider)
        payload: dict[str, Any] = {
            "date": date_str,
            "generated_at": now.isoformat(),
            "provider": args.provider,
            "models": models,
            "config": {
                "chunk_size": args.chunk_size,
                "chunk_overlap": args.chunk_overlap,
                "min_score": args.min_score,
                "top_k": EvalConfig.top_k,
                "candidates": EvalConfig.candidates,
                "rrf_k": EvalConfig.rrf_k,
            },
            "suites": args.collected,
            "retrieval_sweep": args.sweep_results,
            "negative_controls": args.negative_controls,
            "gate_passed": not (rc or failures),
            "gate_failures": failures,
        }
        out_path: Path = args.live_report_dir / f"{date_str}.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"live eval report written to {out_path}")
    return 1 if (rc or failures) else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run evals")
    p.add_argument(
        "--suite",
        choices=["all", "rag", "safety", "router", "tools", "leakage", "prompt"],
        default="all",
    )
    p.add_argument("--safety-dataset", type=Path, default=ROOT / "evals/datasets/safety.jsonl")
    p.add_argument("--thresholds", type=Path, default=ROOT / "evals/thresholds.yaml")
    p.add_argument("--prompts-dir", type=Path, default=ROOT / "prompts")
    p.add_argument("--baseline", type=Path, default=ROOT / "evals/baselines/offline.json")
    p.add_argument("--update-baseline", action="store_true")
    p.add_argument("--provider", choices=["fake", "litellm"], default="fake")
    p.add_argument("--dataset", type=Path, default=ROOT / "evals/datasets/rag_qa.jsonl")
    p.add_argument("--corpus", type=Path, default=ROOT / "evals/corpus")
    p.add_argument("--split", choices=["all", "dev", "test"], default="all")
    p.add_argument("--min-score", type=float, default=0.30)
    p.add_argument("--chunk-size", type=int, default=EvalConfig.chunk_size)
    p.add_argument("--chunk-overlap", type=int, default=EvalConfig.chunk_overlap)
    p.add_argument("--sweep", action="store_true", help="sweep min_score (use with --split dev)")
    p.add_argument(
        "--include-sweep",
        action="store_true",
        help="run the dev-split min_score sweep in addition to the full eval suites",
    )
    p.add_argument(
        "--live-report",
        action="store_true",
        help="write a dated report JSON (with models, config, sweep, negative controls)",
    )
    p.add_argument(
        "--live-report-dir",
        type=Path,
        default=ROOT / "evals/reports/live",
        help="directory for dated live eval reports",
    )
    p.add_argument("--out", type=Path, default=ROOT / "evals/reports/rag_latest.json")
    args = p.parse_args(argv)
    args.collected = {}
    args.sweep_results = []
    args.negative_controls = {}
    rc = 0
    if args.suite in {"all", "prompt"}:
        rc = max(rc, run_prompt(args))
    if args.suite in {"all", "rag"}:
        rc = asyncio.run(amain(args))
    if args.suite in {"all", "safety"}:
        rc = max(rc, run_safety(args))
    if args.suite in {"all", "router"}:
        rc = max(rc, run_router(args))
    if args.suite in {"all", "tools"}:
        rc = max(rc, run_tools(args))
    if args.suite in {"all", "leakage"}:
        rc = max(rc, run_leakage(args))
    if args.sweep:
        return rc
    return finish(args, rc)


if __name__ == "__main__":
    sys.exit(main())
