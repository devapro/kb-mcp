# CLAUDE.md

kb-mcp is a self-hosted knowledge base for coding agents, served over MCP (Streamable HTTP). Agents save and find plans, decisions, results, notes and knowledge, stored as Markdown files outside the repos, grouped by project. A SQLite FTS5 index with Russian+English normalization makes them searchable. User-facing docs: `README.md`. Spec and decision log: `DESIGN.md`.

## Commands

```bash
uv sync                                   # install with dev deps (Python 3.12+)
uv run pytest -q                          # full suite
uv run pytest -q tests/test_core_docs.py -k duplicate   # a subset
uv run kb-mcp reindex                     # rebuild the index offline (needs KB_DATA_DIR)
uv run kb-mcp build-skill                 # regenerate skill/kb/ from src/kb_mcp/guide/
```

Run the server against a throwaway data dir (never your real one):

```bash
T=$(mktemp -d /tmp/kbdev.XXXX)
KB_ENV_FILE=/dev/null KB_DATA_DIR=$T/data KB_INDEX_PATH=$T/idx/index.sqlite KB_TOKEN=dev KB_PORT=18765 \
  uv run kb-mcp serve        # /health, /mcp; send "Authorization: Bearer dev"
rm -rf $T
```

`KB_ENV_FILE=/dev/null` stops the server from reading `~/.config/kb-mcp/.env`. Without `KB_TOKEN` it only starts on a loopback `KB_HOST`.

## Module map

`src/kb_mcp/`:
- `config.py`: `Settings` from env + `.env` file; validation (token required off-loopback, index outside data dir).
- `cli.py`: `kb-mcp serve | reindex | build-skill`.
- `server.py`: builds the `MCPServer` with the 13 tools (thin wrappers over `KB`), `GuardMiddleware` (Host/Origin allow-list, Bearer auth, `/health` exempt), lifespan (reindex, watcher, rescan loop).
- `core.py`: `KB` service: validation, result shapes, error hints, duplicate check, Markdown <-> index sync, trash.
- `docmodel.py`: frontmatter parse/serialize, version hash, ULIDs, slugs, headings, type definitions and `kb.yaml`.
- `edits.py`: `kb_update` edits/inserts (exact match, line/heading/end inserts, heading paths).
- `index.py`: SQLite FTS5 index (derived data), BM25 search, listing, counts.
- `textnorm.py`: RU lemmas (pymorphy3) + EN stems (Snowball), FTS query builder, snippets, `similarity`.
- `projects.py`: `projects.yaml` registry, git-remote normalization, project resolution, auto-add of dirs.
- `watcher.py`: `watchfiles` watcher (2 s debounce) and periodic rescan.
- `fsutil.py`: `atomic_write`. `errors.py`: `KBError` and error codes.
- `guide/`: single source of all agent guidance: `instructions.md`, `tools.yaml` (tool + parameter text), `fragments.yaml` (shared triggers, save modes, reminders), `skill.md`, `templates/*.md`; `__init__.py` renders them.

Elsewhere:
- `skill/kb/`: **GENERATED** by `kb-mcp build-skill`. Never edit by hand.
- `scripts/install-client.sh`: registers the server and skill in Claude Code, Codex CLI, Cursor, Gemini CLI.
- `scripts/selftest.py`: end-to-end check of a running server over MCP (creates notes in `global`, then trashes them); `tests/test_selftest.py` runs it against an in-process server, so keep its check count in sync.
- `deploy/systemd/`, `deploy/launchd/`: autostart units for native runs. `Dockerfile`, `docker-compose.yml`, `.env.example`: container run.
- `tests/`: pytest; `conftest.py` has the `kb` fixture (temp data dir and index).

## Invariants

- Markdown files are canonical. The index is derived, lives outside the data dir (`KB_INDEX_PATH`) and must always be safe to delete and rebuild.
- The server process is the single writer. No stdio mode; do not add a second writer.
- Mutating calls (`kb_update`, `kb_delete`) require `expected_version` (first 12 hex of SHA-256 of the file bytes); mismatch -> `VERSION_CONFLICT` with the current body.
- File writes go through `fsutil.atomic_write` (temp file, fsync, `os.replace`). Never write a doc in place.
- Every public `KB` method runs under one `RLock` (the `@_locked` decorator): sync tools run in worker threads and the watcher calls in from another thread. New public methods must use it.
- No full-content replace in `kb_update` (edits, inserts, meta only). A big rewrite is a new doc that supersedes the old one.
- Delete is soft only: move to `.trash/<date>/<original path>`; never purge.
- Project and type derive from the path, not frontmatter. `global` is a reserved slug.

## Guidance single source

- Edit text only in `src/kb_mcp/guide/`, then run `uv run kb-mcp build-skill` and commit the regenerated `skill/kb/`. Never hand-edit `skill/kb/` or duplicate guidance in `server.py` or `core.py` (code may only call `guide.*`).
- `tests/test_guide.py` enforces: instructions <= 1500 chars with triggers in the first 512 and `kb_guide` at the end; each tool description 20..1000 chars; skill description <= 400 chars and body <= 300 lines; `skill/kb/` equals a fresh build (staleness); every `kb_*` token in guide text is a real tool; every `kb_x(arg=...)` call uses real parameter names; every real parameter has a description in `tools.yaml`.
- Adding or renaming a tool or parameter: change `server.py`, add its text to `tools.yaml`, update the `TOOLS` list in the test, rebuild the skill.
- Placeholders in guide texts: `{read_trigger}`, `{save_trigger}`, `{save_action}`, `{reminder}`, `{save_modes}`; other braces are left alone.

## MCP SDK 2.x gotchas

- Import the server from `mcp.server.mcpserver` (`MCPServer`, `Context`), not `FastMCP`; types come from `mcp_types`; `ToolError` from `mcp.server.mcpserver.exceptions`.
- HTTP is stateless JSON: `streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True, ...)`. The SDK's DNS-rebinding protection is disabled on purpose; `GuardMiddleware` does the Host/Origin/Bearer checks.
- Tool metadata goes through `meta=`: `{"anthropic/alwaysLoad": True}` is set on `kb_context`, `kb_search`, `kb_create` (tests assert exactly this set).
- `server.py` must not use `from __future__ import annotations`: parameter annotations contain `Field(description=...)` built at call time and must be evaluated eagerly.
- `KBError` is returned as a `CallToolResult(is_error=True)` whose text is the bare JSON, to avoid the SDK's "Error executing tool" prefix. Text-returning tools (`kb_context`, `kb_guide`) use `structured_output=False`.
- Request headers (`X-KB-Machine`) are read from `ctx.headers`.
- Tests use `mcp.client.streamable_http` with `httpx2` against `build_app`.

## Testing rules

- Never touch the real `~/.claude`, `~/.codex`, `~/.cursor`, `~/.gemini`, `~/.agents`. `tests/test_install_client.py` runs the script with a temp `HOME` and stub CLIs on `PATH`; keep it that way. Do not run `install-client.sh` for real while developing.
- The shellcheck test is skipped when `shellcheck` is not installed; run `shellcheck scripts/install-client.sh` yourself if you change the script.
- Core tests use a temp data dir and index (`kb`/`settings` fixtures). Never point a test or a trial server at a real data dir.
- Add or update tests with every behavior change. Run `uv run pytest -q` before reporting done.

## Spec and housekeeping

- `DESIGN.md` is the spec. When behavior changes, update the relevant section and append to the decision log (section 17). Update both `README.md` and `README.ru.md` (keep them in sync) when user-visible behavior, env vars or commands change.
- Do not commit secrets, `.env` files or real data. `.env.example` holds placeholders only.
- Keep dependencies minimal; Docker pins uv and Python 3.13, the project supports Python 3.12+.
