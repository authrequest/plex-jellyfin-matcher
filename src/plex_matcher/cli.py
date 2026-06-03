# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command-line interface for plex-jellyfin-matcher.

The CLI is intentionally thin: parse args, build a
:class:`~plex_matcher.config.Config`, instantiate a
:class:`~plex_matcher.controller.MatchController`, run the match,
format the result.

Subcommands
-----------

* ``plex-matcher match <file>`` — match a single video file.
* ``plex-matcher match-folder <folder>`` — match every video file in
  a directory (non-recursive by default; ``--recursive`` to recurse).
* ``plex-matcher version`` — print version and exit.

Output formats
--------------

* Default: human-readable text.
* ``--json``: one JSON object per line (NDJSON) for piping into
  ``jq``/scripts.

Exit codes
----------

* ``0`` — at least one match succeeded (auto or user-pick).
* ``1`` — at least one match was a no-match (caller inspects stdout).
* ``2`` — runtime error (network down, bad config, etc.).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence, TextIO

from . import __version__
from .config import Config
from .controller import MatchController
from .errors import AllSourcesDownError, MatchError
from .models import MatchKind, MatchResult


def _build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser."""
    parser = argparse.ArgumentParser(
        prog="plex-matcher",
        description="Plex-equivalent metadata matcher for Jellyfin",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"plex-matcher {__version__}",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config file (default: search ./plex-matcher.toml, "
        "~/.config/plex-matcher.toml)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable DEBUG-level logging",
    )

    subparsers = parser.add_subparsers(dest="command", required=False)

    # match <file>
    match_p = subparsers.add_parser("match", help="Match a single video file")
    match_p.add_argument("file", type=Path, help="Path to the video file")
    match_p.add_argument(
        "--json",
        dest="output_json",
        action="store_true",
        help="Emit result as JSON",
    )
    match_p.add_argument(
        "--tmdb-api-key",
        default=None,
        help="TMDB API key (overrides config and TMDB_API_KEY env)",
    )
    match_p.add_argument(
        "--omdb-api-key",
        default=None,
        help="OMDb API key (overrides config and OMDB_API_KEY env)",
    )
    match_p.add_argument(
        "--tvdb-api-key",
        default=None,
        help="TVDB v4 API key (overrides config and TVDB_API_KEY env)",
    )
    match_p.add_argument(
        "--tvdb-pin",
        default=None,
        help="TVDB v4 PIN (overrides config and TVDB_PIN env)",
    )

    # match-folder <folder>
    folder_p = subparsers.add_parser(
        "match-folder",
        help="Match every video file in a directory",
    )
    folder_p.add_argument("folder", type=Path, help="Path to the directory")
    folder_p.add_argument(
        "--recursive",
        "-r",
        action="store_true",
        help="Recurse into subdirectories",
    )
    folder_p.add_argument(
        "--json",
        dest="output_json",
        action="store_true",
        help="Emit results as NDJSON (one JSON object per line)",
    )
    folder_p.add_argument(
        "--tmdb-api-key",
        default=None,
        help="TMDB API key (overrides config and TMDB_API_KEY env)",
    )
    folder_p.add_argument(
        "--omdb-api-key",
        default=None,
        help="OMDb API key (overrides config and OMDB_API_KEY env)",
    )
    folder_p.add_argument(
        "--tvdb-api-key",
        default=None,
        help="TVDB v4 API key (overrides config and TVDB_API_KEY env)",
    )
    folder_p.add_argument(
        "--tvdb-pin",
        default=None,
        help="TVDB v4 PIN (overrides config and TVDB_PIN env)",
    )

    # version
    subparsers.add_parser("version", help="Print version and exit")

    return parser


def _apply_args_to_config(
    base: Config,
    args: argparse.Namespace,
) -> Config:
    """Build a :class:`Config` from CLI args, layered on top of base.

    CLI args > env > config file. Only fields that the CLI exposes
    are overridden.
    """
    overrides: dict[str, Any] = {}
    if getattr(args, "tmdb_api_key", None):
        overrides["tmdb_api_key"] = args.tmdb_api_key
    if getattr(args, "omdb_api_key", None):
        overrides["omdb_api_key"] = args.omdb_api_key
    if getattr(args, "tvdb_api_key", None):
        overrides["tvdb_api_key"] = args.tvdb_api_key
    if getattr(args, "tvdb_pin", None):
        overrides["tvdb_pin"] = args.tvdb_pin
    if not overrides:
        return base
    return base.with_overrides(**overrides)


def _video_extensions() -> tuple[str, ...]:
    """Common video file extensions recognized by the folder matcher."""
    return (
        ".mkv",
        ".mp4",
        ".avi",
        ".mov",
        ".wmv",
        ".flv",
        ".webm",
        ".m4v",
        ".mpg",
        ".mpeg",
        ".ts",
        ".m2ts",
    )


def _list_video_files(folder: Path, *, recursive: bool) -> list[Path]:
    """Return every video file in ``folder`` (optionally recursive)."""
    pattern = folder.rglob("*") if recursive else folder.glob("*")
    exts = _video_extensions()
    return sorted(p for p in pattern if p.is_file() and p.suffix.lower() in exts)


def _result_to_dict(result: MatchResult) -> dict[str, Any]:
    """Convert a :class:`MatchResult` to a JSON-serializable dict."""
    d: dict[str, Any] = {
        "kind": result.kind.name,
        "query": dataclasses.asdict(result.query),
        "reason": result.reason,
    }
    if result.winner is not None:
        d["winner"] = dataclasses.asdict(result.winner)
    if result.winner_score is not None:
        d["winner_score"] = dataclasses.asdict(result.winner_score)
    d["alternatives"] = [
        {"candidate": dataclasses.asdict(c), "score": dataclasses.asdict(s)}
        for c, s in result.alternatives
    ]
    d["threshold"] = result.threshold
    return d


def _format_text(result: MatchResult) -> str:
    """Render a :class:`MatchResult` as a human-readable line."""
    if result.winner is not None and result.winner_score is not None:
        score_str = f"score={result.winner_score.total:.3f}"
        winner_str = (
            f"{result.winner.title!r} ({result.winner.year or '????'}) "
            f"via {result.winner.source}:{result.winner.source_id}"
        )
    else:
        score_str = "no winner"
        winner_str = "no winner"

    # Episode queries: surface season/episode and the per-episode title
    # (extracted from the filename). Helps the user verify the parser
    # understood the file at a glance.
    q = result.query
    ep_marker = ""
    if q.season is not None and q.episode is not None:
        ep_marker = f" [S{q.season:02d}E{q.episode:02d}]"
    if q.episode_title:
        ep_marker += f" '{q.episode_title}'"

    if result.kind is MatchKind.AUTO_MATCH:
        return f"[AUTO_MATCH] {winner_str} {score_str}{ep_marker}"
    if result.kind is MatchKind.NEEDS_USER_PICK:
        return (
            f"[USER_PICK] {winner_str} {score_str}{ep_marker} "
            f"({len(result.alternatives)} alternatives)"
        )
    # NO_MATCH: still show the best candidate for diagnostics.
    if result.winner is not None:
        return (
            f"[NO_MATCH] {result.reason or 'no winner'}{ep_marker}; best: {winner_str} {score_str}"
        )
    return f"[NO_MATCH] {result.reason or 'no winner'}{ep_marker}"


def _emit_json_dict(d: dict[str, Any], stream: TextIO) -> None:
    """Emit one dict as a single JSON line (NDJSON)."""
    stream.write(json.dumps(d, ensure_ascii=False) + "\n")


def _cmd_match(
    args: argparse.Namespace,
    config: Config,
    stream: TextIO,
) -> int:
    """Subcommand handler: match a single file."""
    if not args.file.is_file():
        print(f"error: not a file: {args.file}", file=sys.stderr)
        return 2
    with MatchController(config) as controller:
        try:
            result = controller.match(args.file)
        except AllSourcesDownError as exc:
            print(f"error: all sources down ({exc})", file=sys.stderr)
            return 2
        except MatchError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if args.output_json:
        _emit_json_dict(_result_to_dict(result), stream)
    else:
        stream.write(_format_text(result) + "\n")

    return 0 if result.kind is MatchKind.AUTO_MATCH else 1


def _cmd_match_folder(
    args: argparse.Namespace,
    config: Config,
    stream: TextIO,
) -> int:
    """Subcommand handler: match every file in a folder."""
    if not args.folder.is_dir():
        print(f"error: not a directory: {args.folder}", file=sys.stderr)
        return 2
    files = _list_video_files(args.folder, recursive=args.recursive)
    if not files:
        stream.write(f"no video files in {args.folder}\n")
        return 1

    with MatchController(config) as controller:
        any_match = False
        any_no_match = False
        for path in files:
            try:
                result = controller.match(path)
            except AllSourcesDownError as exc:
                print(f"error: all sources down ({exc})", file=sys.stderr)
                return 2
            except MatchError as exc:
                print(f"error matching {path}: {exc}", file=sys.stderr)
                any_no_match = True
                continue

            if args.output_json:
                d = _result_to_dict(result)
                d["file"] = str(path)
                _emit_json_dict(d, stream)
            else:
                stream.write(f"{path}: {_format_text(result)}\n")

            if result.kind is MatchKind.AUTO_MATCH:
                any_match = True
            else:
                any_no_match = True

    if any_match:
        return 0
    if any_no_match:
        return 1
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    stream: TextIO | None = None,
    config: Config | None = None,
) -> int:
    """CLI entry point.

    Args:
        argv: Argument vector (default: ``sys.argv[1:]``).
        stream: Output stream (default: ``sys.stdout``).
        config: Pre-built :class:`Config` (default: loaded from
            ``--config``/``PLEX_MATCHER_CONFIG``/discovered paths).

    Returns:
        Process exit code.
    """
    if stream is None:
        stream = sys.stdout
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.command is None or args.command == "version":
        stream.write(f"plex-matcher {__version__}\n")
        return 0

    if config is None:
        try:
            if args.config is not None:
                config = Config.from_toml(args.config)
            else:
                config = Config.from_env()
        except MatchError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    config = _apply_args_to_config(config, args)

    if args.command == "match":
        return _cmd_match(args, config, stream)
    if args.command == "match-folder":
        return _cmd_match_folder(args, config, stream)

    parser.error(f"unknown command: {args.command!r}")
    return 2  # unreachable


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
