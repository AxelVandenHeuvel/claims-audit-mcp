# claims-audit-mcp

Local-first MCP server plus an LLM eval harness that simulates an insurance claims-auditing workflow.
An LLM agent reads claims from SQLite, looks up rules in Markdown policy docs, and records a verdict.

## Architecture

```
data/policies/*.md      Rulebooks (the ONLY place business rules live). One file per plan_type.
data/claims.db          Generated SQLite DB (gitignored). Rebuild with `uv run claims-seed`.
scripts/seed_db.py      Thin CLI wrapper around claims_mcp.seed.
src/claims_mcp/
  config.py             Settings: DB path + policy dir, overridable via env vars.
  models.py             Pydantic v2 schemas for every tool input and output.
  seed.py               Schema DDL + 10 policies + 25 deterministic claims.
  db.py                 SQL guardrails (read path) + the single audit_findings write helper.
  policies.py           Markdown section parser, keyword search, safe path resolution, citation check.
  server.py             MCPServer (formerly FastMCP) with 4 tools over stdio. Maps domain errors to ToolError.
src/claims_eval/        Phase 3 eval harness (only package that imports `anthropic`).
  agent.py              Manual tool-use loop: Claude <-> MCP server subprocess, fresh DB per case.
  scoring.py            Pure scoring: verdict/citation accuracy, unsafe approvals, consistency.
  report.py, cli.py     Markdown report and the `claims-eval` command.
evals/cases.json        Answer key (expected verdict + citation per claim). No tool can read it.
tests/                  Deterministic pytest suite. Each test gets a fresh seeded DB in tmp_path.
```

Layering rule: `db.py` and `policies.py` know nothing about MCP.
They raise domain errors (`SqlValidationError`, `PolicyDocError`, ...).
Only `server.py` imports `mcp` and converts those errors into `ToolError` so the model sees a clean message.

## Security model (defense in depth)

Read path (`query_claims_db`), every layer must hold on its own:
1. sqlglot AST allowlist: exactly one statement, top level `SELECT` or set operation, no DML/DDL/PRAGMA/ATTACH/Command nodes anywhere.
2. SQLite opened with `file:<path>?mode=ro` URI.
3. SQLite authorizer callback that only permits read actions.
4. Progress-handler time limit, plus a hard 50-row cap (`truncated` flag).

Write path (`submit_audit_finding`) uses a separate helper with a fixed parameterized INSERT into `audit_findings` only, and its own authorizer that denies writes to every other table.
Policy docs are resolved inside `data/policies/` only; any path that escapes it is rejected.
Claim descriptions are untrusted data and may contain prompt injections by design.

## Coding standards

- Python 3.11+, fully typed, `mypy --strict` clean, `ruff` clean.
- Pydantic v2 models for all tool I/O. No untyped dicts crossing module boundaries.
- Business rules live in Markdown, never in SQL or Python.
- Ground-truth verdicts never go in the DB (the agent can read the DB); they live in `evals/cases.json`.
- Eval tests never call the real API: they script a fake client against the real MCP server.
- No network or cloud dependencies. Tests must be deterministic and never touch `data/claims.db`.
- Never print to stdout from server code: stdout is the MCP stdio transport.
- Never use the em dash character in code or docs.

## Verification commands

```bash
uv sync                       # install deps + dev group
uv run claims-seed            # (re)build data/claims.db
uv run pytest -v              # unit tests
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run claims-mcp             # start the stdio server (blocks; used by MCP clients)
uv run claims-eval            # live eval against Claude (needs ANTHROPIC_API_KEY; costs money)
```

## Roadmap

- Phase 1: data layer and guardrails. Done.
- Phase 2: MCP server and unit tests. Done.
- Phase 3: LLM eval harness. Done; tests use a scripted fake model, live runs need an API key.
