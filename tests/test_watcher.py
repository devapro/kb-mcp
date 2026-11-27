"""Watcher and rescan loop: external file changes reach the index."""

from __future__ import annotations

import asyncio
import time

from kb_mcp.core import KB
from kb_mcp.watcher import make_filter, rescan_loop, watch_changes

from .test_server import make_settings, mcp_client, serve


def wait_for(cond, timeout=10.0, step=0.1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return False


def hit_ids(kb: KB, query: str) -> list[str]:
    return [h["id"] for h in kb.search(query=query, project="demo")["hits"]]


def test_filter(tmp_path):
    from watchfiles import Change

    f = make_filter(tmp_path)
    ok = lambda rel: f(Change.modified, str(tmp_path / rel))  # noqa: E731
    assert ok("projects/demo/notes/a.md")
    assert ok("projects.yaml")
    assert not ok("projects/demo/notes/.a.md.x1.tmp")
    assert not ok(".git/config")
    assert ok(".trash/2026-01-01/projects/demo/notes/a.md")
    assert not ok(".trash/2026-01-01/.tmpfile")


async def test_external_changes_via_server(tmp_path):
    settings = make_settings(tmp_path)
    notes = settings.data_dir / "projects" / "demo" / "notes"
    notes.mkdir(parents=True)
    with serve(settings) as s:
        s.kb.create_project("demo", "Demo")
        async with mcp_client(s, token=None, machine=None) as c:
            path = notes / "external.md"
            path.write_text("# External note\n\nZebrafish migration details.\n", encoding="utf-8")

            async def search(q):
                r = await c.call_tool("kb_search", {"query": q, "project": "demo"})
                return r.structured_content["hits"]

            deadline = time.time() + 10
            hits = []
            while time.time() < deadline and not hits:
                hits = await search("zebrafish")
                await asyncio.sleep(0.2)
            assert hits and hits[0]["title"] == "External note"
            # an id was injected into the file
            assert wait_for(lambda: path.read_text(encoding="utf-8").startswith("---\nid: "))
            doc_id = hits[0]["id"]
            assert f"id: {doc_id}" in path.read_text(encoding="utf-8")

            # external edit of an existing doc changes search results
            text = path.read_text(encoding="utf-8").replace("Zebrafish", "Narwhal")
            path.write_text(text, encoding="utf-8")
            deadline = time.time() + 10
            while time.time() < deadline and not await search("narwhal"):
                await asyncio.sleep(0.2)
            assert await search("narwhal")
            assert not await search("zebrafish")


async def test_rescan_loop_picks_up_changes(tmp_path):
    settings = make_settings(tmp_path)
    kb = KB(settings)
    try:
        kb.create_project("demo", "Demo")
        stop = asyncio.Event()
        task = asyncio.create_task(rescan_loop(kb, 0.2, stop))
        path = settings.data_dir / "projects" / "demo" / "notes" / "late.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Late note\n\nPlatypus habitat.\n", encoding="utf-8")
        deadline = time.time() + 5
        while time.time() < deadline and not hit_ids(kb, "platypus"):
            await asyncio.sleep(0.1)
        assert hit_ids(kb, "platypus")
        stop.set()
        await asyncio.wait_for(task, timeout=2)
    finally:
        kb.close()


async def test_rescan_loop_exits_promptly(tmp_path):
    kb = KB(make_settings(tmp_path))
    try:
        stop = asyncio.Event()
        task = asyncio.create_task(rescan_loop(kb, 3600, stop))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, timeout=1)
    finally:
        kb.close()


async def test_watch_changes_direct_and_stops(tmp_path):
    settings = make_settings(tmp_path)
    kb = KB(settings)
    try:
        kb.create_project("demo", "Demo")
        stop = asyncio.Event()
        task = asyncio.create_task(watch_changes(kb, stop, debounce_ms=100))
        await asyncio.sleep(0.5)
        (settings.data_dir / "projects" / "demo" / "notes").mkdir(parents=True, exist_ok=True)
        (settings.data_dir / "projects" / "demo" / "notes" / "w.md").write_text("# W\n\nCapybara.\n", encoding="utf-8")
        deadline = time.time() + 10
        while time.time() < deadline and not hit_ids(kb, "capybara"):
            await asyncio.sleep(0.1)
        assert hit_ids(kb, "capybara")
        stop.set()
        await asyncio.wait_for(task, timeout=5)
    finally:
        kb.close()
