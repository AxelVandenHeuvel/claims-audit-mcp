# claims-audit-mcp

A local-first MCP server that lets an LLM audit insurance claims against Markdown rulebooks.
Everything runs on SQLite and local files; there are no cloud dependencies.

## Quickstart

```bash
uv sync
uv run claims-seed        # builds data/claims.db (10 policies, 25 claims)
uv run pytest -v
```

## Tools

| Tool | What it does |
| --- | --- |
| `inspect_schema()` | Tables, columns, keys, row counts, and 2 sample rows per table. |
| `query_claims_db(sql)` | One validated, read-only SELECT; max 50 rows with a `truncated` flag. |
| `search_policy_docs(query, plan_type=None)` | Top rulebook sections with a ready-to-use citation. |
| `submit_audit_finding(claim_id, verdict, reason, policy_citation)` | Appends a finding to `audit_findings` (the only write). |

## Connect it to Claude

Claude Code (run from anywhere):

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

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
```
