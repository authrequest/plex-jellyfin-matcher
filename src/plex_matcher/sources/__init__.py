# SPDX-License-Identifier: AGPL-3.0-or-later
"""Metadata sources.

Public entry point: :class:`Source` protocol (see :mod:`.base`) and
:class:`FakeSource` (test double). Concrete adapters (TMDB, OMDb, TVDB,
MusicBrainz) are added in Phase 3 deliverables 3.5 / 3.6 / Phase 5.
"""

from __future__ import annotations

from .base import FakeSource, Source, source_applies

__all__ = ["FakeSource", "Source", "source_applies"]
