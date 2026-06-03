# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scoring: field-level signals + weighted sum + cross-source bonus.

Public entry points: :class:`WeightedScorer` (default scorer) and
:func:`same_entity` (cross-source dedup helper).
"""

from __future__ import annotations

from .fields import (
    cast_overlap,
    collection_match,
    external_id_bonus,
    runtime_match,
    score_field_signals,
    title_similarity,
    year_match,
)
from .normalize import normalize_title, normalize_title_loose
from .transliterate import transliterate_cjk
from .weighted import WeightedScorer, same_entity, threshold_kind

__all__ = [
    "WeightedScorer",
    "cast_overlap",
    "collection_match",
    "external_id_bonus",
    "normalize_title",
    "normalize_title_loose",
    "runtime_match",
    "same_entity",
    "score_field_signals",
    "threshold_kind",
    "title_similarity",
    "transliterate_cjk",
    "year_match",
]
