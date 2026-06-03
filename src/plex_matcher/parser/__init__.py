# SPDX-License-Identifier: AGPL-3.0-or-later
"""Filename + hints parsing.

Public entry points:
* :class:`FilenameParser` — regex-based filename parser
* :class:`HintsParser`    — NFO + multi-source hints merger
"""

from __future__ import annotations

from .filename import FilenameParser
from .hints import HintsParser

__all__ = ["FilenameParser", "HintsParser"]
