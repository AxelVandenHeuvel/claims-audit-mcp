"""Create and seed data/claims.db.

Usage:
    uv run python scripts/seed_db.py [--db PATH]
    uv run claims-seed [--db PATH]      # same thing, installed console script

The schema and data live in `claims_mcp.seed` so tests can build identical databases.
"""

from claims_mcp.seed import main

if __name__ == "__main__":
    main()
