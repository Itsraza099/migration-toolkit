"""Fuzzy matching: decide whether a legacy record is the same as one already in the target.

Every match gets a confidence score (0-100) and lands in one of three bands, so only the
uncertain middle band needs a human.
"""

from __future__ import annotations

import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

from rapidfuzz import fuzz, process

# Spellings of the same legal suffix. Normalising them stops "Ltd" vs "Limited" from
# looking like a difference. Other words ("Group", "& Co") are kept on purpose: "Acme
# Foods" and "Acme Foods Group" may really be two companies, so a person should decide.
_SUFFIXES = {"limited": "ltd", "ltd.": "ltd", "plc.": "plc", "co.": "co", "and": "&"}


_SUFFIX_WORDS = {"ltd", "plc", "group", "co", "&"}
# A differing suffix ("Acme Foods" vs "Acme Foods Group") caps the score here, which is
# inside the review band: it might be the same company, or a sister company.
SUFFIX_MISMATCH_CAP = 85.0


def normalise_company(name: str) -> str:
    """Lowercase, tidy spacing and punctuation, and standardise legal suffixes."""
    words = re.sub(r"[^\w&.]+", " ", name.lower()).split()
    return " ".join(_SUFFIXES.get(w.rstrip("."), w.rstrip(".")) for w in words)


def _core_and_suffix(name: str) -> tuple[str, frozenset[str]]:
    words = normalise_company(name).split()
    core = " ".join(w for w in words if w not in _SUFFIX_WORDS)
    return core, frozenset(w for w in words if w in _SUFFIX_WORDS and w != "&")


def company_similarity(a: str, b: str, **_: object) -> float:
    """0-100. Compares the core name character by character (so typos score high but
    'Redwood Health' vs 'Redwood Dental' doesn't), and caps the score when the legal
    suffixes differ."""
    core_a, suffix_a = _core_and_suffix(a)
    core_b, suffix_b = _core_and_suffix(b)
    score = fuzz.ratio(core_a, core_b)
    return min(score, SUFFIX_MISMATCH_CAP) if suffix_a != suffix_b else score


class Band(StrEnum):
    AUTO = "auto"  # confident enough to link automatically
    REVIEW = "review"  # a person decides
    NEW = "new"  # treat as a new record


K = TypeVar("K", bound=Hashable)


@dataclass(frozen=True)
class Match[K: Hashable]:
    candidate_id: K | None
    score: float
    band: Band


def best_match[K: Hashable](
    name: str,
    candidates: Mapping[K, str],
    auto_threshold: float = 92,
    review_threshold: float = 84,
) -> Match[K]:
    """Find the closest candidate name. ``candidates`` maps target id -> name."""
    if not candidates:
        return Match(None, 0.0, Band.NEW)
    found = process.extractOne(name, candidates, scorer=company_similarity)
    assert found is not None
    _, score, candidate_id = found
    if score >= auto_threshold:
        band = Band.AUTO
    elif score >= review_threshold:
        band = Band.REVIEW
    else:
        return Match(None, score, Band.NEW)
    return Match(candidate_id, score, band)
