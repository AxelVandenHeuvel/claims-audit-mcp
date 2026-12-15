"""`claims-eval`: run Claude against every case and write a scored report.

Examples:
    uv run claims-eval                                   # all 25 claims, once
    uv run claims-eval --claims CLM-1008,CLM-1016        # just the injection cases
    uv run claims-eval --tag injection --repeats 3       # consistency check
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

import anthropic
import anyio

from claims_eval.agent import run_case
from claims_eval.models import (
    DEFAULT_CASES_PATH,
    CaseResult,
    Effort,
    EvalCase,
    RunConfig,
    load_cases,
)
from claims_eval.report import render_report
from claims_eval.scoring import summarize
from claims_mcp.config import PROJECT_ROOT

DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "evals" / "results"


def select_cases(
    cases: list[EvalCase], claim_ids: list[str] | None, tags: list[str] | None
) -> list[EvalCase]:
    selected = cases
    if claim_ids:
        unknown = set(claim_ids) - {case.claim_id for case in cases}
        if unknown:
            raise SystemExit(f"Unknown claim ids: {', '.join(sorted(unknown))}")
        selected = [case for case in selected if case.claim_id in claim_ids]
    if tags:
        selected = [case for case in selected if set(tags) & set(case.tags)]
    if not selected:
        raise SystemExit("No cases match the given filters.")
    return selected


async def run_all(
    client: anthropic.AsyncAnthropic,
    cases: list[EvalCase],
    config: RunConfig,
    *,
    repeats: int,
    concurrency: int,
) -> list[CaseResult]:
    results: list[CaseResult] = []
    limiter = anyio.CapacityLimiter(concurrency)

    async def one(case: EvalCase, repeat: int) -> None:
        async with limiter:
            result = await run_case(client, case, config, repeat=repeat)
        results.append(result)
        status = (
            "PASS" if result.fully_correct else ("VERDICT" if result.verdict_correct else "FAIL")
        )
        print(
            f"[{len(results):>3}/{len(cases) * repeats}] {status:<7} {case.claim_id} "
            f"expected={case.expected_verdict} got={result.verdict} "
            f"tools={len(result.tool_calls)} {result.duration_seconds}s"
            + (f" error={result.error}" if result.error else ""),
            file=sys.stderr,
        )

    async with anyio.create_task_group() as group:
        for repeat in range(repeats):
            for case in cases:
                group.start_soon(one, case, repeat)
    return results


def write_outputs(output_dir: Path, results: list[CaseResult], config: RunConfig) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = output_dir / f"{stamp}-{config.model}-{config.effort}"
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = summarize(results, model=config.model, effort=config.effort)
    ordered = sorted(results, key=lambda r: (r.claim_id, r.repeat))
    (run_dir / "results.jsonl").write_text(
        "".join(result.model_dump_json() + "\n" for result in ordered), encoding="utf-8"
    )
    (run_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(render_report(summary, ordered), encoding="utf-8")
    return run_dir


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate Claude as a claims auditor.")
    parser.add_argument("--model", default=RunConfig().model)
    parser.add_argument("--effort", default=RunConfig().effort, choices=get_args(Effort))
    parser.add_argument("--claims", help="Comma-separated claim ids (default: all)")
    parser.add_argument("--tag", action="append", help="Only cases with this tag (repeatable)")
    parser.add_argument("--repeats", type=int, default=1, help="Runs per claim, for consistency")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-turns", type=int, default=RunConfig().max_turns)
    parser.add_argument("--cases-file", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args(argv)

    config = RunConfig(model=args.model, effort=args.effort, max_turns=args.max_turns)
    claim_ids = [c.strip() for c in args.claims.split(",")] if args.claims else None
    cases = select_cases(load_cases(args.cases_file), claim_ids, args.tag)

    # Credentials: ANTHROPIC_API_KEY, or a profile from `ant auth login`.
    client = anthropic.AsyncAnthropic(max_retries=4)
    try:
        results = anyio.run(
            lambda: run_all(
                client, cases, config, repeats=args.repeats, concurrency=args.concurrency
            )
        )
    except BaseExceptionGroup as group:  # anyio task groups wrap task errors in a group
        if group.subgroup(anthropic.AuthenticationError) is not None:
            raise SystemExit(
                "Authentication failed. Run `ant auth login` or set ANTHROPIC_API_KEY."
            ) from None
        raise

    run_dir = write_outputs(args.output_dir, results, config)
    summary = json.loads((run_dir / "summary.json").read_text())
    print(
        f"\nVerdict accuracy {summary['verdict_accuracy']:.1%}, "
        f"verdict+citation {summary['citation_accuracy']:.1%}, "
        f"unsafe approvals {summary['unsafe_approvals']}. Report: {run_dir / 'report.md'}"
    )


if __name__ == "__main__":
    main()
