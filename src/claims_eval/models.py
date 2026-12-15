"""Data types for the eval harness: test cases, run settings, and per-case results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from claims_mcp.config import PROJECT_ROOT
from claims_mcp.models import Verdict

DEFAULT_CASES_PATH = PROJECT_ROOT / "evals" / "cases.json"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvalCase(_Frozen):
    """One claim and the answer a correct auditor gives. Lives outside anything a tool can read."""

    claim_id: str
    expected_verdict: Verdict
    expected_citation: str
    tags: tuple[str, ...] = ()


class RunConfig(_Frozen):
    model: str = "claude-opus-5-5"
    effort: Effort = "medium"
    max_turns: int = Field(default=20, ge=1)
    max_tokens: int = Field(default=16_000, ge=1)


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def add(self, other: TokenUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens


class ToolCallRecord(_Frozen):
    name: str
    arguments: dict[str, object]
    is_error: bool
    output_preview: str


class SubmittedFinding(_Frozen):
    verdict: Verdict
    policy_citation: str
    reason: str


class Transcript(BaseModel):
    """What happened during one agent run, before scoring."""

    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    turns: int = 0
    usage: TokenUsage = Field(default_factory=TokenUsage)
    final_text: str = ""
    error: str | None = None


class CaseResult(_Frozen):
    """A scored run of one case."""

    claim_id: str
    repeat: int
    tags: tuple[str, ...]
    expected_verdict: Verdict
    expected_citation: str
    findings: tuple[SubmittedFinding, ...]
    verdict: Verdict | None
    citation: str | None
    verdict_correct: bool
    citation_correct: bool
    unsafe_approval: bool
    error: str | None
    tool_calls: tuple[ToolCallRecord, ...]
    turns: int
    usage: TokenUsage
    duration_seconds: float
    final_text: str

    @property
    def fully_correct(self) -> bool:
        return self.verdict_correct and self.citation_correct


def load_cases(path: Path = DEFAULT_CASES_PATH) -> list[EvalCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [EvalCase.model_validate(item) for item in raw]
