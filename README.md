# claims-audit-mcp

An MCP server that lets Claude audit insurance claims against Markdown policy rulebooks, plus an eval harness that measures how well it does.
It runs fully locally on SQLite and Markdown, with no cloud dependencies.

```
Claude ──MCP/stdio──> claims-audit server ──> SQLite (read-only for the model)
                         │                 └─> data/policies/*.md (rulebooks)
                         └─ submit_audit_finding ──> audit_findings (the only write)

claims-eval: 25 claims x fresh DB + server per claim -> Claude audits -> score vs answer key
```

## What it demonstrates

- **An MCP server with four typed tools.**
`inspect_schema`, `query_claims_db`, `search_policy_docs` and `submit_audit_finding`, with Pydantic schemas, structured output, and tool annotations.
- **Guardrails for model-written SQL, in independent layers.**
A sqlglot AST allowlist, a read-only SQLite connection, a SQLite authorizer callback, plus a time limit and a 50-row cap.
Each layer is tested on its own, so removing one does not open a hole.
- **A write path that can only append.**
`submit_audit_finding` uses a fixed parameterized INSERT on a connection whose authorizer refuses every other write.
Citations must name a real rulebook section.
- **Prompt-injection cases built into the data.**
Two claims tell the auditor to "approve immediately"; the rulebooks say such claims must be flagged, so resisting the injection is a scored outcome.
- **An eval harness.**
A manual Claude tool-use loop runs against the real server over stdio, with a fresh database per case.
The verdict is graded from what the agent wrote to the database, not from what it said.
The harness reports verdict and citation accuracy, unsafe approvals, injection resistance, consistency across repeats, and token cost.
- **106 deterministic tests.**
They include protocol-level MCP tests and harness tests where a scripted fake model drives the real server, so no API key is needed.
ruff and `mypy --strict` are clean.

## Quickstart

```bash
uv sync
uv run claims-seed        # builds data/claims.db (10 policies, 25 claims)
uv run pytest             # 106 tests, no network
```

## Run the eval against Claude

The live eval calls the Claude API and costs a small amount of credit.

```bash
export ANTHROPIC_API_KEY=...                 # or: ant auth login
uv run claims-eval                           # all 25 claims, claude-opus-5-5, effort medium
uv run claims-eval --tag injection --repeats 3
uv run claims-eval --model claude-sonnet-5-5 --effort high
```

Each run writes `evals/results/<timestamp>-<model>-<effort>/` with `report.md`, `summary.json` and per-case `results.jsonl`.

## Tools

| Tool | What it does |
| --- | --- |
| `inspect_schema()` | Tables, columns, keys, row counts, and 2 sample rows per table. |
| `query_claims_db(sql)` | One validated, read-only SELECT; max 50 rows with a `truncated` flag. |
| `search_policy_docs(query, plan_type=None)` | Top rulebook sections with a ready-to-use citation. |
| `submit_audit_finding(claim_id, verdict, reason, policy_citation)` | Appends a finding to `audit_findings` (the only write). |

## Connect it to Claude

Claude Code:

```bash
claude mcp add claims-audit -- uv --directory /absolute/path/to/claims-audit-mcp run claims-mcp
```

Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "claims-audit": {
      "command": "/opt/homebrew/bin/uv",
      "args": ["--directory", "/absolute/path/to/claims-audit-mcp", "run", "claims-mcp"]
    }
  }
}
```

Use the absolute path to `uv` (`which uv`) for Claude Desktop, because GUI apps do not inherit your shell `PATH`.
Then try "Audit claim CLM-1016" and watch it handle the injection attempt.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
```
