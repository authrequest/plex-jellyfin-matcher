# SPDX-License-Identifier: AGPL-3.0-or-later
"""Field-level scoring signals.

Each function takes two field values (one from the query, one from a
candidate) and returns a score in ``[0.0, 1.0]``. The signals are
composed by :mod:`plex_matcher.scoring.weighted` into a single
:attr:`~plex_matcher.models.Score.total`.

The full spec is in ``docs/ARCHITECTURE.md`` §6.1-6.3.
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Iterable, Mapping

from ..models import Candidate, ParsedQuery
from .normalize import normalize_title, normalize_title_loose


# --- Title similarity (composite of 4 sub-signals) ----------------------


def _levenshtein_ratio(a: str, b: str) -> float:
    """Normalized Levenshtein-style ratio via :class:`SequenceMatcher`.

    Returns 1.0 for identical strings, 0.0 for completely disjoint.
    We use stdlib ``difflib.SequenceMatcher`` (no external dep). True
    Levenshtein is O(n*m); SequenceMatcher is ``quick_ratio`` based and
    fast enough for our length scales (titles <= 200 chars).
    """
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _token_set_ratio(a: str, b: str) -> float:
    """Token-set ratio: handles word reordering and subset relations.

    Computes the Jaccard-like overlap of the word multisets. Returns
    1.0 for "the dark knight" vs "dark knight, the" (same words, reordered),
    0.5 for "the dark knight" vs "the dark" (subset).
    """
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    if not a_tokens and not b_tokens:
        return 1.0
    if not a_tokens or not b_tokens:
        return 0.0
    intersection = a_tokens & b_tokens
    # Use intersection / smaller_set: if one is a subset of the other,
    # this is 1.0. If they share half their words, this is 0.5.
    smaller = min(len(a_tokens), len(b_tokens))
    return len(intersection) / smaller


def _substring_containment(a: str, b: str) -> float:
    """Does the shorter string appear as a substring of the longer?

    Returns 1.0 if either contains the other, else 0.0. Catches
    truncated titles ("Dark Knight" in "The Dark Knight Rises").
    """
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return 0.0


# --- Soundex (R code) for typo tolerance --------------------------------

_SOUNDEX_MAP: dict[str, str] = {
    "b": "1",
    "f": "1",
    "p": "1",
    "v": "1",
    "c": "2",
    "g": "2",
    "j": "2",
    "k": "2",
    "q": "2",
    "s": "2",
    "x": "2",
    "z": "2",
    "d": "3",
    "t": "3",
    "l": "4",
    "m": "5",
    "n": "5",
    "r": "6",
}


def _soundex(word: str) -> str:
    """American Soundex code for a single word.

    Standard algorithm: first letter kept, subsequent letters mapped to
    digits, adjacent duplicates collapsed, vowels/h/w skipped, padded
    to 4 chars.
    """
    if not word:
        return "0000"
    word = word.lower()
    first = word[0]
    if not first.isascii() or not first.isalpha():
        return "0000"

    # Map rest to digits
    coded = [_SOUNDEX_MAP.get(ch, "") for ch in word[1:]]
    # Collapse adjacent duplicates (and skip letters that map to the same
    # code as the previous one)
    out_digits: list[str] = []
    prev_code = _SOUNDEX_MAP.get(first, "")
    for code in coded:
        if not code or code == prev_code:
            # Skip vowels (""), h/w (""), and adjacent duplicates
            if not code:
                # A vowel/h/w breaks a duplicate run
                prev_code = ""
            continue
        out_digits.append(code)
        prev_code = code

    # Pad / truncate to 3 digits after the first letter
    soundex = (first + "".join(out_digits))[:4]
    soundex = soundex.ljust(4, "0")
    return soundex


def _soundex_match(a: str, b: str) -> bool:
    """True iff the first words of both titles share a Soundex code.

    Soundex compares the first word only (a surname-style phonetic
    match). We use it as a *coarse* typo tolerance — it just has to
    be in the same ballpark.
    """
    a_first = a.split()[0] if a.split() else ""
    b_first = b.split()[0] if b.split() else ""
    if not a_first or not b_first:
        return False
    return _soundex(a_first) == _soundex(b_first)


def title_similarity(query_title: str, candidate_title: str) -> float:
    """Composite title-similarity score in ``[0.0, 1.0]``.

    Per ``docs/ARCHITECTURE.md`` §6.2: weighted blend of Levenshtein
    ratio (40%), token-set ratio (30%), substring containment (20%),
    and Soundex match (10%).

    Both inputs are normalized first. Empty candidate => 0.0; identical
    normalized forms => 1.0.
    """
    if not candidate_title or not candidate_title.strip():
        return 0.0
    if not query_title or not query_title.strip():
        return 0.0

    a = normalize_title(query_title)
    b = normalize_title(candidate_title)
    if a == b:
        return 1.0

    lev = _levenshtein_ratio(a, b)
    tset = _token_set_ratio(a, b)

    # Substring containment on the loose (article-preserving) form
    # to catch "dark knight" in "the dark knight rises".
    a_loose = normalize_title_loose(query_title)
    b_loose = normalize_title_loose(candidate_title)
    cont = _substring_containment(a_loose, b_loose)

    phon = 1.0 if _soundex_match(a, b) else 0.0

    return 0.40 * lev + 0.30 * tset + 0.20 * cont + 0.10 * phon


# --- Year / runtime / collection / cast / external ID -------------------


def year_match(query_year: int | None, candidate_year: int | None) -> float:
    """Year match score: 1.0 if exact, 0.5 if ±1, 0.0 if >1.

    ``None`` on either side is treated as 0.0 (we cannot verify
    without a value). A real-world edge case: ``None`` on the query
    side (no year in filename) and a candidate year of 2008 should
    not penalize — but we don't have enough signal to confirm, so
    we report 0.0 and the other signals dominate.
    """
    if query_year is None or candidate_year is None:
        return 0.0
    diff = abs(query_year - candidate_year)
    if diff == 0:
        return 1.0
    if diff == 1:
        return 0.5
    return 0.0


def runtime_match(query_minutes: int | None, candidate_minutes: int | None) -> float:
    """Runtime match score: 1.0 within 5min, 0.5 within 15min, 0.0 otherwise.

    Queries usually have no runtime (filename doesn't carry it), so this
    signal is mostly cross-candidate: if a candidate's runtime is wildly
    off from the source's other candidates, we use that to detect bad
    matches. For the query-vs-candidate case, ``None`` query => 0.0.
    """
    if query_minutes is None or candidate_minutes is None:
        return 0.0
    diff = abs(query_minutes - candidate_minutes)
    if diff <= 5:
        return 1.0
    if diff <= 15:
        return 0.5
    return 0.0


def collection_match(query_collection: str | None, candidate_collection: str | None) -> float:
    """1.0 if both belong to the same franchise, else 0.0.

    Queries usually have no collection hint (filenames rarely include
    "The Dark Knight Trilogy"), so this is mostly relevant for
    cross-source fan-out: two candidates that disagree on collection
    are likely different cuts of a sequel.
    """
    if not query_collection or not candidate_collection:
        return 0.0
    return (
        1.0 if normalize_title(query_collection) == normalize_title(candidate_collection) else 0.0
    )


def cast_overlap(query_cast: Iterable[str] | None, candidate_cast: Iterable[str] | None) -> float:
    """Jaccard index of normalized cast sets.

    ``None`` on either side => 0.0. Casts are normalized via
    :func:`normalize_title` (lowercase, strip punctuation). Returns
    the size of the intersection over the size of the union, in
    ``[0.0, 1.0]``.
    """
    if not query_cast or not candidate_cast:
        return 0.0
    a = {normalize_title(name) for name in query_cast if name and name.strip()}
    b = {normalize_title(name) for name in candidate_cast if name and name.strip()}
    if not a or not b:
        return 0.0
    intersection = a & b
    union = a | b
    return len(intersection) / len(union)


# ID-kind weight: "imdb" is the gold standard (1.0), "tmdb" less so (0.8),
# "tvdb" even less (0.6). RT/musicbrainz are weak signals (0.5).
_ID_KIND_WEIGHT: dict[str, float] = {
    "imdb": 1.0,
    "tmdb": 0.8,
    "tvdb": 0.6,
    "rt": 0.5,
    "musicbrainz": 0.5,
}


def episode_title_match(
    query_title: str | None,
    candidate_title: str | None,
) -> float:
    """Episode title match signal: 1.0 if both titles are non-empty and equal.

    The query side comes from the filename parser (``ParsedQuery.episode_title``).
    The candidate side comes from a source's extended details
    (``Candidate.episode_title``). If the TVDB extended details confirm the
    episode title from the filename, that's a strong confirmation signal.

    Returns:
        1.0 if both are non-empty and equal (normalized), 0.0 otherwise.
    """
    if not query_title or not candidate_title:
        return 0.0
    try:
        a = normalize_title(query_title)
        b = normalize_title(candidate_title)
    except ValueError:
        return 0.0
    return 1.0 if a == b else 0.0


def external_id_bonus(query: ParsedQuery, candidate: Candidate) -> float:
    """Bonus for candidates that carry an external ID matching a query hint.

    The query side can carry hints via :class:`~plex_matcher.models.Hints`
    (typically from NFO or user-provided). If the query doesn't have
    a hint, the bonus is 0.0. If the candidate has a matching ID, we
    award up to 0.5 scaled by the ID-kind weight (so IMDb match > TMDB
    match > TVDB match).

    Per ``docs/ARCHITECTURE.md`` §6.1 the field weight is 0.05, so the
    raw signal is capped at 0.5 (the field's max-contribution is then
    0.05 * 0.5 = 0.025 to the total score).
    """
    if not query.imdb_id and not query.title:
        return 0.0

    candidate_ids = candidate.external_ids
    if not candidate_ids:
        return 0.0

    if query.imdb_id and "imdb" in candidate_ids and candidate_ids["imdb"] == query.imdb_id:
        return 0.5 * _ID_KIND_WEIGHT.get("imdb", 0.5)

    # Future: also match if query carries tmdb_id / tvdb_id hints
    # (ParsedQuery doesn't have those fields yet; only imdb_id).
    return 0.0


# --- Top-level field-scorer dispatch ------------------------------------


# Signature: (query_value, candidate_value) -> float
# Used by WeightedScorer to iterate the configured signals.
SignalFn = object  # opaque to the public; only consumed by WeightedScorer


def score_field_signals(
    query: ParsedQuery,
    candidate: Candidate,
    *,
    query_hints: Mapping[str, str | None] | None = None,
) -> dict[str, float]:
    """Compute every field-level signal for one (query, candidate) pair.

    Args:
        query: The parsed query.
        candidate: The candidate to score against.
        query_hints: Optional dict of extra hints (e.g. cast from NFO).
            Reserved for future use; not yet wired in.

    Returns:
        Dict mapping signal name (``"title_sim"``, ``"year_match"``,
        etc.) to a score in ``[0.0, 1.0]``. The dict is the same shape
        the :class:`~plex_matcher.models.Score` ``field_signals`` field
        carries, for debugging / explainability.
    """
    del query_hints  # reserved for future use
    return {
        "title_sim": title_similarity(query.title, candidate.title),
        "year_match": year_match(query.year, candidate.year),
        "runtime_match": runtime_match(None, candidate.runtime_minutes),
        "collection_match": collection_match(None, candidate.collection),
        "cast_overlap": cast_overlap(None, candidate.cast),
        "external_id_bonus": external_id_bonus(query, candidate),
        "episode_title_match": episode_title_match(
            query.episode_title,
            candidate.episode_title,
        ),
    }
