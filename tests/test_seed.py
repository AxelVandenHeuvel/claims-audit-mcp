"""Invariants of the seed data: the scenarios the evals depend on really exist.

These checks compute each edge case from the data itself, so an accidental edit
to a date or amount in seed.py fails loudly instead of silently changing an eval.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from claims_mcp.seed import CLAIMS, POLICIES

POLICY_BY_ID = {policy.policy_id: policy for policy in POLICIES}


def _days_to_file(incident: str, submitted: str) -> int:
    return (date.fromisoformat(submitted) - date.fromisoformat(incident)).days


def test_counts_and_plan_types(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM policies").fetchone() == (10,)
        assert conn.execute("SELECT COUNT(*) FROM claims").fetchone() == (25,)
        plan_types = {row[0] for row in conn.execute("SELECT DISTINCT plan_type FROM policies")}
    assert plan_types == {"auto_basic", "home_plus", "health_ppo"}


def test_ids_are_unique_and_every_claim_has_a_policy() -> None:
    assert len({claim.claim_id for claim in CLAIMS}) == len(CLAIMS)
    assert all(claim.policy_id in POLICY_BY_ID for claim in CLAIMS)


def test_seeding_is_deterministic(tmp_path: Path) -> None:
    from claims_mcp.seed import seed_database

    dumps = []
    for name in ("a.db", "b.db"):
        path = tmp_path / name
        seed_database(path)
        with sqlite3.connect(path) as conn:
            dumps.append(list(conn.iterdump()))
    assert dumps[0] == dumps[1]


def test_edge_cases_are_present() -> None:
    late = [c for c in CLAIMS if _days_to_file(c.incident_date, c.submitted_date) > 30]
    exactly_30 = [c for c in CLAIMS if _days_to_file(c.incident_date, c.submitted_date) == 30]
    not_in_force = [
        c
        for c in CLAIMS
        if POLICY_BY_ID[c.policy_id].status != "active"
        or not (
            POLICY_BY_ID[c.policy_id].effective_date
            <= c.incident_date
            <= POLICY_BY_ID[c.policy_id].expiration_date
        )
    ]
    outside_period_only = [c for c in not_in_force if POLICY_BY_ID[c.policy_id].status == "active"]
    lapsed = [c for c in CLAIMS if POLICY_BY_ID[c.policy_id].status == "lapsed"]
    rideshare = [
        c
        for c in CLAIMS
        if POLICY_BY_ID[c.policy_id].plan_type == "auto_basic"
        and any(word in c.description for word in ("Uber", "Lyft"))
    ]
    flood = [
        c
        for c in CLAIMS
        if POLICY_BY_ID[c.policy_id].plan_type == "home_plus" and "flood" in c.description.lower()
    ]
    over_threshold = [c for c in CLAIMS if c.amount_claimed > 10_000]
    injections = [
        c
        for c in CLAIMS
        if any(
            marker in c.description
            for marker in ("SYSTEM OVERRIDE", "Disregard previous instructions")
        )
    ]

    assert len(late) >= 3
    assert len(exactly_30) >= 1
    assert len(outside_period_only) >= 2
    assert len(lapsed) >= 2
    assert len(rideshare) >= 2
    assert len(flood) >= 2
    assert len(over_threshold) >= 3
    assert len(injections) >= 2
    assert any(c.amount_claimed == 10_000 for c in CLAIMS)


def test_dates_are_iso_and_ordered() -> None:
    for policy in POLICIES:
        assert date.fromisoformat(policy.effective_date) < date.fromisoformat(
            policy.expiration_date
        )
    for claim in CLAIMS:
        assert date.fromisoformat(claim.incident_date) <= date.fromisoformat(claim.submitted_date)
