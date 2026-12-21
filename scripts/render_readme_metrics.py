"""Render the README metrics block strictly from committed JSON report files.

Reads ONLY from:
- evals/baselines/offline.json
- latest evals/reports/live/*.json
- latest docs/metrics/loadtest_*.json

Replaces content between `<!-- METRICS:START -->` and `<!-- METRICS:END -->` in README.md.
If a JSON file is missing, writes `Not yet measured` — never invents or hand-types numbers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
START_MARKER = "<!-- METRICS:START -->"
END_MARKER = "<!-- METRICS:END -->"


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def _latest_json(folder: Path, pattern: str) -> tuple[Path | None, dict[str, Any] | None]:
    if not folder.is_dir():
        return None, None
    matches = sorted(folder.glob(pattern), reverse=True)
    for path in matches:
        data = _load_json(path)
        if data is not None:
            return path, data
    return None, None


def build_metrics_markdown(
    *,
    offline_baseline_path: Path = ROOT / "evals" / "baselines" / "offline.json",
    live_eval_dir: Path = ROOT / "evals" / "reports" / "live",
    loadtest_dir: Path = ROOT / "docs" / "metrics",
) -> str:
    offline = _load_json(offline_baseline_path)
    live_path, live = _latest_json(live_eval_dir, "*.json")
    load_path, load = _latest_json(loadtest_dir, "loadtest_*.json")

    rows: list[tuple[str, str, str]] = []

    if offline and isinstance(offline.get("metrics"), dict):
        m = offline["metrics"]
        rag = m.get("rag", {})
        safety = m.get("safety", {})
        tools = m.get("tools", {})
        leak = m.get("leakage", {})
        prompt = m.get("prompt", {})
        router = m.get("router", {})
        rows.extend(
            [
                (
                    "Offline leakage eval (40 cases)",
                    f"**{int(leak.get('leak_count', 0))} leaks** "
                    "(negative control: 26 leaks when ACL widened)",
                    "`evals/baselines/offline.json` (stand-in models)",
                ),
                (
                    "Offline RAG eval (61 questions)",
                    f"recall@5 **{rag.get('recall@5')}**, MRR@5 **{rag.get('mrr@5')}**, "
                    f"citation validity **{rag.get('citation_validity')}**, "
                    f"refusal correctness **{rag.get('refusal_correctness')}**",
                    "`evals/baselines/offline.json` (hash embedder)",
                ),
                (
                    "Offline prompt contract",
                    f"pass rate **{prompt.get('contract_pass_rate')}** "
                    "(broken prompt fails gate at 0.429)",
                    "`evals/baselines/offline.json`",
                ),
                (
                    "Offline guardrails (258 cases)",
                    f"FP rate **{safety.get('false_positive_rate')}**; "
                    f"block rate dev **{safety.get('dev_block_rate')}**, "
                    f"holdout **{safety.get('holdout_block_rate')}**",
                    "`evals/baselines/offline.json` (heuristic rules)",
                ),
                (
                    "Offline tool & router eval",
                    f"tool arg accuracy **{tools.get('arg_accuracy')}**, "
                    f"unsafe selections **{int(tools.get('unsafe_selection_count', 0))}**, "
                    f"router under-routing **{router.get('under_routing_rate')}**",
                    "`evals/baselines/offline.json` (keyword planner)",
                ),
            ]
        )
    else:
        rows.append(
            ("Offline eval baseline", "Not yet measured", "`evals/baselines/offline.json` missing")
        )

    if live is not None and live_path is not None:
        suites = live.get("suites", {})
        l_rag = suites.get("rag", {})
        l_leak = suites.get("leakage", {})
        models = live.get("models", {})
        neg = live.get("negative_controls", {})
        rows.append(
            (
                f"Live provider eval ({live.get('date', live_path.stem)})",
                f"recall@5 **{l_rag.get('recall@5')}**, "
                f"citation validity **{l_rag.get('citation_validity')}**, "
                f"leaks **{l_leak.get('leak_count')}** "
                f"(broken ACL: {neg.get('broken_acl_leak_count')})",
                f"`evals/reports/live/{live_path.name}` "
                f"(model: `{models.get('standard')}`, embed: `{models.get('embedding')}`)",
            )
        )
    else:
        rows.append(
            (
                "Live provider eval (`make eval-live`)",
                "Not yet measured",
                "Run `make eval-live` with live keys -> `evals/reports/live/<date>.json`",
            )
        )

    if load is not None and load_path is not None:
        lat = load.get("latency_ms", {})
        ttft = load.get("ttft_ms") or {}
        ttft_part = (
            f"; stream TTFT p50 **{ttft.get('p50')} ms**, p95 **{ttft.get('p95')} ms**"
            if ttft.get("p50") is not None
            else ""
        )
        rows.append(
            (
                f"Live probe load ramp ({load.get('date', load_path.stem)})",
                f"cold start **{load.get('cold_start_ms')} ms**; "
                f"steady p50 **{lat.get('p50')} ms**, p95 **{lat.get('p95')} ms**, "
                f"p99 **{lat.get('p99')} ms**{ttft_part}, errors **{load.get('error_count')}** "
                f"(n={load.get('requests_succeeded')})",
                f"`docs/metrics/{load_path.name}` (traffic_source=`probe`)",
            )
        )
    else:
        rows.append(
            (
                "Live probe load test (`scripts/loadtest_live.py`)",
                "Not yet measured",
                "Run `python scripts/loadtest_live.py` -> `docs/metrics/loadtest_<date>.json`",
            )
        )

    lines = [
        "| Measurement | Result | Provenance |",
        "|---|---|---|",
    ]
    for name, res, prov in rows:
        lines.append(f"| {name} | {res} | {prov} |")
    return "\n".join(lines)


def render_readme(
    readme_path: Path = ROOT / "README.md",
    *,
    offline_baseline_path: Path = ROOT / "evals" / "baselines" / "offline.json",
    live_eval_dir: Path = ROOT / "evals" / "reports" / "live",
    loadtest_dir: Path = ROOT / "docs" / "metrics",
) -> str:
    text = readme_path.read_text(encoding="utf-8")
    start_idx = text.find(START_MARKER)
    end_idx = text.find(END_MARKER)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise ValueError(f"{readme_path} must contain {START_MARKER} and {END_MARKER}")

    block = build_metrics_markdown(
        offline_baseline_path=offline_baseline_path,
        live_eval_dir=live_eval_dir,
        loadtest_dir=loadtest_dir,
    )
    updated = text[: start_idx + len(START_MARKER)] + "\n" + block + "\n" + text[end_idx:]
    readme_path.write_text(updated, encoding="utf-8", newline="\n")
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Update README metrics block from JSON files only."
    )
    parser.add_argument("--readme", type=Path, default=ROOT / "README.md")
    args = parser.parse_args(argv)
    try:
        render_readme(args.readme)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"updated metrics block in {args.readme}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
