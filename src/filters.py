"""
filters.py — exclusion rules: markets the copy bot must NEVER touch.

Purpose: run your OWN bets (e.g. an Elon/Trump tweet-count bot) in the SAME wallet
without the copy bot fighting them. A position that matches an exclusion rule is removed
from BOTH the target's book and my own book BEFORE the strategy sees it, so it is never
bought, never sold, and never counted toward bankroll sizing — it just sits, untouched.

A "rule" is an AND-group of case-folded substrings. A position matches a rule when EVERY
term in the group is a substring of its searchable text (title + slug + eventSlug). A
position is EXCLUDED if it matches ANY rule. Matching on substrings (not exact ids) is
the whole point: the tweet markets recur WEEKLY with brand-new conditionIds, but their
title/slug always contains "tweet" plus the person's name — so a keyword rule auto-covers
next week's markets with zero upkeep, exactly what an id list could never do.

.env spec format (IGNORE_MARKET_RULES): rules separated by commas, AND-terms by "+".
    "tweet+musk, tweet+elon, tweet+trump"
parses to (("tweet","musk"), ("tweet","elon"), ("tweet","trump")).
"""
from __future__ import annotations

from .data_api import Position

# Rules = tuple of AND-groups; each group is a tuple of lowercase substrings.
Rules = tuple


def parse_rules(spec: str) -> tuple[tuple[str, ...], ...]:
    """Parse an IGNORE_MARKET_RULES string into normalized rules.

    Empty/blank terms and groups are dropped, everything is lower-cased and stripped.
    A blank spec yields an empty tuple (filter disabled — nothing excluded).
    """
    rules: list[tuple[str, ...]] = []
    for group in (spec or "").split(","):
        terms = tuple(t.strip().lower() for t in group.split("+") if t.strip())
        if terms:
            rules.append(terms)
    return tuple(rules)


def _haystack(p: Position) -> str:
    """The case-folded text a rule's terms are matched against."""
    slug = str(p.slug or "")
    event_slug = str(p.event_slug or "")
    return f"{p.title} {slug} {event_slug}".lower()


def is_excluded(p: Position, rules: tuple[tuple[str, ...], ...]) -> bool:
    """True if `p` matches ANY rule (every term of that rule is in its searchable text)."""
    if not rules:
        return False
    text = _haystack(p)
    return any(all(term in text for term in group) for group in rules)


def partition(
    positions: list[Position], rules: tuple[tuple[str, ...], ...],
) -> tuple[list[Position], list[Position]]:
    """Split positions into (kept, excluded). `excluded` is for logging/visibility only."""
    kept: list[Position] = []
    excluded: list[Position] = []
    for p in positions:
        (excluded if is_excluded(p, rules) else kept).append(p)
    return kept, excluded
