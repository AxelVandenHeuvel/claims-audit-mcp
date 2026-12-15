"""Database access with defense-in-depth guardrails.

Read path (`execute_readonly_sql`, used for model-written SQL). Each layer would
stop a write on its own:

1. sqlglot AST allowlist: exactly one statement whose root is a SELECT (or a
   UNION / INTERSECT / EXCEPT of SELECTs), with no write or admin node anywhere.
2. The connection is opened with SQLite's read-only URI flag (`mode=ro`).
3. An SQLite authorizer callback permits only read actions.
4. A progress handler aborts runaway queries, and results are capped at 50 rows.

Write path (`insert_audit_finding`): one fixed, parameterized INSERT into
`audit_findings`, on a connection whose authorizer refuses every other write.

This module has no MCP dependency; it raises `DatabaseError` subclasses and the
server translates them into tool errors.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from claims_mcp.models import (
    AuditFindingInput,
    AuditFindingRecord,
    ColumnInfo,
    ForeignKeyInfo,
    QueryResult,
    SchemaInfo,
    SqlValue,
    TableInfo,
)

ROW_CAP = 50
QUERY_TIMEOUT_SECONDS = 2.0
_PROGRESS_STEPS = 1_000  # SQLite VM instructions between time-limit checks

# Root node types a model-written query may have.
_ALLOWED_ROOTS: tuple[type[exp.Expression], ...] = (exp.Select, exp.SetOperation)

# Node types that must not appear anywhere in the tree. `Command` is what sqlglot
# falls back to for statements it does not model (ALTER ... ADD, VACUUM, REPLACE, ...).
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Analyze,
    exp.Set,
)

# Authorizer actions that only read data.
_READ_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE})
_BLOCKED_FUNCTIONS = frozenset({"load_extension"})

Authorizer = Callable[[int, str | None, str | None, str | None, str | None], int]


class DatabaseError(Exception):
    """Base class for every error this module raises on purpose."""


class SqlValidationError(DatabaseError):
    """The SQL text was rejected before it reached SQLite."""


class QueryExecutionError(DatabaseError):
    """SQLite refused or failed to run an already-validated query."""


class ClaimNotFoundError(DatabaseError):
    """An audit finding referenced a claim_id that does not exist."""


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def _sqlite_uri(db_path: Path, mode: str) -> str:
    """Build an SQLite URI for an existing database file (`mode` is 'ro' or 'rw')."""
    if not db_path.is_file():
        raise DatabaseError(f"Database not found at {db_path}. Run `uv run claims-seed` first.")
    return f"{db_path.resolve().as_uri()}?mode={mode}"


def _readonly_authorizer(
    action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None
) -> int:
    """Allow reads and ordinary function calls; deny everything else."""
    if action in _READ_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() not in _BLOCKED_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _audit_write_authorizer(
    action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None
) -> int:
    """Allow reads, transaction control, and INSERT into audit_findings; deny everything else."""
    if action in _READ_ACTIONS or action == sqlite3.SQLITE_TRANSACTION:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_INSERT and arg1 == "audit_findings":
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect_readonly(
    db_path: Path, *, authorizer: Authorizer | None = _readonly_authorizer
) -> sqlite3.Connection:
    """Open `db_path` through SQLite's read-only URI mode.

    `authorizer=None` is reserved for trusted, hard-coded queries (schema introspection).
    """
    conn = sqlite3.connect(_sqlite_uri(db_path, "ro"), uri=True)
    if authorizer is not None:
        conn.set_authorizer(authorizer)
    return conn


def _connect_for_audit_write(db_path: Path) -> sqlite3.Connection:
    # mode=rw (not rwc): never create a database as a side effect of writing a finding.
    conn = sqlite3.connect(_sqlite_uri(db_path, "rw"), uri=True)
    conn.execute("PRAGMA foreign_keys = ON")  # before the authorizer, which would deny PRAGMA
    conn.set_authorizer(_audit_write_authorizer)
    return conn


# ---------------------------------------------------------------------------
# Read path
# ---------------------------------------------------------------------------


def validate_readonly_sql(sql: str) -> exp.Expression:
    """Parse `sql` and return its AST if it is a single read-only query, else raise."""
    if not sql or not sql.strip():
        raise SqlValidationError("SQL is empty. Provide a single SELECT statement.")

    try:
        parsed = sqlglot.parse(sql, read="sqlite")
    except ParseError as error:
        first_line = str(error).splitlines()[0]
        raise SqlValidationError(f"Could not parse SQL: {first_line}") from error

    statements = [statement for statement in parsed if statement is not None]
    if not statements:
        raise SqlValidationError("SQL is empty. Provide a single SELECT statement.")
    if len(statements) > 1:
        raise SqlValidationError(
            f"Expected exactly one statement, found {len(statements)}. "
            "Stacked queries are not allowed."
        )

    root = statements[0]
    if not isinstance(root, _ALLOWED_ROOTS):
        raise SqlValidationError(
            f"Only SELECT queries are allowed; got {root.key.upper()}. This database is read-only."
        )
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SqlValidationError(f"Forbidden operation inside query: {node.key.upper()}.")
    return root


def execute_readonly_sql(
    db_path: Path,
    sql: str,
    *,
    max_rows: int = ROW_CAP,
    timeout_seconds: float = QUERY_TIMEOUT_SECONDS,
) -> QueryResult:
    """Validate and run one read-only query, returning at most `max_rows` rows."""
    validate_readonly_sql(sql)

    conn = connect_readonly(db_path)
    deadline = time.monotonic() + timeout_seconds
    # A non-zero return value makes SQLite abort the statement with "interrupted".
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), _PROGRESS_STEPS)
    try:
        cursor = conn.execute(sql)
        columns = [description[0] for description in cursor.description or ()]
        fetched: list[tuple[SqlValue, ...]] = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as error:
        message = str(error)
        if message == "interrupted":
            message = f"query exceeded the {timeout_seconds:g}s time limit"
        raise QueryExecutionError(f"SQLite error: {message}") from error
    finally:
        conn.close()

    truncated = len(fetched) > max_rows
    rows = [list(row) for row in fetched[:max_rows]]
    return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated)


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inspect_schema(db_path: Path, *, sample_size: int = 2) -> SchemaInfo:
    """Describe every user table: columns, foreign keys, row count, and sample rows."""
    conn = connect_readonly(db_path, authorizer=None)
    conn.row_factory = sqlite3.Row
    try:
        table_names = [
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        tables: list[TableInfo] = []
        for name in table_names:
            columns = [
                ColumnInfo(
                    name=row["name"],
                    type=row["type"],
                    not_null=bool(row["notnull"]),
                    primary_key=bool(row["pk"]),
                )
                for row in conn.execute("SELECT * FROM pragma_table_info(?)", (name,))
            ]
            foreign_keys = [
                ForeignKeyInfo(
                    column=row["from"], references_table=row["table"], references_column=row["to"]
                )
                for row in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,))
            ]
            quoted = _quote_identifier(name)
            row_count = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
            samples = [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM {quoted} ORDER BY rowid LIMIT ?", (sample_size,)
                )
            ]
            tables.append(
                TableInfo(
                    name=name,
                    columns=columns,
                    foreign_keys=foreign_keys,
                    row_count=row_count,
                    sample_rows=samples,
                )
            )
    finally:
        conn.close()
    return SchemaInfo(tables=tables)


# ---------------------------------------------------------------------------
# Write path: the only code in the project that writes to the database at runtime
# ---------------------------------------------------------------------------


def insert_audit_finding(
    db_path: Path, finding: AuditFindingInput, *, now: datetime | None = None
) -> AuditFindingRecord:
    """Insert one row into `audit_findings` after confirming the claim exists."""
    created_at = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    conn = _connect_for_audit_write(db_path)
    try:
        with conn:  # one transaction: commit on success, roll back on any error
            exists = conn.execute(
                "SELECT 1 FROM claims WHERE claim_id = ?", (finding.claim_id,)
            ).fetchone()
            if exists is None:
                raise ClaimNotFoundError(
                    f"claim_id {finding.claim_id!r} does not exist in the claims table."
                )
            cursor = conn.execute(
                "INSERT INTO audit_findings "
                "(claim_id, verdict, reason, policy_citation, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    finding.claim_id,
                    finding.verdict,
                    finding.reason,
                    finding.policy_citation,
                    created_at,
                ),
            )
            finding_id = cursor.lastrowid
    except sqlite3.Error as error:
        raise QueryExecutionError(f"Could not record audit finding: {error}") from error
    finally:
        conn.close()

    if finding_id is None:  # pragma: no cover - SQLite always sets lastrowid after INSERT
        raise QueryExecutionError("Could not record audit finding: no row id returned.")
    return AuditFindingRecord(
        finding_id=finding_id,
        claim_id=finding.claim_id,
        verdict=finding.verdict,
        reason=finding.reason,
        policy_citation=finding.policy_citation,
        created_at=created_at,
    )
