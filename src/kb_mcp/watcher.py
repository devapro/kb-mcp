"""File watcher (watchfiles) and periodic rescan feeding the KB index."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

import watchfiles

from kb_mcp.core import KB

log = logging.getLogger("kb_mcp.watcher")

DEBOUNCE_MS = 2000
TRASH_DIR = ".trash"


def make_filter(data_dir: Path) -> Callable[[watchfiles.Change, str], bool]:
    """Accept a change unless the path (relative to data_dir) has a dot-component.

    Atomic writes use `.name.xxx.tmp` temp files, so dot-files are ignored everywhere;
    the top-level `.trash/` folder itself is watched (only dot-named entries inside are ignored).
    """
    root = Path(data_dir)

    def accept(change: watchfiles.Change, path: str) -> bool:
        try:
            parts = Path(path).relative_to(root).parts
        except ValueError:
            parts = Path(path).parts
        if not parts:
            return False
        if parts[0] == TRASH_DIR:
            parts = parts[1:]
        return not any(p.startswith(".") for p in parts)

    return accept


async def watch_changes(kb: KB, stop_event: asyncio.Event, debounce_ms: int = DEBOUNCE_MS) -> None:
    data_dir = Path(kb.settings.data_dir)
    try:
        async for changes in watchfiles.awatch(
            data_dir,
            debounce=debounce_ms,
            stop_event=stop_event,
            recursive=True,
            watch_filter=make_filter(data_dir),
        ):
            paths = sorted({path for _, path in changes})
            if not paths:
                continue
            try:
                await asyncio.to_thread(kb.handle_changes, paths)
                log.debug("handled %d changed path(s)", len(paths))
            except Exception:
                log.exception("failed to process file changes: %s", paths[:5])
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("file watcher stopped (periodic rescan still covers changes)")


async def rescan_loop(kb: KB, interval: float, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except TimeoutError:
            pass
        try:
            stats = await asyncio.to_thread(kb.scan_all)
        except Exception:
            log.exception("periodic rescan failed")
            continue
        changed = bool(stats and (stats.get("indexed") or stats.get("removed")))
        log.log(logging.INFO if changed else logging.DEBUG, "periodic rescan: %s", stats)
