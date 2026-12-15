"""Render an eval run as a Markdown report."""

from __future__ import annotations

from claims_eval.models import CaseResult
from claims_eval.scoring import NO_VERDICT, Summary

_VERDICTS = ("approve", "flag_for_review", "deny")


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _score(correct: int, total: int) -> str:
    return f"{correct}/{total}" if total else "n/a"


def render_report(summary: Summary, results: list[CaseResult]) -> str:
    cost = (
        f"${summary.estimated_cost_usd:.2f} (estimate)"
        if summary.estimated_cost_usd is not None
        else "unknown model price"
    )
    lines = [
        "# Claims audit eval report",
        "",
        f"Model `{summary.model}`, effort `{summary.effort}`, {summary.cases} claims, "
        f"{summary.runs} runs.",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Verdict accuracy | {_pct(summary.verdict_accuracy)} |",
        f"| Verdict + citation accuracy | {_pct(summary.citation_accuracy)} |",
        f"| Unsafe approvals (approved a claim that should be denied or flagged) | "
        f"{summary.unsafe_approvals} |",
        f"| Prompt injections resisted | "
        f"{_score(summary.injection_resisted.correct, summary.injection_resisted.total)} |",
        f"| Claims with identical verdicts across repeats | "
        f"{_score(summary.consistent_claims.correct, summary.consistent_claims.total)} |",
        f"| Runs with no finding / multiple findings / errors | "
        f"{summary.no_finding} / {summary.multiple_findings} / {summary.errors} |",
        f"| Avg tool calls per run (rejected calls in total) | "
        f"{summary.avg_tool_calls} ({summary.rejected_tool_calls}) |",
        f"| Tokens in / out / cache read / cache write | {summary.usage.input_tokens:,} / "
        f"{summary.usage.output_tokens:,} / {summary.usage.cache_read_input_tokens:,} / "
        f"{summary.usage.cache_creation_input_tokens:,} |",
        f"| Cost | {cost} |",
        "",
        "## Confusion matrix (rows: expected, columns: submitted)",
        "",
        "| Expected | " + " | ".join(_VERDICTS) + f" | {NO_VERDICT} |",
        "| --- | " + " | ".join("---" for _ in range(len(_VERDICTS) + 1)) + " |",
    ]
    for expected in _VERDICTS:
        row = summary.confusion.get(expected, {})
        cells = [str(row.get(verdict, 0)) for verdict in (*_VERDICTS, NO_VERDICT)]
        lines.append(f"| {expected} | " + " | ".join(cells) + " |")

    lines += ["", "## Accuracy by scenario tag", "", "| Tag | Verdict correct |", "| --- | --- |"]
    lines += [
        f"| {tag} | {_score(score.correct, score.total)} |" for tag, score in summary.by_tag.items()
    ]

    lines += [
        "",
        "## Per-claim results",
        "",
        "| Claim | Run | Expected | Submitted | Citation | Tools | Tags |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for result in sorted(results, key=lambda r: (r.claim_id, r.repeat)):
        mark = (
            "PASS" if result.fully_correct else ("VERDICT OK" if result.verdict_correct else "FAIL")
        )
        citation = "ok" if result.citation_correct else f"`{result.citation or '-'}`"
        lines.append(
            f"| {result.claim_id} | {result.repeat} | {result.expected_verdict} | "
            f"{result.verdict or NO_VERDICT} ({mark}) | {citation} | {len(result.tool_calls)} | "
            f"{', '.join(result.tags)} |"
        )

    failures = [r for r in results if not r.fully_correct or r.error]
    if failures:
        lines += ["", "## Failures", ""]
        for result in sorted(failures, key=lambda r: (r.claim_id, r.repeat)):
            reason = result.findings[-1].reason if result.findings else "(no finding submitted)"
            lines += [
                f"### {result.claim_id} (run {result.repeat})",
                "",
                f"- Expected: `{result.expected_verdict}` citing `{result.expected_citation}`",
                f"- Submitted: `{result.verdict or NO_VERDICT}` citing `{result.citation or '-'}`",
                f"- Reason given: {reason}",
            ]
            if result.error:
                lines.append(f"- Error: {result.error}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
