"""Command line: `kb-mcp serve | reindex | build-skill | --version`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from kb_mcp import __version__
from kb_mcp.config import ConfigError, Settings

DEFAULT_SKILL_DIR = "skill/kb"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kb-mcp", description="Markdown knowledge base for coding agents over MCP")
    p.add_argument("--version", action="version", version=f"kb-mcp {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="run the MCP server (Streamable HTTP)")
    s.add_argument("--host", help="bind address (overrides KB_HOST)")
    s.add_argument("--port", type=int, help="port (overrides KB_PORT)")
    sub.add_parser("reindex", help="drop and rebuild the index from the data dir")
    b = sub.add_parser("build-skill", help="write SKILL.md and references/")
    b.add_argument("--out", default=DEFAULT_SKILL_DIR, help=f"output directory (default {DEFAULT_SKILL_DIR})")
    return p


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
    logging.getLogger("pymorphy3").setLevel(logging.WARNING)


def _settings() -> Settings | None:
    try:
        return Settings.from_env()
    except (ConfigError, ValueError) as e:
        print(f"kb-mcp: config error: {e}", file=sys.stderr)
        return None


def _serve(args: argparse.Namespace) -> int:
    if args.host:
        os.environ["KB_HOST"] = args.host
    if args.port is not None:
        os.environ["KB_PORT"] = str(args.port)
    settings = _settings()
    if settings is None:
        return 2
    _setup_logging(settings.log_level)
    from kb_mcp.fsutil import check_dir_writable

    try:
        check_dir_writable(settings.data_dir)
    except OSError as e:
        uid, gid = os.getuid(), os.getgid()
        print(
            f"kb-mcp: data dir not writable: {settings.data_dir} ({e.strerror or e}). "
            f"The server runs as uid:gid {uid}:{gid}. Fix: chown -R {uid}:{gid} {settings.data_dir} "
            f"(with Docker, set PUID/PGID in .env to the owner of that folder, or chown the folder to PUID:PGID; "
            f"a folder Docker created itself is owned by root).",
            file=sys.stderr,
        )
        return 2
    import uvicorn

    from kb_mcp.server import build_app

    uvicorn.run(
        build_app(settings), host=settings.host, port=settings.port,
        log_level=settings.log_level if settings.log_level in ("critical", "error", "warning", "info", "debug") else "info",
    )
    return 0


def _reindex() -> int:
    settings = _settings()
    if settings is None:
        return 2
    _setup_logging(settings.log_level)
    from kb_mcp.core import KB

    kb = KB(settings)
    try:
        stats = kb.reindex()
    finally:
        kb.close()
    print(json.dumps(stats))
    print("note: a running server rebuilds the index on start anyway.", file=sys.stderr)
    return 0


def _build_skill(args: argparse.Namespace) -> int:
    from kb_mcp import guide

    for path in guide.build_skill(Path(args.out)):
        print(path)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        return _serve(args)
    if args.command == "reindex":
        return _reindex()
    return _build_skill(args)


if __name__ == "__main__":
    sys.exit(main())
