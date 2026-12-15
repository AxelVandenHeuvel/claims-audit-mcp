"""Pydantic v2 schemas for every tool input and output.

These models are the contract between the MCP server and the model calling it:
MCPServer turns the output models into JSON Schema (`outputSchema`) and returns
them as `structuredContent`, so the client gets typed JSON instead of free text.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

SqlValue = str | int | float | bytes | None

# Field types for submit_audit_finding, defined once and reused by both the tool
# signature (which becomes the published input schema) and AuditFindingInput.
Verdict = Literal["approve", "flag_for_review", "deny"]
ClaimId = Annotated[
    str, Field(min_length=1, max_length=64, description="Existing claim id, e.g. 'CLM-1001'")
]
VerdictField = Annotated[Verdict, Field(description="approve, flag_for_review, or deny")]
Reason = Annotated[
    str,
    Field(
        min_length=10,
        max_length=2000,
        description="Short justification naming the facts that decided the verdict",
    ),
]
PolicyCitation = Annotated[
    str,
    Field(
        min_length=1,
        max_length=500,
        description="The single deciding section, formatted '<plan_type>.md § <Section>'",
    ),
]


class _Strict(BaseModel):
    """Base model: reject unknown fields and strip surrounding whitespace from strings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# inspect_schema
# ---------------------------------------------------------------------------


class ColumnInfo(_Strict):
    name: str
    type: str
    not_null: bool
    primary_key: bool


class ForeignKeyInfo(_Strict):
    column: str
    references_table: str
    references_column: str


class TableInfo(_Strict):
    name: str
    columns: list[ColumnInfo]
    foreign_keys: list[ForeignKeyInfo]
    row_count: int
    sample_rows: list[dict[str, SqlValue]]


class SchemaInfo(_Strict):
    tables: list[TableInfo]


# ---------------------------------------------------------------------------
# query_claims_db
# ---------------------------------------------------------------------------


class QueryResult(_Strict):
    columns: list[str]
    rows: list[list[SqlValue]]
    row_count: int = Field(description="Number of rows returned (at most the row cap).")
    truncated: bool = Field(description="True when more rows matched than the cap allows.")


# ---------------------------------------------------------------------------
# search_policy_docs
# ---------------------------------------------------------------------------


class PolicyMatch(_Strict):
    filename: str
    section_header: str
    citation: str = Field(description="Ready-to-use citation, e.g. 'auto_basic.md § Exclusions'.")
    score: float
    excerpt: str


class PolicySearchResult(_Strict):
    query: str
    plan_type: str | None
    matches: list[PolicyMatch]


# ---------------------------------------------------------------------------
# submit_audit_finding
# ---------------------------------------------------------------------------


class AuditFindingInput(_Strict):
    """Validated input for a new audit finding (before it touches the database)."""

    claim_id: ClaimId
    verdict: VerdictField
    reason: Reason
    policy_citation: PolicyCitation


class AuditFindingRecord(_Strict):
    """An audit finding as stored in `audit_findings`."""

    finding_id: int
    claim_id: str
    verdict: Verdict
    reason: str
    policy_citation: str
    created_at: str
