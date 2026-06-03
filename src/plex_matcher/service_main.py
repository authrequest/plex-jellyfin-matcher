# SPDX-License-Identifier: AGPL-3.0-or-later
"""Entry point: ``python -m plex_matcher.service_main``.

Usage::

    # Default (127.0.0.1:8765), reads TMDB_API_KEY / OMDB_API_KEY from env
    python -m plex_matcher.service_main

    # Custom bind / port
    python -m plex_matcher.service_main --host 0.0.0.0 --port 9000

    # Config file + env override
    python -m plex_matcher.service_main --config /etc/plex-matcher.toml
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from typing import Sequence

from .config import Config
from .errors import MatchError
from .service import DEFAULT_HOST, DEFAULT_PORT, MatchService


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plex-matcher-service",
        description="Plex-equivalent metadata matching — HTTP service",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Listen port (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=str,
        default=None,
        help="Path to TOML config file (default: env vars only)",
    )
    parser.add_argument(
        "--tvdb-api-key",
        default=None,
        help="TVDB v4 API key (overrides TVDB_API_KEY env)",
    )
    parser.add_argument(
        "--tvdb-pin",
        default=None,
        help="TVDB v4 PIN (overrides TVDB_PIN env)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable DEBUG-level logging",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the HTTP service. Blocks until SIGINT/SIGTERM."""
    args = _build_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Load config: TOML if given, else env vars.
    # Layer CLI overrides on top of file/env config.
    try:
        if args.config:
            config = Config.from_toml(args.config)
        else:
            config = Config.from_env()
    except MatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        config.requires_at_least_one_source()
    except MatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    # Apply CLI key overrides.
    overrides: dict[str, str] = {}
    if args.tvdb_api_key:
        overrides["tvdb_api_key"] = args.tvdb_api_key
    if args.tvdb_pin:
        overrides["tvdb_pin"] = args.tvdb_pin
    if overrides:
        config = config.with_overrides(**overrides)

    service = MatchService(config=config, host=args.host, port=args.port)

    # Graceful shutdown on SIGINT/SIGTERM.
    shutdown_event = {"stop": False}

    def _signal_handler(signum: int, frame: object) -> None:  # noqa: ARG001
        logging.getLogger(__name__).info("received signal %d, shutting down", signum)
        shutdown_event["stop"] = True
        # ThreadingHTTPServer doesn't expose shutdown() at the
        # top level (it does on the instance, but we don't keep a
        # reference from the handler). The cleanest way: use serve_forever
        # with poll_interval, and call server.shutdown() from another
        # thread. We don't have a server handle here, so the simplest
        # path is to sys.exit().
        sys.exit(0)

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    try:
        service.serve_forever()
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("interrupted, shutting down")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
