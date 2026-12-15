"""Policy rulebook access: parse Markdown sections, search them, and validate citations.

Each `data/policies/<plan_type>.md` file is split on its `## ` headings. A section
is cited as `<filename> § <heading>`, for example `auto_basic.md § Exclusions`.

Path safety has two layers: `plan_type` must look like an identifier, and the
resolved file (after following symlinks) must still sit inside the policy folder.

This module has no MCP dependency; it raises `PolicyDocError` and the server
translates it into a tool error.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from claims_mcp.models import PolicyMatch, PolicySearchResult

CITATION_SEPARATOR = " § "
DEFAULT_RESULT_LIMIT = 5
MAX_EXCERPT_CHARS = 800
_HEADER_WEIGHT = 3.0
_SUFFIXES = ("ing", "ed", "es", "s", "e")  # longest first; "rideshare" ~ "ridesharing"
_MIN_STEM_LENGTH = 4

# Used with fullmatch: unlike `$`, it never accepts a trailing newline.
_PLAN_TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CITATION_RE = re.compile(r"(?P<plan_type>[a-z][a-z0-9_]{0,63})\.md § (?P<section>\S.*)")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    (  # noqa: SIM905 - a word string is easier to read than a 33-line list
        "a an and any are as at be by can do does for from how i if in is it its of on or "
        "the this to was what when where which with"
    ).split()
)


class PolicyDocError(Exception):
    """Invalid plan type, unsafe path, bad query, or unknown citation."""


@dataclass(frozen=True)
class Section:
    filename: str
    header: str
    body: str
    position: int

    @property
    def citation(self) -> str:
        return f"{self.filename}{CITATION_SEPARATOR}{self.header}"


# ---------------------------------------------------------------------------
# Safe file access
# ---------------------------------------------------------------------------


def _is_inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def available_plan_types(policy_dir: Path) -> list[str]:
    """Plan types that have a rulebook inside `policy_dir` (symlinks escaping it are ignored)."""
    return sorted(
        path.stem
        for path in policy_dir.glob("*.md")
        if path.is_file() and _is_inside(path, policy_dir) and _PLAN_TYPE_RE.fullmatch(path.stem)
    )


def resolve_policy_file(policy_dir: Path, plan_type: str) -> Path:
    """Return the rulebook path for `plan_type`, refusing anything outside `policy_dir`."""
    if not _PLAN_TYPE_RE.fullmatch(plan_type):
        raise PolicyDocError(
            f"Invalid plan_type {plan_type!r}: use a plan name such as "
            f"{', '.join(available_plan_types(policy_dir)) or 'auto_basic'}."
        )
    root = policy_dir.resolve()
    candidate = (root / f"{plan_type}.md").resolve()
    if not candidate.is_relative_to(root):
        raise PolicyDocError(f"plan_type {plan_type!r} resolves outside the policy folder.")
    if not candidate.is_file():
        raise PolicyDocError(
            f"Unknown plan_type {plan_type!r}. "
            f"Available: {', '.join(available_plan_types(policy_dir))}."
        )
    return candidate


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_sections(path: Path) -> list[Section]:
    """Split a rulebook into `## ` sections. Text before the first `## ` is ignored."""
    sections: list[Section] = []
    header: str | None = None
    lines: list[str] = []

    def flush() -> None:
        if header is not None:
            sections.append(Section(path.name, header, "\n".join(lines).strip(), len(sections)))

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            flush()
            header, lines = line[3:].strip(), []
        else:
            lines.append(line)
    flush()
    return sections


def load_sections(policy_dir: Path, plan_type: str | None = None) -> list[Section]:
    plan_types = [plan_type] if plan_type is not None else available_plan_types(policy_dir)
    return [
        section
        for name in plan_types
        for section in parse_sections(resolve_policy_file(policy_dir, name))
    ]


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def _stem(word: str) -> str:
    """Strip one common English suffix so "flooding", "floods" and "flood" compare equal."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= _MIN_STEM_LENGTH:
            return word[: -len(suffix)]
    return word


def _tokenize(text: str) -> list[str]:
    return [_stem(word) for word in _TOKEN_RE.findall(text.lower()) if word not in _STOPWORDS]


def _score(terms: list[str], section: Section) -> float:
    """Each matched term counts once in the header (weighted) and log-scaled in the body.

    Log scaling means a section matching three different query terms beats one that
    repeats a single term many times.
    """
    header_words = _tokenize(section.header)
    body_words = _tokenize(section.body)
    score = 0.0
    for term in terms:
        if term in header_words:
            score += _HEADER_WEIGHT
        score += math.log1p(body_words.count(term))
    return round(score, 3)


def _excerpt(body: str) -> str:
    if len(body) <= MAX_EXCERPT_CHARS:
        return body
    return body[:MAX_EXCERPT_CHARS].rsplit(" ", 1)[0] + " ..."


def search_policy_docs(
    policy_dir: Path,
    query: str,
    plan_type: str | None = None,
    *,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> PolicySearchResult:
    """Rank rulebook sections by keyword overlap with `query`."""
    terms = sorted(set(_tokenize(query)))
    if not terms:
        raise PolicyDocError("Query must contain at least one search term.")

    scored = [
        (score, section)
        for section in load_sections(policy_dir, plan_type)
        if (score := _score(terms, section)) > 0
    ]
    scored.sort(key=lambda item: (-item[0], item[1].filename, item[1].position))

    matches = [
        PolicyMatch(
            filename=section.filename,
            section_header=section.header,
            citation=section.citation,
            score=score,
            excerpt=_excerpt(section.body),
        )
        for score, section in scored[:limit]
    ]
    return PolicySearchResult(query=query, plan_type=plan_type, matches=matches)


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------


def validate_citation(policy_dir: Path, citation: str) -> str:
    """Check that `citation` names a real section; return it in canonical form."""
    match = _CITATION_RE.fullmatch(citation.strip())
    if match is None:
        raise PolicyDocError(
            f"policy_citation {citation!r} must look like '<plan_type>.md § <Section>', "
            "for example 'auto_basic.md § Exclusions'."
        )
    sections = parse_sections(resolve_policy_file(policy_dir, match["plan_type"]))
    wanted = match["section"].strip().casefold()
    for section in sections:
        if section.header.casefold() == wanted:
            return section.citation
    valid = ", ".join(section.header for section in sections)
    raise PolicyDocError(
        f"policy_citation {citation!r} names no section of {match['plan_type']}.md. "
        f"Valid sections: {valid}."
    )
