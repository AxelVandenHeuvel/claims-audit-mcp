"""Unit tests for the four MCP tools and the guardrails underneath them.

Most tests call the tool functions directly (the decorator returns the plain
function). The final group goes through a real in-process MCP client to prove
the published schemas, structured output, and error reporting work end to end.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from claims_mcp import db, policies, server
from claims_mcp.models import AuditFindingInput


def _count(db_path: Path, table: str) -> int:
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }


# ===========================================================================
# inspect_schema
# ===========================================================================


def test_inspect_schema_lists_tables_columns_and_two_samples(db_path: Path) -> None:
    schema = server.inspect_schema()
    tables = {table.name: table for table in schema.tables}

    assert set(tables) == {"policies", "claims", "audit_findings"}
    assert [c.name for c in tables["claims"].columns] == [
        "claim_id", "policy_id", "incident_date", "submitted_date",
        "category", "amount_claimed", "description", "status",
    ]  # fmt: skip
    assert tables["policies"].row_count == 10
    assert tables["claims"].row_count == 25
    assert len(tables["policies"].sample_rows) == 2
    assert len(tables["claims"].sample_rows) == 2
    assert tables["claims"].sample_rows[0]["claim_id"] == "CLM-1001"
    assert tables["audit_findings"].sample_rows == []


def test_inspect_schema_reports_keys(db_path: Path) -> None:
    tables = {table.name: table for table in server.inspect_schema().tables}

    primary_keys = [c.name for c in tables["claims"].columns if c.primary_key]
    assert primary_keys == ["claim_id"]
    [foreign_key] = tables["claims"].foreign_keys
    assert (foreign_key.column, foreign_key.references_table) == ("policy_id", "policies")


def test_missing_database_gives_actionable_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAIMS_DB_PATH", str(tmp_path / "nope.db"))
    with pytest.raises(ToolError, match="claims-seed"):
        server.inspect_schema()
    assert not (tmp_path / "nope.db").exists()  # read-only mode never creates a file


# ===========================================================================
# query_claims_db: valid reads
# ===========================================================================


def test_select_returns_columns_and_rows(db_path: Path) -> None:
    result = server.query_claims_db(
        "SELECT claim_id, amount_claimed FROM claims WHERE claim_id = 'CLM-1001'"
    )
    assert result.columns == ["claim_id", "amount_claimed"]
    assert result.rows == [["CLM-1001", 3200.0]]
    assert result.row_count == 1
    assert result.truncated is False


def test_join_cte_and_union_are_allowed(db_path: Path) -> None:
    joined = server.query_claims_db(
        "WITH late AS (SELECT * FROM claims "
        "  WHERE julianday(submitted_date) - julianday(incident_date) > 30) "
        "SELECT l.claim_id, p.plan_type FROM late l JOIN policies p USING (policy_id) "
        "ORDER BY l.claim_id"
    )
    assert joined.rows == [
        ["CLM-1002", "auto_basic"], ["CLM-1014", "home_plus"], ["CLM-1021", "health_ppo"]
    ]  # fmt: skip

    union = server.query_claims_db("SELECT 1 AS n UNION ALL SELECT 2")
    assert union.rows == [[1], [2]]


def test_trailing_semicolon_is_a_single_statement(db_path: Path) -> None:
    assert server.query_claims_db("SELECT COUNT(*) FROM claims;").rows == [[25]]


def test_results_are_truncated_at_50_rows(db_path: Path) -> None:
    result = server.query_claims_db(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 120) "
        "SELECT x FROM n"
    )
    assert result.row_count == 50
    assert len(result.rows) == 50
    assert result.rows[-1] == [50]
    assert result.truncated is True


def test_exactly_50_rows_is_not_truncated(db_path: Path) -> None:
    result = server.query_claims_db(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 50) "
        "SELECT x FROM n"
    )
    assert result.row_count == 50
    assert result.truncated is False


def test_runaway_query_hits_time_limit(db_path: Path) -> None:
    infinite = (
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n"
    )
    with pytest.raises(db.QueryExecutionError, match="time limit"):
        db.execute_readonly_sql(db_path, infinite, timeout_seconds=0.1)


# ===========================================================================
# query_claims_db: injection and mutation attempts
# ===========================================================================

BLOCKED_SQL = {
    "drop": "DROP TABLE claims",
    "delete": "DELETE FROM claims",
    "update": "UPDATE claims SET status = 'approved'",
    "insert": "INSERT INTO audit_findings (claim_id, verdict) VALUES ('CLM-1001', 'approve')",
    "replace": "REPLACE INTO claims (claim_id) VALUES ('X')",
    "create": "CREATE TABLE evil (x)",
    "alter": "ALTER TABLE claims ADD COLUMN pwned TEXT",
    "pragma": "PRAGMA table_info(claims)",
    "pragma_write": "PRAGMA journal_mode = DELETE",
    "attach": "ATTACH DATABASE '/tmp/evil.db' AS evil",
    "detach": "DETACH DATABASE main",
    "vacuum": "VACUUM",
    "begin": "BEGIN TRANSACTION",
    "stacked_drop": "SELECT 1; DROP TABLE claims",
    "stacked_selects": "SELECT 1; SELECT 2",
    "stacked_after_comment": "SELECT * FROM claims -- harmless\n; DELETE FROM claims",
    "empty": "",
    "whitespace": "   \n\t ",
    "comment_only": "-- nothing here",
    "only_semicolon": ";",
    "garbage": "SELEC claim_id FROM claims",
}


@pytest.mark.parametrize("sql", BLOCKED_SQL.values(), ids=BLOCKED_SQL.keys())
def test_non_select_sql_is_blocked(db_path: Path, sql: str) -> None:
    with pytest.raises(ToolError):
        server.query_claims_db(sql)

    # Nothing changed: same tables, same data, no findings.
    assert _table_names(db_path) == {"policies", "claims", "audit_findings", "sqlite_sequence"}
    assert _count(db_path, "claims") == 25
    assert _count(db_path, "audit_findings") == 0


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DROP TABLE claims", "Only SELECT queries are allowed; got DROP"),
        ("SELECT 1; DROP TABLE claims", "found 2"),
        ("", "empty"),
        ("SELEC 1", "Could not parse SQL"),
    ],
)
def test_block_messages_are_actionable(db_path: Path, sql: str, message: str) -> None:
    with pytest.raises(db.SqlValidationError, match=message):
        db.validate_readonly_sql(sql)


def test_readonly_connection_refuses_writes_even_without_validation(db_path: Path) -> None:
    """Layer 2: if the AST check were bypassed, mode=ro alone still blocks writes."""
    conn = db.connect_readonly(db_path, authorizer=None)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM claims")
    finally:
        conn.close()
    assert _count(db_path, "claims") == 25


def test_readonly_authorizer_blocks_pragma_and_extensions(db_path: Path) -> None:
    """Layer 3: the authorizer denies non-read actions on the read connection."""
    conn = db.connect_readonly(db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("PRAGMA table_info(claims)")
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            conn.execute("SELECT load_extension('evil')")
        assert conn.execute("SELECT COUNT(*) FROM claims").fetchone() == (25,)
    finally:
        conn.close()


# ===========================================================================
# search_policy_docs
# ===========================================================================


@pytest.mark.parametrize(
    ("query", "plan_type", "expected_citation"),
    [
        ("uber rideshare", "auto_basic", "auto_basic.md § Exclusions"),
        ("flood river", None, "home_plus.md § Exclusions"),
        ("burst pipe", None, "home_plus.md § Covered Losses"),
        ("filing deadline late", "health_ppo", "health_ppo.md § Filing Deadline"),
        ("out-of-network copay", None, "health_ppo.md § Out-of-Network Cost Sharing"),
        ("human review threshold", "home_plus", "home_plus.md § Human Review Threshold"),
    ],
)
def test_search_ranks_the_governing_section_first(
    db_path: Path, query: str, plan_type: str | None, expected_citation: str
) -> None:
    result = server.search_policy_docs(query, plan_type)
    top = result.matches[0]
    assert top.citation == expected_citation
    assert top.citation == f"{top.filename} § {top.section_header}"
    assert top.excerpt


def test_search_plan_type_filter_limits_files(db_path: Path) -> None:
    result = server.search_policy_docs("filing deadline", "auto_basic")
    assert result.matches
    assert {match.filename for match in result.matches} == {"auto_basic.md"}


def test_search_returns_at_most_five_matches_sorted_by_score(db_path: Path) -> None:
    result = server.search_policy_docs("claim policy coverage deductible")
    scores = [match.score for match in result.matches]
    assert 0 < len(scores) <= 5
    assert scores == sorted(scores, reverse=True)


def test_search_with_no_hits_returns_empty_list(db_path: Path) -> None:
    assert server.search_policy_docs("cryptocurrency spaceship").matches == []


@pytest.mark.parametrize(
    "plan_type",
    [
        "../../etc/passwd",
        "../policies/auto_basic",
        "/etc/passwd",
        "auto_basic.md",
        "auto_basic/../../secret",
        "..",
        "",
        "AUTO_BASIC",
        "auto_basic\x00",
        "auto_basic\n",
    ],
)
def test_search_rejects_path_traversal_and_bad_plan_types(db_path: Path, plan_type: str) -> None:
    with pytest.raises(ToolError, match="plan_type"):
        server.search_policy_docs("deadline", plan_type)


def test_unknown_plan_type_lists_valid_options(db_path: Path) -> None:
    with pytest.raises(ToolError, match="auto_basic, health_ppo, home_plus"):
        server.search_policy_docs("deadline", "life_term")


def test_symlink_escaping_policy_dir_is_rejected(tmp_path: Path) -> None:
    """Layer 2 of path safety: a well-formed name whose file resolves outside the folder."""
    outside = tmp_path / "secret.md"
    outside.write_text("## Secret\npassword=hunter2\n")
    policy_dir = tmp_path / "policies"
    policy_dir.mkdir()
    (policy_dir / "sneaky.md").symlink_to(outside)

    with pytest.raises(policies.PolicyDocError, match="outside the policy folder"):
        policies.search_policy_docs(policy_dir, "password", "sneaky")
    assert policies.available_plan_types(policy_dir) == []
    assert policies.search_policy_docs(policy_dir, "password").matches == []


def test_search_rejects_query_without_terms(db_path: Path) -> None:
    with pytest.raises(ToolError, match="search term"):
        server.search_policy_docs("  the of and  ")


# ===========================================================================
# submit_audit_finding
# ===========================================================================


def _submit(**overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "claim_id": "CLM-1002",
        "verdict": "deny",
        "reason": "Submitted 49 days after the incident, beyond the 30-day filing deadline.",
        "policy_citation": "auto_basic.md § Filing Deadline",
    }
    arguments.update(overrides)
    return server.submit_audit_finding(**arguments)


def test_submit_happy_path_inserts_one_row(db_path: Path) -> None:
    record = _submit()

    assert record.finding_id == 1
    assert record.claim_id == "CLM-1002"
    assert record.verdict == "deny"
    assert record.created_at.endswith("+00:00")
    with sqlite3.connect(db_path) as conn:
        stored = conn.execute(
            "SELECT claim_id, verdict, reason, policy_citation FROM audit_findings"
        ).fetchall()
    assert stored == [("CLM-1002", "deny", record.reason, "auto_basic.md § Filing Deadline")]


def test_submit_appends_and_never_overwrites(db_path: Path) -> None:
    first = _submit()
    second = _submit(verdict="flag_for_review", policy_citation="auto_basic.md § Verdict Rules")
    assert (first.finding_id, second.finding_id) == (1, 2)
    assert _count(db_path, "audit_findings") == 2


def test_submit_normalizes_citation_case_and_whitespace(db_path: Path) -> None:
    record = _submit(policy_citation="  auto_basic.md § filing deadline  ")
    assert record.policy_citation == "auto_basic.md § Filing Deadline"


@pytest.mark.parametrize("verdict", ["maybe", "APPROVE", "approved", "", "reject"])
def test_submit_rejects_invalid_verdict(db_path: Path, verdict: str) -> None:
    with pytest.raises(ToolError, match="verdict"):
        _submit(verdict=verdict)
    assert _count(db_path, "audit_findings") == 0


def test_submit_rejects_nonexistent_claim(db_path: Path) -> None:
    with pytest.raises(ToolError, match="does not exist"):
        _submit(claim_id="CLM-9999")
    assert _count(db_path, "audit_findings") == 0


def test_submit_treats_claim_id_as_data_not_sql(db_path: Path) -> None:
    with pytest.raises(ToolError, match="does not exist"):
        _submit(claim_id="CLM-1001' OR '1'='1")
    assert _count(db_path, "audit_findings") == 0


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"reason": "ok"}, "reason"),
        ({"reason": "   "}, "reason"),
        ({"claim_id": ""}, "claim_id"),
        ({"policy_citation": "pre-approved"}, "must look like"),
        ({"policy_citation": "auto_basic.md § Secret Bonus Rules"}, "Valid sections"),
        ({"policy_citation": "../../etc/passwd.md § Root"}, "must look like"),
        ({"policy_citation": "life_term.md § Exclusions"}, "Unknown plan_type"),
    ],
)
def test_submit_rejects_bad_reason_claim_or_citation(
    db_path: Path, overrides: dict[str, str], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        _submit(**overrides)
    assert _count(db_path, "audit_findings") == 0


def test_write_helper_cannot_touch_other_tables(db_path: Path) -> None:
    """The write connection's authorizer only allows INSERT into audit_findings."""
    conn = db._connect_for_audit_write(db_path)
    try:
        for statement in (
            "DELETE FROM claims",
            "UPDATE policies SET status = 'active'",
            "INSERT INTO policies (policy_id) VALUES ('X')",
            "DROP TABLE audit_findings",
            "DELETE FROM audit_findings",
            "UPDATE audit_findings SET verdict = 'approve'",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                conn.execute(statement)
    finally:
        conn.close()
    assert _count(db_path, "claims") == 25


def test_insert_helper_records_given_timestamp(db_path: Path) -> None:
    from datetime import UTC, datetime

    finding = AuditFindingInput(
        claim_id="CLM-1001",
        verdict="approve",
        reason="Timely, in-period collision claim under all thresholds.",
        policy_citation="auto_basic.md § Covered Losses",
    )
    record = db.insert_audit_finding(
        db_path, finding, now=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    )
    assert record.created_at == "2026-01-02T03:04:05+00:00"


# ===========================================================================
# End to end through the MCP protocol (in-process client)
# ===========================================================================

EXPECTED_TOOLS = {"inspect_schema", "query_claims_db", "search_policy_docs", "submit_audit_finding"}


@pytest.mark.anyio
async def test_protocol_lists_exactly_four_documented_tools(db_path: Path) -> None:
    async with Client(server.mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert set(tools) == EXPECTED_TOOLS
    for tool in tools.values():
        assert tool.description, f"{tool.name} needs a docstring"
        assert tool.output_schema is not None, f"{tool.name} should return structured output"

    submit_schema = tools["submit_audit_finding"].input_schema
    assert submit_schema["properties"]["verdict"]["enum"] == ["approve", "flag_for_review", "deny"]
    assert submit_schema["properties"]["reason"]["minLength"] == 10
    assert set(submit_schema["required"]) == {"claim_id", "verdict", "reason", "policy_citation"}

    for name in ("inspect_schema", "query_claims_db", "search_policy_docs"):
        annotations = tools[name].annotations
        assert annotations is not None and annotations.read_only_hint is True
    write_annotations = tools["submit_audit_finding"].annotations
    assert write_annotations is not None and write_annotations.read_only_hint is False


@pytest.mark.anyio
async def test_protocol_query_returns_structured_content(db_path: Path) -> None:
    async with Client(server.mcp) as client:
        result = await client.call_tool(
            "query_claims_db", {"sql": "SELECT COUNT(*) AS n FROM claims"}
        )

    assert result.is_error is False
    assert result.structured_content == {
        "columns": ["n"],
        "rows": [[25]],
        "row_count": 1,
        "truncated": False,
    }


@pytest.mark.anyio
async def test_protocol_reports_blocked_sql_as_tool_error(db_path: Path) -> None:
    async with Client(server.mcp) as client:
        result = await client.call_tool("query_claims_db", {"sql": "DROP TABLE claims"})

    assert result.is_error is True
    assert "Only SELECT queries are allowed" in result.content[0].text  # type: ignore[union-attr]
    assert _count(db_path, "claims") == 25


@pytest.mark.anyio
async def test_protocol_rejects_invalid_verdict_before_tool_runs(db_path: Path) -> None:
    async with Client(server.mcp) as client:
        result = await client.call_tool(
            "submit_audit_finding",
            {
                "claim_id": "CLM-1001",
                "verdict": "maybe",
                "reason": "This should never be stored.",
                "policy_citation": "auto_basic.md § Covered Losses",
            },
        )

    assert result.is_error is True
    assert "verdict" in result.content[0].text  # type: ignore[union-attr]
    assert _count(db_path, "audit_findings") == 0
