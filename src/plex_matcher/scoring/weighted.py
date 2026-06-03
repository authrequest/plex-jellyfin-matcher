# SPDX-License-Identifier: AGPL-3.0-or-later
"""Weighted scoring + cross-source confirmation + threshold gating.

Composes the per-field signals from :mod:`plex_matcher.scoring.fields`
into a single :class:`~plex_matcher.models.Score`, applies the
cross-source bonus (consensus = right), and decides whether the
result is an auto-match / needs-user-pick / no-match.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..config import Config
from ..models import Candidate, ParsedQuery, Score
from .fields import score_field_signals


def same_entity(a: Candidate, b: Candidate) -> bool:
    """Return True iff two candidates plausibly describe the same entity.

    Per ``docs/ARCHITECTURE.md`` §6.3, we use the precedence
    ``imdb > tmdb > tvdb``: if both candidates carry the same kind of
    external ID, that counts as the same entity. Title-only matches
    are *not* considered sufficient (a movie and its director's cut
    can have identical titles but different IMDb IDs).
    """
    a_ids, b_ids = a.external_ids, b.external_ids
    for kind in ("imdb", "tmdb", "tvdb"):
        a_id = a_ids.get(kind)
        b_id = b_ids.get(kind)
        if a_id and b_id and a_id == b_id:
            return True
    return False


@dataclass(frozen=True, slots=True)
class WeightedScorer:
    """The default scorer. Stateless and thread-safe.

    Wraps a :class:`~plex_matcher.config.Config` so the same scorer
    instance can be shared across requests with different tunings
    (rare, but useful for tests).
    """

    config: Config

    def score(
        self,
        query: ParsedQuery,
        candidate: Candidate,
        all_candidates: Iterable[Candidate],
    ) -> Score:
        """Score a single candidate against the query, with cross-source bonus.

        Args:
            query: The parsed query.
            candidate: The candidate being scored.
            all_candidates: Every candidate returned by every source
                for this query. The scorer walks this list to count
                cross-source confirmations via :func:`same_entity`.

        Returns:
            A :class:`Score` with the weighted sum, per-field signal
            breakdown, and confirmation count.
        """
        signals = score_field_signals(query, candidate)

        # Weighted sum. Use the configured weights (may be tuned).
        weights = self.config.weights
        total = 0.0
        for name, value in signals.items():
            w = weights.get(name, 0.0)
            total += w * value

        # Count cross-source confirmations (excluding self).
        all_list = list(all_candidates)
        confirmations = 0
        for other in all_list:
            if other is candidate:
                continue
            if same_entity(candidate, other):
                confirmations += 1

        # Apply the cross-source bonus, capped.
        bonus = min(
            confirmations * self.config.cross_source_bonus,
            self.config.cross_source_bonus_cap,
        )
        total = min(total + bonus, 1.0)

        return Score(
            total=total,
            field_signals=signals,
            cross_source_confirmations=confirmations,
        )


def threshold_kind(score_value: float, config: Config) -> tuple[str, str | None]:
    """Decide a match kind from a numeric score and the config thresholds.

    Returns a ``(kind, reason)`` tuple where ``kind`` is one of
    ``"auto_match"``, ``"needs_user_pick"``, ``"no_match"``.

    Exposed as a module-level function (not a method) so the controller
    can call it without instantiating a scorer; the scorer is concerned
    only with the numeric math.
    """
    if score_value >= config.strong_match_threshold:
        return ("auto_match", None)
    if score_value >= config.weak_match_threshold:
        return (
            "needs_user_pick",
            f"best score {score_value:.2f} < strong threshold {config.strong_match_threshold:.2f}",
        )
    return (
        "no_match",
        f"best score {score_value:.2f} < weak threshold {config.weak_match_threshold:.2f}",
    )
