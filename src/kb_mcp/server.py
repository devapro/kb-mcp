"""MCP server (13 tools), ASGI guard middleware, lifespan with watcher, and the HTTP app.

NOTE: no `from __future__ import annotations` here: tool parameter annotations carry
`Field(description=...)` values built inside `build_mcp` and must be evaluated eagerly.
"""

import asyncio
import contextlib
import fnmatch
import functools
import hmac
import json
import logging
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from kb_mcp import __version__, guide, watcher
from kb_mcp.config import Settings
from kb_mcp.core import KB
from kb_mcp.errors import INTERNAL, IO_ERROR, VALIDATION, KBError

log = logging.getLogger("kb_mcp.server")

ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
Scope_ = Literal["project+global", "project", "global", "all"]


class Edit(BaseModel):
    old: str
    new: str
    expected_replacements: int = 1


class Insert(BaseModel):
    text: str
    after_line: int | None = None
    after_heading: str | None = None
    at: Literal["end"] | None = None


def _dump(items: list[BaseModel] | None) -> list[dict] | None:
    return None if items is None else [i.model_dump(exclude_none=True) for i in items]


def _error_result(err: KBError) -> CallToolResult:
    text = json.dumps(err.to_dict(), ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def _tool_errors(fn):
    """Turn KBError into an `isError` result whose text is exactly the JSON `{code, message, hint, ...}`.

    Returning the CallToolResult (instead of raising ToolError) keeps the SDK from prefixing the text with
    "Error executing tool <name>: ", so agents get clean JSON. OSError becomes `IO_ERROR` and any other exception `INTERNAL` (both logged with a traceback).
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except KBError as err:
            return _error_result(err)
        except ToolError:
            raise
        except OSError as exc:
            log.exception("I/O error in %s", fn.__name__)
            reason = exc.strerror or type(exc).__name__
            where = f": {exc.filename}" if exc.filename else ""
            err = KBError(
                IO_ERROR,
                f"{reason}{where}",
                hint=(
                    "The server cannot read or write its data dir. Check ownership and permissions of "
                    "KB_DATA_DIR on the server host; with Docker it must be owned by PUID:PGID (a folder "
                    "Docker created itself is owned by root). No restart is needed after fixing it."
                ),
            )
            return _error_result(err)
        except Exception as exc:
            log.exception("unexpected error in %s", fn.__name__)
            err = KBError(INTERNAL, f"{type(exc).__name__}: {exc}", hint="Server bug; see the server log.")
            return _error_result(err)

    return wrapper


def _validation_summary(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e["loc"])
        parts.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return "; ".join(parts)


class KBServer(MCPServer):
    """MCPServer whose argument-validation failures use our JSON error format.

    Overrides the public `call_tool`: the SDK raises `ToolError` with the pydantic `ValidationError` as
    `__cause__` when arguments do not match the tool's input schema.
    """

    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if not isinstance(exc.__cause__, ValidationError):
                raise
            err = KBError(
                VALIDATION,
                _validation_summary(exc.__cause__),
                hint=f"Fix the arguments of {name} to match its input schema (required parameters and types).",
            )
            text = json.dumps(err.to_dict(), ensure_ascii=False)
            return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def build_mcp(kb: KB, settings: Settings) -> MCPServer:
    mode = settings.save_mode
    mcp = KBServer(name="kb", instructions=guide.instructions(mode), version=__version__)

    def D(tool: str, param: str):
        return Field(description=guide.param_description(tool, param))

    def tool(name: str, *, read_only: bool = False, destructive: bool | None = None, always_load: bool = False,
             text: bool = False):
        ann = ToolAnnotations(
            read_only_hint=True if read_only else None,
            destructive_hint=destructive,
        )
        return lambda fn: mcp.tool(
            name=name,
            description=guide.tool_description(name, mode),
            annotations=ann,
            meta=ALWAYS_LOAD if always_load else None,
            structured_output=False if text else None,
        )(_tool_errors(fn))

    @tool("kb_resolve_project", read_only=False)
    def kb_resolve_project(
        git_remote: Annotated[str | None, D("kb_resolve_project", "git_remote")] = None,
        dir: Annotated[str | None, D("kb_resolve_project", "dir")] = None,
        subpath: Annotated[str | None, D("kb_resolve_project", "subpath")] = None,
        project: Annotated[str | None, D("kb_resolve_project", "project")] = None,
        extra: Annotated[dict[str, str] | None, D("kb_resolve_project", "extra")] = None,
    ) -> dict[str, Any]:
        return kb.resolve_project(git_remote=git_remote, dir=dir, subpath=subpath, project=project, extra=extra)

    @tool("kb_projects", read_only=True)
    def kb_projects() -> dict[str, Any]:
        return kb.list_projects()

    @tool("kb_project_create")
    def kb_project_create(
        slug: Annotated[str, D("kb_project_create", "slug")],
        description: Annotated[str, D("kb_project_create", "description")],
        git_remote: Annotated[str | None, D("kb_project_create", "git_remote")] = None,
        dir: Annotated[str | None, D("kb_project_create", "dir")] = None,
        subpath: Annotated[str | None, D("kb_project_create", "subpath")] = None,
        meta: Annotated[dict[str, Any] | None, D("kb_project_create", "meta")] = None,
    ) -> dict[str, Any]:
        return kb.create_project(
            slug=slug, description=description, git_remote=git_remote, dir=dir, subpath=subpath, meta=meta
        )

    @tool("kb_project_update")
    def kb_project_update(
        slug: Annotated[str, D("kb_project_update", "slug")],
        description: Annotated[str | None, D("kb_project_update", "description")] = None,
        add_match: Annotated[dict[str, Any] | None, D("kb_project_update", "add_match")] = None,
        remove_match: Annotated[dict[str, Any] | None, D("kb_project_update", "remove_match")] = None,
        meta: Annotated[dict[str, Any] | None, D("kb_project_update", "meta")] = None,
        rename_to: Annotated[str | None, D("kb_project_update", "rename_to")] = None,
    ) -> dict[str, Any]:
        return kb.update_project(
            slug=slug, description=description, add_match=add_match, remove_match=remove_match,
            meta=meta, rename_to=rename_to,
        )

    @tool("kb_context", read_only=True, always_load=True, text=True)
    def kb_context(project: Annotated[str, D("kb_context", "project")]) -> str:
        return kb.context(project=project)

    @tool("kb_search", read_only=True, always_load=True)
    def kb_search(
        query: Annotated[str, D("kb_search", "query")],
        project: Annotated[str | None, D("kb_search", "project")] = None,
        scope: Annotated[Scope_, D("kb_search", "scope")] = "project+global",
        type: Annotated[str | None, D("kb_search", "type")] = None,
        status: Annotated[str | None, D("kb_search", "status")] = None,
        tags: Annotated[list[str] | None, D("kb_search", "tags")] = None,
        limit: Annotated[int, D("kb_search", "limit")] = 10,
    ) -> dict[str, Any]:
        return kb.search(query=query, project=project, scope=scope, type=type, status=status, tags=tags, limit=limit)

    @tool("kb_list", read_only=True)
    def kb_list(
        project: Annotated[str | None, D("kb_list", "project")] = None,
        scope: Annotated[Scope_, D("kb_list", "scope")] = "project+global",
        type: Annotated[str | None, D("kb_list", "type")] = None,
        status: Annotated[str | None, D("kb_list", "status")] = None,
        tags: Annotated[list[str] | None, D("kb_list", "tags")] = None,
        deleted: Annotated[bool, D("kb_list", "deleted")] = False,
        sort: Annotated[Literal["updated", "created", "title"], D("kb_list", "sort")] = "updated",
        limit: Annotated[int, D("kb_list", "limit")] = 20,
        offset: Annotated[int, D("kb_list", "offset")] = 0,
    ) -> dict[str, Any]:
        return kb.list_docs(
            project=project, scope=scope, type=type, status=status, tags=tags,
            deleted=deleted, sort=sort, limit=limit, offset=offset,
        )

    @tool("kb_get", read_only=True)
    def kb_get(
        id: Annotated[str, D("kb_get", "id")],
        line_numbers: Annotated[bool, D("kb_get", "line_numbers")] = False,
    ) -> dict[str, Any]:
        return kb.get(id=id, line_numbers=line_numbers)

    @tool("kb_create", always_load=True)
    def kb_create(
        project: Annotated[str, D("kb_create", "project")],
        type: Annotated[str, D("kb_create", "type")],
        title: Annotated[str, D("kb_create", "title")],
        summary: Annotated[str, D("kb_create", "summary")],
        body: Annotated[str, D("kb_create", "body")],
        ctx: Context,
        tags: Annotated[list[str] | None, D("kb_create", "tags")] = None,
        status: Annotated[str, D("kb_create", "status")] = "active",
        links: Annotated[dict[str, list[str]] | None, D("kb_create", "links")] = None,
        pinned: Annotated[bool, D("kb_create", "pinned")] = False,
        source: Annotated[dict[str, Any] | None, D("kb_create", "source")] = None,
        confirm_new: Annotated[bool, D("kb_create", "confirm_new")] = False,
    ) -> dict[str, Any]:
        headers = ctx.headers
        machine = (headers.get("x-kb-machine") if headers else None) or None
        return kb.create(
            project=project, type=type, title=title, summary=summary, body=body, tags=tags,
            status=status, links=links, pinned=pinned, source=source, confirm_new=confirm_new,
            machine=machine,
        )

    @tool("kb_update")
    def kb_update(
        id: Annotated[str, D("kb_update", "id")],
        expected_version: Annotated[str, D("kb_update", "expected_version")],
        edits: Annotated[list[Edit] | None, D("kb_update", "edits")] = None,
        inserts: Annotated[list[Insert] | None, D("kb_update", "inserts")] = None,
        meta: Annotated[dict[str, Any] | None, D("kb_update", "meta")] = None,
    ) -> dict[str, Any]:
        return kb.update(
            id=id, expected_version=expected_version, edits=_dump(edits), inserts=_dump(inserts), meta=meta
        )

    @tool("kb_delete", destructive=True)
    def kb_delete(
        id: Annotated[str, D("kb_delete", "id")],
        expected_version: Annotated[str, D("kb_delete", "expected_version")],
    ) -> dict[str, Any]:
        return kb.delete(id=id, expected_version=expected_version)

    @tool("kb_restore")
    def kb_restore(id: Annotated[str, D("kb_restore", "id")]) -> dict[str, Any]:
        return kb.restore(id=id)

    @tool("kb_guide", read_only=True, text=True)
    def kb_guide(section: Annotated[str | None, D("kb_guide", "section")] = None) -> str:
        return guide.guide_text(section, mode)

    return mcp


# --------------------------------------------------------------------------- guard middleware


def _hostname(value: str) -> str:
    """Hostname from a Host header value: strip port and IPv6 brackets, lowercase."""
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value[1:]
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value


def _host_ok(host: str | None, patterns: list[str]) -> bool:
    if not host:
        return False
    return any(fnmatch.fnmatchcase(host, p) for p in patterns)


class GuardMiddleware:
    """Host/Origin allow-list and Bearer auth for everything except /health (pure ASGI)."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        patterns = [p.strip().lower() for p in settings.allowed_hosts if p.strip()]
        self.check_hosts = "*" not in patterns
        self.patterns = patterns
        self.token = settings.token.encode() if settings.token else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/health":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if self.check_hosts:
            host = _hostname(headers["host"]) if "host" in headers else None
            if not _host_ok(host, self.patterns):
                log.warning("rejected request: Host %r not allowed", headers.get("host"))
                await self._reply(scope, receive, send, 421, {
                    "error": "host_not_allowed",
                    "message": f"Host {headers.get('host')!r} is not allowed.",
                    "hint": "Add the host name to KB_ALLOWED_HOSTS (comma-separated fnmatch patterns).",
                })
                return
            origin = headers.get("origin")
            if origin is not None:
                origin_host = urlsplit(origin).hostname if origin != "null" else None
                if not _host_ok(origin_host, self.patterns):
                    log.warning("rejected request: Origin %r not allowed", origin)
                    await self._reply(scope, receive, send, 403, {
                        "error": "origin_not_allowed",
                        "message": f"Origin {origin!r} is not allowed.",
                        "hint": "Add the origin's host name to KB_ALLOWED_HOSTS.",
                    })
                    return
        if self.token is not None:
            auth = headers.get("authorization", "")
            scheme, _, supplied = auth.partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.strip().encode(), self.token):
                log.warning("rejected request: missing or invalid bearer token")
                await self._reply(
                    scope, receive, send, 401,
                    {"error": "unauthorized", "message": "Missing or invalid bearer token."},
                    {"WWW-Authenticate": "Bearer"},
                )
                return
        await self.app(scope, receive, send)

    @staticmethod
    async def _reply(scope, receive, send, status: int, body: dict, headers: dict[str, str] | None = None) -> None:
        await JSONResponse(body, status_code=status, headers=headers)(scope, receive, send)


# --------------------------------------------------------------------------- app


def build_app(settings: Settings, *, kb: KB | None = None, debounce_ms: int = watcher.DEBOUNCE_MS):
    owns_kb = kb is None
    if kb is None:
        kb = KB(settings)
    mcp = build_mcp(kb, settings)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host=settings.host,
    )
    app.state.kb = kb
    app.state.mcp = mcp
    app.add_middleware(GuardMiddleware, settings=settings)

    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        async with inner(a) as state:
            stats = await anyio.to_thread.run_sync(kb.reindex)
            log.info("index rebuilt from %s: %s", settings.data_dir, stats)
            stop = asyncio.Event()
            tasks = [
                asyncio.create_task(watcher.watch_changes(kb, stop, debounce_ms), name="kb-watcher"),
                asyncio.create_task(watcher.rescan_loop(kb, settings.rescan_interval, stop), name="kb-rescan"),
            ]
            try:
                yield state
            finally:
                stop.set()
                try:
                    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=10)
                except TimeoutError:
                    for t in tasks:
                        t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                if owns_kb:
                    kb.close()

    app.router.lifespan_context = lifespan
    return app
