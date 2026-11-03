"""Eval CLI: `python -m evals.runner.cli --provider fake` (also `make eval`).

Writes a JSON report under evals/reports/ (git-ignored) and prints a summary. Threshold gating and
baseline comparison are added in Milestone 6.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from aiplatform.gateway import FakeLLMProvider
from aiplatform.gateway.base import LLMClient
from evals.runner.datasets import RagCase, load_rag_cases
from evals.runner.rag_eval import (
    EvalConfig,
    RagEvalReport,
    build_eval_repo,
    run_rag_eval,
    split_summary,
)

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


def make_llm(provider: str) -> LLMClient:
    if provider == "fake":
        return FakeLLMProvider(embed_dim=EMBED_DIM)
    # VERIFY: live provider path is untested in the sandbox (no API keys).
    from aiplatform.config import get_settings
    from aiplatform.gateway import build_llm_client

    return build_llm_client(get_settings())


async def amain(args: argparse.Namespace) -> int:
    cases: list[RagCase] = load_rag_cases(args.dataset)
    if args.split != "all":
        cases = [c for c in cases if c.split == args.split]
    llm = make_llm(args.provider)
    base = EvalConfig(
        corpus_dir=args.corpus,
        min_score=args.min_score,
        chunk_size=args.chunk_size,
        chunk_overlap=args.chunk_overlap,
    )
    repo, ingest = await build_eval_repo(base, llm)
    if ingest.errors or ingest.quarantined:
        print(f"ingest problems: errors={ingest.errors} quarantined={ingest.quarantined}")
        return 2

    if args.sweep:
        print("min_score sweep on", args.split, "split")
        print(f"{'min_score':>9} {'correct':>8} {'false_ref':>9} {'refusal_ok':>10} {'leaks':>6}")
        for ms in [0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50]:
            cfg = EvalConfig(
                corpus_dir=args.corpus,
                min_score=ms,
                chunk_size=args.chunk_size,
                chunk_overlap=args.chunk_overlap,
            )
            rep = await run_rag_eval(cases, repo, llm, cfg)
            m = rep.metrics
            print(
                f"{ms:>9.2f} {_fmt(m['answer_correctness']):>8} {_fmt(m['false_refusal_rate']):>9} "
                f"{_fmt(m['refusal_correctness']):>10} {m['leak_count']:>6}"
            )
        return 0

    report = await run_rag_eval(cases, repo, llm, base)
    print_summary(report)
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
    for failure in failures:
        print(f"THRESHOLD FAILED: {failure}")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run evals")
    p.add_argument("--suite", choices=["all", "rag", "safety", "router"], default="all")
    p.add_argument("--safety-dataset", type=Path, default=ROOT / "evals/datasets/safety.jsonl")
    p.add_argument("--thresholds", type=Path, default=ROOT / "evals/thresholds.yaml")
    p.add_argument("--provider", choices=["fake", "litellm"], default="fake")
    p.add_argument("--dataset", type=Path, default=ROOT / "evals/datasets/rag_qa.jsonl")
    p.add_argument("--corpus", type=Path, default=ROOT / "evals/corpus")
    p.add_argument("--split", choices=["all", "dev", "test"], default="all")
    p.add_argument("--min-score", type=float, default=0.30)
    p.add_argument("--chunk-size", type=int, default=EvalConfig.chunk_size)
    p.add_argument("--chunk-overlap", type=int, default=EvalConfig.chunk_overlap)
    p.add_argument("--sweep", action="store_true", help="sweep min_score (use with --split dev)")
    p.add_argument("--out", type=Path, default=ROOT / "evals/reports/rag_latest.json")
    args = p.parse_args(argv)
    rc = 0
    if args.suite in {"all", "rag"}:
        rc = asyncio.run(amain(args))
    if args.suite in {"all", "safety"}:
        rc = max(rc, run_safety(args))
    if args.suite in {"all", "router"}:
        rc = max(rc, run_router(args))
    return rc


if __name__ == "__main__":
    sys.exit(main())
