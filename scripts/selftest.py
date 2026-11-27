"""End-to-end self-test of a running kb-mcp server over MCP.

Creates a few notes in `global` (type `note`, tag `kb-selftest`, a unique run marker in every
title), checks save / get / search (EN + RU) / duplicate handling / supersedes / optimistic
locking / soft delete, then moves every doc it created to the trash. Trashed files stay in
`.trash/<date>/global/notes/` on the server (the trash is never purged automatically).

Usage (from the repo, so the `mcp` package is available):

    KB_MCP_TOKEN=... uv run python scripts/selftest.py http://HOST:8765 [--machine NAME]

The token is read from the environment variable named by --token-env (default KB_MCP_TOKEN);
without it the request carries no Authorization header (loopback server without a token).
Exit code: 0 all checks passed, 1 a check failed, 2 the server could not be reached.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from typing import Any

from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

TAG = "kb-selftest"


def normalize_url(url: str) -> str:
    url = url.rstrip("/")
    return url if url.endswith("/mcp") else url + "/mcp"


def _data(result: Any) -> Any:
    text = result.content[0].text if result.content else ""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _code(d: Any) -> str | None:
    return d.get("code") if isinstance(d, dict) else None


async def run(url: str, token: str | None, machine: str, out: Callable[[str], None] = print) -> list[tuple[bool, str]]:
    """Run all checks against `url`; returns [(passed, description)]. Cleans up after itself."""
    marker = "selftest" + time.strftime("%Y%m%d%H%M%S")
    results: list[tuple[bool, str]] = []
    created: list[str] = []

    def check(ok: bool, what: str, extra: str = "") -> None:
        results.append((bool(ok), what))
        out(("PASS " if ok else "FAIL ") + what + (f"  [{extra}]" if extra else ""))

    headers = {"X-KB-Machine": machine}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    client = Client(streamable_http_client(normalize_url(url), http_client=create_mcp_http_client(headers=headers)))

    async with client as c:
        async def call(name: str, **args: Any) -> tuple[bool, Any]:
            r = await c.call_tool(name, args)
            return r.is_error, _data(r)

        async def create(title: str, summary: str, body: str, **kw: Any) -> tuple[bool, Any]:
            err, d = await call("kb_create", project="global", type="note", title=title, summary=summary,
                                body=body, tags=[TAG], source={"agent": "kb-selftest"}, **kw)
            if not err and isinstance(d, dict) and d.get("id"):
                created.append(d["id"])
            return err, d

        try:
            # Save and read back
            title = f"Redis cache TTL policy {marker}"
            summary = f"Session store keeps entries in Redis for 15 minutes; TTL refreshed on every request ({marker})."
            body = ("Кэш Redis хранит пользовательские сессии 15 минут. TTL продлевается при каждом запросе.\n\n"
                    "The session store uses Redis with a sliding 15 minute TTL.")
            err, a = await create(title, summary, body)
            check(not err, "create note", f"path={a.get('path')}" if not err else str(a)[:300])
            if err:
                return results
            a_id = a["id"]

            err, g = await call("kb_get", id=a_id)
            meta = g.get("meta", {}) if isinstance(g, dict) else {}
            check(not err and "15 минут" in g.get("body", ""), "get note back with body")
            check(meta.get("source", {}).get("machine") == machine, "source.machine taken from X-KB-Machine",
                  f"source={meta.get('source')}")

            # Search: English, Russian in other word forms, unique marker
            for q in ("redis session TTL", "сессии хранятся в кэше", marker):
                err, s = await call("kb_search", query=q, scope="global")
                ids = [h["id"] for h in s.get("hits", [])] if isinstance(s, dict) else []
                check(not err and a_id in ids, f"search {q!r} finds it",
                      f"rank {ids.index(a_id) + 1} of {len(ids)}" if a_id in ids else f"{len(ids)} hits")

            # Duplicates
            err, d = await create(title, summary, "same again")
            check(err and _code(d) == "DUPLICATE", "exact re-create is blocked (DUPLICATE)", f"code={_code(d)}")
            err, d = await create(f"Use Redis cache TTL policy {marker}", summary, "reworded title")
            check(err and _code(d) == "DUPLICATE", "reworded title + same summary is blocked (DUPLICATE)", f"code={_code(d)}")
            err, d = await create(title, summary, "forced copy", confirm_new=True)
            check(not err, "confirm_new=true overrides DUPLICATE", "" if not err else f"code={_code(d)}")
            err, _ = await create(f"Phase 1 load test results {marker}",
                                  f"Phase 1 load test: p95 120 ms at 200 rps on staging ({marker}).", "Phase 1 numbers.")
            check(not err, "series: phase 1 created")
            err, d = await create(f"Phase 2 load test results {marker}",
                                  f"Phase 2 load test: p95 135 ms at 400 rps on staging ({marker}).", "Phase 2 numbers.")
            check(not err, "series: phase 2 is not blocked", "" if not err else f"code={_code(d)}")

            # Supersedes
            err, d = await create(f"Redis cache TTL policy v2 {marker}", f"Session TTL raised to 30 minutes in Redis ({marker}).",
                                  "Supersedes the 15 minute policy.", links={"supersedes": [a_id]})
            _, g = await call("kb_get", id=a_id)
            status = g.get("meta", {}).get("status") if isinstance(g, dict) else None
            check(not err and status == "superseded", "links.supersedes marks the old doc superseded", f"old status={status}")

            # Optimistic locking
            err, d = await call("kb_delete", id=a_id, expected_version="000000000000")
            check(err and _code(d) == "VERSION_CONFLICT", "delete with a stale version is rejected (VERSION_CONFLICT)",
                  f"code={_code(d)}")
        finally:
            # Soft-delete everything this run created
            deleted = 0
            for doc_id in created:
                err, g = await call("kb_get", id=doc_id)
                if not err:
                    err, d = await call("kb_delete", id=doc_id, expected_version=g["version"])
                if err:
                    out(f"  cleanup: could not delete {doc_id}: {str(g if not isinstance(g, dict) else d)[:200]}")
                deleted += not err
            check(deleted == len(created), f"delete all {len(created)} test docs", f"deleted={deleted}")

        if created:
            err, s = await call("kb_search", query=marker, scope="global")
            hits = len(s.get("hits", [])) if isinstance(s, dict) else -1
            check(not err and hits == 0, "deleted docs are gone from search", f"hits={hits}")
            err, g = await call("kb_get", id=created[0])
            check(not err and g.get("meta", {}).get("deleted") is True, "kb_get of a deleted doc reports deleted")
            err, lst = await call("kb_list", scope="global", deleted=True, tags=[TAG], limit=100)
            trashed = {x.get("id") for x in lst.get("items", [])} if isinstance(lst, dict) else set()
            check(set(created) <= trashed, "all of them are in the trash (kb_list deleted=true)",
                  f"{len(trashed & set(created))}/{len(created)}")
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="End-to-end self-test of a running kb-mcp server.")
    p.add_argument("url", help="server URL, e.g. http://host:8765 (normalized to /mcp)")
    p.add_argument("--token-env", default="KB_MCP_TOKEN", metavar="VAR",
                   help="environment variable holding the bearer token (default: KB_MCP_TOKEN)")
    p.add_argument("--machine", default="kb-selftest", help="X-KB-Machine header value (default: kb-selftest)")
    args = p.parse_args(argv)
    token = os.environ.get(args.token_env) or None
    try:
        results = asyncio.run(run(args.url, token, args.machine))
    except Exception as exc:  # connection refused, 401/421, ...
        print(f"kb-selftest: cannot talk to {normalize_url(args.url)}: {type(exc).__name__}: {exc}", file=sys.stderr)
        if not token:
            print(f"kb-selftest: no token ({args.token_env} is not set)", file=sys.stderr)
        return 2
    failed = [what for ok, what in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
