"""Command line interface for ``portal-publish``."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .config import ConfigError, load_config
from .exit_codes import EXIT_CONFIG_ERROR, EXIT_INTERNAL_ERROR
from .logging_utils import configure_logging
from .pipeline import run_pipeline

logger = logging.getLogger(__name__)


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that reports usage errors with exit code 1 (config error)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_CONFIG_ERROR, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="portal-publish",
        description=(
            "Portal-Pipeline: Edwoca-Statistiken abrufen, validieren, "
            "versioniert ablegen und für TYPO3 aktivieren."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        parser_class=_Parser,
        metavar="BEFEHL",
    )

    run_parser = subparsers.add_parser(
        "run",
        help="Export abrufen, validieren, Snapshot anlegen und aktivieren",
        description=(
            "Ruft statistics.json ab, validiert es, legt einen unveränderlichen "
            "Snapshot an, aktiviert ihn atomar und räumt alte Snapshots auf."
        ),
    )
    run_parser.add_argument(
        "--config",
        required=True,
        type=Path,
        metavar="PIPELINE.TOML",
        help="Pfad zur TOML-Konfigurationsdatei",
    )
    run_parser.add_argument(
        "--source-file",
        type=Path,
        default=None,
        metavar="DATEI",
        help="Lokale JSON-Testdatei statt der konfigurierten HTTP-Quelle",
    )
    run_parser.add_argument(
        "--log-format",
        choices=("text", "json"),
        default="text",
        help="Logformat (text: Key-Value, json: JSON-Zeilen; Standard: text)",
    )
    verbosity = run_parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Ausführliche Logs (DEBUG)",
    )
    verbosity.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="Nur Warnungen und Fehler loggen",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        return EXIT_CONFIG_ERROR

    if args.command != "run":  # pragma: no cover - argparse enforces subcommand
        parser.print_usage(sys.stderr)
        return EXIT_CONFIG_ERROR

    level = logging.WARNING if args.quiet else logging.DEBUG if args.verbose else logging.INFO
    configure_logging(level=level, log_format=args.log_format)

    try:
        config = load_config(args.config, source_file_override=args.source_file)
    except ConfigError as exc:
        logger.error("Configuration error", extra={"error": str(exc)})
        return EXIT_CONFIG_ERROR
    except Exception as exc:  # noqa: BLE001 - defensive CLI boundary
        logger.exception("Unexpected configuration error", extra={"error": str(exc)})
        return EXIT_INTERNAL_ERROR

    try:
        outcome = run_pipeline(config)
    except Exception as exc:  # noqa: BLE001 - defensive CLI boundary
        logger.exception("Unexpected pipeline error", extra={"error": str(exc)})
        return EXIT_INTERNAL_ERROR
    return outcome.exit_code
