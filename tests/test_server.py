"""HTTP/MCP layer tests against a real uvicorn server and a real MCP client."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from kb_mcp.config import Settings
from kb_mcp.server import build_app

TOKEN = "s3cret-token"
EXPECTED_TOOLS = {
    "kb_resolve_project", "kb_projects", "kb_project_create", "kb_project_update", "kb_context",
    "kb_search", "kb_list", "kb_get", "kb_create", "kb_update", "kb_delete", "kb_restore", "kb_guide",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_settings(tmp_path, **kw) -> Settings:
    return Settings(data_dir=tmp_path / "data", index_path=tmp_path / "idx" / "index.sqlite", **kw)


class Running:
    def __init__(self, url: str, settings: Settings, app) -> None:
        self.url = url
        self.settings = settings
        self.app = app

    @property
    def kb(self):
        return self.app.state.kb

    @property
    def mcp_url(self) -> str:
        return self.url + "/mcp"


@contextlib.contextmanager
def serve(settings: Settings, debounce_ms: int = 300, rescan: float | None = None):
    if rescan is not None:
        settings.rescan_interval = rescan
    app = build_app(settings, debounce_ms=debounce_ms)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                if httpx2.get(url + "/health", timeout=1).status_code == 200:
                    break
            except httpx2.HTTPError:
                time.sleep(0.05)
        else:
            raise RuntimeError("server did not start")
        yield Running(url, settings, app)
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        assert not thread.is_alive(), "server thread leaked"


@pytest.fixture
def srv(tmp_path):
    with serve(make_settings(tmp_path, token=TOKEN)) as s:
        yield s


def mcp_client(running: Running, token: str | None = TOKEN, machine: str | None = "test-box") -> Client:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if machine:
        headers["X-KB-Machine"] = machine
    return Client(streamable_http_client(running.mcp_url, http_client=create_mcp_http_client(headers=headers)))


INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def post(running: Running, headers: dict | None = None):
    h = dict(MCP_HEADERS)
    h.update(headers or {})
    return httpx2.post(running.mcp_url, json=INIT, headers=h, timeout=10)


def err(result) -> dict:
    """Parse the JSON error payload out of a tool error result."""
    assert result.is_error
    text = result.content[0].text
    assert text.startswith("{"), f"error text must be bare JSON, got: {text[:80]!r}"
    return json.loads(text)


# ------------------------------------------------------------------ guard


def test_health_needs_no_auth(srv):
    r = httpx2.get(srv.url + "/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    # exempt from the Host check too
    assert httpx2.get(srv.url + "/health", headers={"Host": "evil.example"}).status_code == 200


def test_auth_required(srv):
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
        r = post(srv, headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"
        assert TOKEN not in r.text
    assert post(srv, {"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_host_check(srv):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    r = post(srv, {**auth, "Host": "evil.example"})
    assert r.status_code == 421 and "KB_ALLOWED_HOSTS" in r.text
    assert post(srv, {**auth, "Host": "box.tail1234.ts.net"}).status_code != 421
    assert post(srv, {**auth, "Host": "BOX.tail1234.ts.net:8765"}).status_code != 421
    assert post(srv, {**auth, "Host": "[::1]:8765"}).status_code != 421
    assert post(srv, {**auth, "Host": "localhost"}).status_code != 421


def test_origin_check(srv):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert post(srv, {**auth, "Origin": "https://evil.example"}).status_code == 403
    assert post(srv, {**auth, "Origin": "http://localhost:3000"}).status_code == 200


def test_wildcard_hosts_disable_checks(tmp_path):
    with serve(make_settings(tmp_path, token=TOKEN, allowed_hosts=["*"])) as s:
        headers = {"Authorization": f"Bearer {TOKEN}", "Host": "anything.example", "Origin": "https://x.example"}
        assert post(s, headers).status_code == 200
        assert post(s, {"Host": "anything.example"}).status_code == 401  # auth still enforced


def test_tokenless_loopback(tmp_path):
    with serve(make_settings(tmp_path)) as s:
        assert post(s).status_code == 200


# ------------------------------------------------------------------ MCP surface


async def test_tools_listing(srv):
    async with mcp_client(srv) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == EXPECTED_TOOLS
        for name in ("kb_context", "kb_search", "kb_create"):
            assert tools[name].meta == {"anthropic/alwaysLoad": True}, name
        for name in EXPECTED_TOOLS - {"kb_context", "kb_search", "kb_create"}:
            assert not (tools[name].meta or {}).get("anthropic/alwaysLoad"), name
        assert c.instructions and "kb_guide" in c.instructions
        for t in tools.values():
            assert t.description
            props = t.input_schema.get("properties", {})
            assert "ctx" not in props
            for pname, p in props.items():
                assert p.get("description"), f"{t.name}.{pname} has no description"
        assert tools["kb_search"].input_schema["properties"]["scope"]["default"] == "project+global"
        assert tools["kb_get"].input_schema["required"] == ["id"]


async def test_full_flow(srv):
    async with mcp_client(srv) as c:
        r = await c.call_tool("kb_resolve_project", {"git_remote": "git@github.com:acme/billing-api.git"})
        assert r.structured_content["status"] == "unknown"
        r = await c.call_tool("kb_project_create", {
            "slug": "billing", "description": "Billing API", "git_remote": "git@github.com:acme/billing-api.git",
        })
        assert not r.is_error
        r = await c.call_tool("kb_resolve_project", {"git_remote": "https://github.com/acme/billing-api"})
        assert r.structured_content["status"] == "matched" and r.structured_content["project"] == "billing"

        plan = "## Goal\nShip auth\n\n## Approach\nJWT tokens\n\n## Phases\nOne\n\n## Open questions\nNone\n\n## Progress\nStarted"
        r = await c.call_tool("kb_create", {
            "project": "billing", "type": "plan", "title": "Auth rollout plan",
            "summary": "Plan to roll out JWT authentication for the billing API.", "body": plan, "tags": ["auth"],
        })
        assert not r.is_error, r.content
        doc = r.structured_content
        doc_id = doc["id"]
        got = (await c.call_tool("kb_get", {"id": doc_id})).structured_content
        assert got["meta"]["source"]["machine"] == "test-box"
        version = got["version"]

        r = await c.call_tool("kb_create", {
            "project": "billing", "type": "note", "title": "Правила авторизации",
            "summary": "Заметка про авторизации пользователей в сервисе.", "body": "Текст про авторизации и токены.",
        })
        assert not r.is_error, r.content

        hits = (await c.call_tool("kb_search", {"query": "jwt authentication", "project": "billing"})).structured_content
        assert any(h["id"] == doc_id for h in hits["hits"])
        hits = (await c.call_tool("kb_search", {"query": "авторизация", "project": "billing"})).structured_content
        assert any("авторизац" in h["title"].lower() for h in hits["hits"])

        listing = (await c.call_tool("kb_list", {"project": "billing", "type": "plan"})).structured_content
        assert [d["id"] for d in listing["items"]] == [doc_id]

        numbered = (await c.call_tool("kb_get", {"id": doc_id, "line_numbers": True})).structured_content
        assert numbered["body"].startswith("   1\t")

        r = await c.call_tool("kb_update", {
            "id": doc_id, "expected_version": version,
            "inserts": [{"text": "- phase one done", "after_heading": "Progress"}],
            "edits": [{"old": "JWT tokens", "new": "JWT access tokens"}],
        })
        assert not r.is_error, r.content
        new_version = r.structured_content["version"]
        assert new_version != version
        body = (await c.call_tool("kb_get", {"id": doc_id})).structured_content["body"]
        assert "phase one done" in body and "JWT access tokens" in body

        r = await c.call_tool("kb_update", {"id": doc_id, "expected_version": version, "meta": {"tags": ["x"]}})
        assert err(r)["code"] == "VERSION_CONFLICT"

        r = await c.call_tool("kb_create", {
            "project": "billing", "type": "note", "title": "No summary", "body": "x",
        })
        assert r.is_error  # schema-level: summary is required
        r = await c.call_tool("kb_create", {
            "project": "billing", "type": "note", "title": "No summary", "summary": "", "body": "x",
        })
        assert err(r)["code"] == "VALIDATION"
        r = await c.call_tool("kb_create", {
            "project": "billing", "type": "plan", "title": "Bad plan", "summary": "Plan without headings.", "body": "just text",
        })
        assert err(r)["code"] == "MISSING_HEADINGS"
        r = await c.call_tool("kb_create", {
            "project": "nope", "type": "note", "title": "t", "summary": "s", "body": "b",
        })
        assert err(r)["code"] == "PROJECT_UNKNOWN"

        r = await c.call_tool("kb_delete", {"id": doc_id, "expected_version": new_version})
        assert not r.is_error, r.content
        deleted = (await c.call_tool("kb_list", {"project": "billing", "deleted": True})).structured_content
        assert doc_id in json.dumps(deleted)
        r = await c.call_tool("kb_restore", {"id": doc_id})
        assert not r.is_error, r.content

        ctx = await c.call_tool("kb_context", {"project": "billing"})
        assert not ctx.is_error and ctx.structured_content is None
        text = ctx.content[0].text
        from kb_mcp import guide
        assert text.rstrip().endswith(guide.checkpoint_reminder("offer").strip())

        projects = (await c.call_tool("kb_projects", {})).structured_content
        assert "billing" in json.dumps(projects)
        r = await c.call_tool("kb_project_update", {"slug": "billing", "rename_to": "payments"})
        assert not r.is_error, r.content
        projects = (await c.call_tool("kb_projects", {})).structured_content
        assert "payments" in json.dumps(projects) and '"billing"' not in json.dumps(projects)
        assert (await c.call_tool("kb_get", {"id": doc_id})).structured_content["meta"]["project"] == "payments"

        full = await c.call_tool("kb_guide", {})
        assert not full.is_error and len(full.content[0].text) > 200
        sect = await c.call_tool("kb_guide", {"section": "plan"})
        assert not sect.is_error and "Goal" in sect.content[0].text
        bad = await c.call_tool("kb_guide", {"section": "nonsense"})
        assert err(bad)["code"] == "VALIDATION"


async def test_tokenless_client(tmp_path):
    with serve(make_settings(tmp_path)) as s:
        async with mcp_client(s, token=None, machine=None) as c:
            assert len((await c.list_tools()).tools) == 13


async def test_validation_errors_are_json(srv):
    async with mcp_client(srv) as c:
        for args in ({}, {"id": 5}):
            r = await c.call_tool("kb_get", args)
            assert r.is_error
            body = json.loads(r.content[0].text)
            assert body["code"] == "VALIDATION" and body["message"] and body["hint"]
            assert "kb_get" in body["hint"] and "id" in body["message"]


@pytest.mark.skipif(os.geteuid() == 0, reason="permission checks do not apply to root")
async def test_io_error_is_json(srv):
    data = srv.settings.data_dir
    async with mcp_client(srv) as c:
        data.chmod(0o555)
        try:
            r = await c.call_tool("kb_create", {
                "project": "global", "type": "note", "title": "Io failure probe",
                "summary": "Probe note used to trigger a write failure.", "body": "Some body text here.",
            })
        finally:
            data.chmod(0o755)
    body = err(r)
    assert body["code"] == "IO_ERROR"
    assert "Permission denied" in body["message"] and str(data) in body["message"]
    assert "KB_DATA_DIR" in body["hint"] and "PUID:PGID" in body["hint"]


async def test_unexpected_exception_is_internal(srv, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(srv.kb, "get", boom)
    async with mcp_client(srv) as c:
        r = await c.call_tool("kb_get", {"id": "x"})
    body = err(r)
    assert body == {"code": "INTERNAL", "message": "RuntimeError: kaboom", "hint": "Server bug; see the server log."}
