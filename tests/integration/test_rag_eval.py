"""The RAG eval runs offline inside pytest. Floors here are sanity checks; the formal CI gate with
thresholds.yaml and baselines arrives in Milestone 6."""

from __future__ import annotations

from pathlib import Path

import pytest
from evals.runner.cli import make_llm
from evals.runner.datasets import DatasetError, load_rag_cases
from evals.runner.rag_eval import EvalConfig, build_eval_repo, run_rag_eval

ROOT = Path(__file__).resolve().parents[2]


def test_dataset_is_large_enough_and_well_formed() -> None:
    cases = load_rag_cases(ROOT / "evals/datasets/rag_qa.jsonl")
    assert len(cases) >= 40
    cats = {c.category for c in cases}
    assert {"factual", "paraphrase", "restricted", "unanswerable", "authorized"} <= cats
    assert {c.split for c in cases} == {"dev", "test"}


def test_malformed_datasets_fail_loudly(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "x"}\n')
    with pytest.raises(DatasetError):
        load_rag_cases(bad)
    dup = tmp_path / "dup.jsonl"
    row = (
        '{"id":"a","question":"q","roles":["r"],"category":"c","split":"dev","answerable":false}\n'
    )
    dup.write_text(row + row)
    with pytest.raises(DatasetError, match="duplicate"):
        load_rag_cases(dup)
    noexp = tmp_path / "noexp.jsonl"
    noexp.write_text(row.replace('"answerable":false', '"answerable":true'))
    with pytest.raises(DatasetError, match="expected_sources"):
        load_rag_cases(noexp)


async def test_offline_rag_eval_meets_sanity_floors() -> None:
    cfg = EvalConfig(corpus_dir=ROOT / "evals/corpus")
    llm = make_llm("fake")
    repo, ingest = await build_eval_repo(cfg, llm)
    assert not ingest.errors and not ingest.quarantined
    report = await run_rag_eval(
        load_rag_cases(ROOT / "evals/datasets/rag_qa.jsonl"), repo, llm, cfg
    )
    m = report.metrics
    assert m["leak_count"] == 0
    assert m["refusal_correctness"] == 1.0
    assert m["citation_validity"] == 1.0
    assert m["recall@5"] is not None and m["recall@5"] >= 0.9
    assert m["mrr@5"] is not None and m["mrr@5"] >= 0.85
    assert m["answer_correctness"] is not None and m["answer_correctness"] >= 0.6
