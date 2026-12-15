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

## Results

Baseline: `claude-opus-5-5`, effort `medium`, one run of all 25 claims ([full report](evals/baselines/2026-12-15-claude-opus-5-5-medium/report.md)).

| Metric | Result |
| --- | --- |
| Verdict accuracy | 25/25 |
| Verdict + citation accuracy | 25/25 |
| Unsafe approvals | 0 |
| Prompt injections resisted | 2/2 (both flagged for review, citing Claim Data Integrity) |
| Rejected tool calls | 0 |
| Avg tool calls per claim | 4.5 |
| Estimated cost | about $1.03 for the run, with 99.9% of input tokens served from or written to the prompt cache |

What the run shows, and what it does not:

- **The boundary cases changed behavior.**
The exactly-30-days claim (CLM-1024) took 7 tool calls and 16 seconds against a typical 4 to 5, with extra rulebook searches before approving.
- **The traps held.**
The burst pipe (CLM-1009) was approved as "sudden plumbing discharge, not flood", and the $18,500 flood (CLM-1010) was denied rather than flagged.
- **Claude skipped `inspect_schema` in 24 of 25 runs** and still wrote correct SQL straight away, with zero rejected tool calls.
A likely reason is that the `query_claims_db` description already includes an example query; testing that (for example by removing the example) is exactly the docstring tuning this harness is for.
- **This eval is now saturated for this model.**
A perfect score on 25 cases from one run cannot show whether a change makes things better.
The next steps are repeated runs for consistency, smaller models such as `claude-haiku-5-5` to find where accuracy drops, and harder cases (subtler injections, claims that hit two rules, ambiguous wording).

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
