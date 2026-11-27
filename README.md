# kb-mcp

**English** | [Русский](README.ru.md)

A self-hosted knowledge base for coding agents, served over MCP (Streamable HTTP). One user, many machines, many projects.

Agents (Claude Code, Codex CLI, Cursor, Gemini CLI) save and find **plans, decisions, results, notes and knowledge**. Everything is stored **outside your repos**, grouped by project, as plain Markdown files, so you can browse and edit it with Obsidian, VS Code or vim, and find it again from any machine. Search works for **Russian and English**.

- Markdown files are the source of truth; the SQLite FTS5 search index is derived and disposable.
- One central server (Docker Compose on a LAN/VPN host) or a native process on one machine.
- Agent guidance ships with the server (MCP `instructions`, tool descriptions, the `kb_guide` tool) and as an Agent Skill.

## How it works

```
 laptop A (Claude Code)  ─┐
 laptop B (Codex/Cursor) ─┼─ MCP Streamable HTTP ──►  kb-mcp server  ──►  $KB_DATA_DIR/*.md  (canonical)
 desktop (Gemini CLI)    ─┘   Bearer KB_TOKEN         (one process,   └─►  index.sqlite      (derived, FTS5)
                              X-KB-Machine header      single writer)
                                                          ▲
                                                          └── file watcher + periodic rescan (your hand edits)
```

One Python process is the only writer. Endpoints: `/mcp` (MCP) and `/health` (no auth, no data). The index is rebuilt from the files on every start.

## Quick start (Docker Compose)

```bash
git clone <this repo> kb-mcp && cd kb-mcp
cp .env.example .env
openssl rand -hex 32          # paste the output into KB_TOKEN in .env
$EDITOR .env                  # set KB_DATA_DIR (host folder for the Markdown files), PUID/PGID
( . ./.env && mkdir -p "$KB_DATA_DIR" )   # create the data folder yourself, as your user
docker compose up -d --build
curl http://localhost:8765/health      # {"status":"ok"}
```

- `KB_DATA_DIR` and `KB_TOKEN` are required; Compose refuses to start without them (the container binds `0.0.0.0`, so a token is mandatory).
- The data folder is bind-mounted at `/data`; the index lives in the named volume `kb-index` (`/index`), never inside your data folder.
- Create the data folder yourself before the first `docker compose up`. If it is missing, Docker creates it owned by root, the container user (`PUID:PGID`) cannot write to it, reads work but every write tool fails with `IO_ERROR`. For a path you can't create as your user (e.g. under `/srv`): `sudo mkdir -p <path> && sudo chown $(id -u):$(id -g) <path>`.
- The container runs as `PUID:PGID` (default `1000:1000`) so files belong to your host user.
- Compose passes `KB_TOKEN`, `KB_SAVE_MODE`, `KB_ALLOWED_HOSTS`, `KB_RESCAN_INTERVAL` and `KB_LOG_LEVEL` explicitly (no `env_file`), so the host path in `KB_DATA_DIR` never overrides the in-container `/data`. `KB_PORT` in `.env` is the published host port; the container always listens on 8765.
- The container uses Docker's default `bridge` network (`network_mode: bridge`); Compose creates no project network, so it starts even when Docker's address pools are exhausted. To run a reverse-proxy container next to it on a shared network, replace `network_mode` with `networks`.
- Logs: `docker compose logs -f`. Upgrade: `git pull && docker compose up -d --build`.

Next: [connect your agents](#connecting-agents). Read [Security](#security) before exposing the port beyond localhost.

## Native run

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+. Linux and macOS (Windows via WSL).

```bash
uv tool install .                      # or: uv tool install git+<repo-url>
mkdir -p ~/.config/kb-mcp
echo 'KB_DATA_DIR=/home/me/kb-data' > ~/.config/kb-mcp/.env
kb-mcp serve                           # http://127.0.0.1:8765/mcp
```

- Settings come from environment variables and `~/.config/kb-mcp/.env` (`$XDG_CONFIG_HOME` is honored; point elsewhere with `KB_ENV_FILE`). Real `KB_*` environment variables win over the file.
- Binds to `127.0.0.1` by default, where an empty `KB_TOKEN` is allowed. A non-loopback `KB_HOST` without `KB_TOKEN` fails at startup.
- The index defaults to `~/.local/state/kb-mcp/index.sqlite` (`$XDG_STATE_HOME` is honored).
- HTTP only; there is **no stdio mode** (one process per agent session would mean several writers on one folder). All agents connect to the same running server.
- CLI: `kb-mcp serve [--host HOST] [--port PORT]`, `kb-mcp reindex`, `kb-mcp build-skill [--out DIR]` (a development command), `kb-mcp --version`.

### Autostart

**Linux (systemd user unit):**

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/kb-mcp.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kb-mcp
loginctl enable-linger "$USER"         # keep running when logged out
journalctl --user -u kb-mcp -f         # logs
```

The unit runs `~/.local/bin/kb-mcp serve` (where `uv tool install` puts it) and restarts on failure; configuration comes from `~/.config/kb-mcp/.env`.

**macOS (launchd agent):**

```bash
mkdir -p ~/Library/LaunchAgents ~/Library/Logs
sed "s/USERNAME/$(id -un)/g" deploy/launchd/com.kb-mcp.plist > ~/Library/LaunchAgents/com.kb-mcp.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kb-mcp.plist
# stop: launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.kb-mcp.plist
```

Logs: `~/Library/Logs/kb-mcp.log` and `kb-mcp.err.log` (uvicorn and Python logging go to stderr, so look in `kb-mcp.err.log` first). Both units expect the binary at `~/.local/bin/kb-mcp`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `KB_DATA_DIR` | required | Folder with the Markdown files (created if missing) |
| `KB_TOKEN` | none | Bearer token. May be empty only when `KB_HOST` is loopback; otherwise startup fails |
| `KB_HOST` | `127.0.0.1`; `0.0.0.0` in Docker | Bind address (`kb-mcp serve --host` overrides) |
| `KB_PORT` | `8765` | Port (`--port` overrides). In Compose: the published host port |
| `KB_INDEX_PATH` | native: `~/.local/state/kb-mcp/index.sqlite`; Docker: `/index/index.sqlite` | SQLite index; must be outside `KB_DATA_DIR` |
| `KB_SAVE_MODE` | `offer` | `offer` or `auto`, see [save modes](#save-modes) |
| `KB_RESCAN_INTERVAL` | `60` | Seconds between safety-net rescans of the data folder (must be > 0) |
| `KB_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1,*.ts.net` | Comma-separated `fnmatch` patterns for the `Host`/`Origin` host name (DNS-rebinding guard). Add your LAN IP/host name when serving on a LAN; `*` disables the check |
| `KB_LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` |
| `KB_ENV_FILE` | `~/.config/kb-mcp/.env` | Alternative env file (native run) |
| `PUID` / `PGID` | `1000` | Compose only: container user, so files are owned by the host user |

## Security

- **Authentication** is one Bearer token (`KB_TOKEN`) sent as `Authorization: Bearer ...`. The server refuses to start beyond loopback without a token. Only `/health` is unauthenticated.
- **Host and Origin checks.** Every request's `Host` header (and `Origin`, when present) must match `KB_ALLOWED_HOSTS`; ports are ignored. See [LAN use](#multi-machine-use-lan-and-tailscale).
- **Transport is plain HTTP.** There is no built-in TLS, and self-signed certificates are deliberately not used (every client would need the CA trusted). Put encryption in front:
  - **Tailscale**: reach the server over the tailnet, or run `tailscale serve` for HTTPS with a valid certificate (`*.ts.net` host names are accepted by default).
  - **WireGuard** or another VPN between your machines and the server.
  - **A reverse proxy** such as Caddy terminating TLS (add its public host name to `KB_ALLOWED_HOSTS`).
- **Do not expose the port on an untrusted LAN or Wi-Fi without a VPN.** Anyone who can sniff the traffic can read the token and your notes.
- **The token is stored in client configs** on every machine you connect. By default `install-client.sh` writes it in plain text and `chmod 600`s the files it writes; with `--token-env VAR` only a reference is stored. Rotate the token if a machine is lost.
- **The data folder and its backups may contain sensitive data.** There is deliberately no secret filtering; agents may save anything.

## Multi-machine use (LAN and Tailscale)

Run the server on one always-on host and point every machine's agents at it. Clients send an `X-KB-Machine` header (set by `install-client.sh`), recorded as `source.machine` in documents they create.

The default `KB_ALLOWED_HOSTS` covers only localhost and `*.ts.net`. If clients reach the server as `http://192.168.1.50:8765` or `http://kb.lan:8765`, add that address:

```
KB_ALLOWED_HOSTS=localhost,127.0.0.1,::1,*.ts.net,192.168.1.50,kb.lan
```

A request whose `Host` matches nothing gets **HTTP 421**; a disallowed `Origin` gets **403**. If agents report 421 after you move the server or change its address, this is the cause. `/health` is exempt from the Host check and from auth. A plain LAN is acceptable only on a network you fully trust; otherwise use Tailscale or a VPN.

## Connecting agents

On each client machine, from a checkout of this repo:

```bash
scripts/install-client.sh <server-url> [token] [--machine NAME] [--token-env VAR] [--skill-dir DIR] [--force]
scripts/install-client.sh --uninstall [--force]
# example
scripts/install-client.sh https://kb.my-tailnet.ts.net MYTOKEN --machine work-laptop
```

The URL is the server's base URL as the client reaches it; `http://host:8765` and `http://host:8765/mcp` are equivalent (the script appends `/mcp`). The token is optional (a loopback server may run without one; then no `Authorization` header is written). The script (bash 3.2+, Linux/macOS) registers a server named `kb` with `Authorization: Bearer <token>` and `X-KB-Machine: <name>` headers in every agent it detects:

| Client | Detected by | What the script does |
|---|---|---|
| Claude Code | `claude` on PATH | `claude mcp remove kb --scope user`, then `claude mcp add --transport http --scope user kb <url> --header ...` |
| Codex CLI | `codex` on PATH or the `~/.codex` dir (`$CODEX_HOME`) | removes any `[mcp_servers.kb]` table (and subtables) from `config.toml`, leaves the rest untouched, appends a new table with `http_headers` |
| Cursor | `~/.cursor` dir, `cursor` or `cursor-agent` on PATH, or `/Applications/Cursor.app` | merges `mcpServers.kb` into `~/.cursor/mcp.json` with `jq` (file created if missing, other servers kept) |
| Gemini CLI | `gemini` on PATH or the `~/.gemini` dir | `gemini mcp add --scope user --transport http kb <url> -H ...`; without the CLI, or with `--token-env`, `~/.gemini/settings.json` is edited with `jq` |

Options:

- `--machine NAME`: value of `X-KB-Machine` (default `hostname -s`).
- `--token-env VAR`: store references to the environment variable `VAR` instead of the token (Claude `Bearer ${VAR}`, Codex `bearer_token_env_var`, Cursor `${env:VAR}`, Gemini `${VAR}`). Export `VAR` in the environment of each agent; GUI apps such as Cursor launched from the Dock/menu do not see shell rc exports. If `~/.gemini/settings.json` is JSONC (comments) and `jq` cannot parse it, the script prints the entry to add by hand and continues.
- `--skill-dir DIR`: skill source (default `skill/kb` next to the script).
- `--force`: overwrite (or, with `--uninstall`, remove) an existing `kb` skill directory that this script did not install.
- `--uninstall`: reverts the registration for every detected agent (CLI remove, delete the Codex table, remove `mcpServers.kb` from the JSON files) and removes the skill directories this script installed. Missing pieces are not errors.

Behavior:

- Idempotent: re-running gives the same result (one Codex table, no duplicate entries).
- Files the script writes (`config.toml`, `mcp.json`, `settings.json`) are `chmod 600`, and a copy of the previous content is saved as `<file>.kb-mcp.bak` (the newest backup overwrites the older one). Claude Code's own CLI manages its own files. A token on the command line is briefly visible in the process list; prefer `--token-env` on shared machines.
- Prints one line per client (done, failed, or skipped because not detected) and a summary. A failing client (for example `jq` missing for Cursor) does not stop the others; the exit code is non-zero only for usage errors or when every detected client failed. With no agent detected it says so and exits 0.
- For plain `http://` on a non-loopback host it prints a security reminder (see [Security](#security)).

### The skill

The script copies the `kb` Agent Skill to `~/.claude/skills/kb/` (when Claude Code is detected) and `~/.agents/skills/kb/` (when Codex, Gemini CLI or Cursor is detected). It writes a `.kb-mcp-installed` marker into each directory it installs, and will not overwrite or remove an existing `kb` skill directory without that marker unless you pass `--force`. Cursor also reads `~/.claude/skills`, so with both Claude Code and Cursor installed it may list the skill twice; this is harmless.

Agents are guided by the server `instructions`, the tool descriptions, the skill, and the `kb_guide` tool. Claude Code and Gemini CLI use the server instructions; Codex and Cursor surface them weakly or not at all, which is why the skill and tool descriptions repeat the key triggers.

### Manual configuration

Replace `URL` (ending in `/mcp`), `TOKEN` and `NAME`.

**Claude Code:**

```bash
claude mcp add --transport http --scope user kb URL \
  --header "Authorization: Bearer TOKEN" --header "X-KB-Machine: NAME"
```

**Codex CLI** (`~/.codex/config.toml`; `chmod 600` it):

```toml
[mcp_servers.kb]
url = "URL"
http_headers = { "Authorization" = "Bearer TOKEN", "X-KB-Machine" = "NAME" }
# or, instead of a literal token: bearer_token_env_var = "KB_MCP_TOKEN"
```

**Cursor** (`~/.cursor/mcp.json`):

```json
{ "mcpServers": { "kb": { "url": "URL",
  "headers": { "Authorization": "Bearer TOKEN", "X-KB-Machine": "NAME" } } } }
```

**Gemini CLI** (`~/.gemini/settings.json`):

```json
{ "mcpServers": { "kb": { "httpUrl": "URL",
  "headers": { "Authorization": "Bearer TOKEN", "X-KB-Machine": "NAME" } } } }
```

For the skill, copy `skill/kb/` to the directories above.

## Data layout

```
$KB_DATA_DIR/
  kb.yaml                       # optional: extra/overridden types and templates
  projects.yaml                 # project registry
  projects/<slug>/
    plans/2026-11-27-auth-refactor.md
    decisions/  results/  notes/  knowledge/
  global/                       # cross-project space, same type folders
  .trash/<YYYY-MM-DD>/<original relative path>
```

- **Project and type come from the path**, not from frontmatter. Moving a file by hand re-types or re-projects it; `kb_update` with `meta.type`/`meta.project` moves it for you. `global` is a reserved project slug.
- File names are `YYYY-MM-DD-<title-slug>.md`, fixed at creation (a `-2` suffix resolves collisions); documents link by `id` (a ULID), so renames are safe.
- Frontmatter fields: `id`, `title`, `summary` (required for agent-created docs, 1-2 sentences), `status` (`draft | active | done | superseded | archived`), `tags`, `pinned`, `links` (`supersedes`, `related`), `source` (`machine`, `agent`, `branch`), `created`, `updated`.
- Files under dot-folders, non-`.md` files and `.md` files outside `projects/<slug>/<type folder>/` or `global/<type folder>/` are ignored (except `.trash/`, which is indexed as deleted).

### Types

| Type | Folder | Required headings on agent create |
|---|---|---|
| plan | `plans/` | Goal, Approach, Phases, Open questions |
| decision | `decisions/` | Context, Decision, Alternatives, Consequences |
| result | `results/` | Question, Method, Findings, Next steps |
| note | `notes/` | free-form |
| knowledge | `knowledge/` | free-form |

Headings are enforced only when an agent creates a document with `kb_create`; never on updates or hand-written files. `kb.yaml` can add types or change a type's folder and template:

```yaml
types:
  runbook: { folder: runbooks, template: "## Trigger\n\n## Steps\n\n## Rollback\n" }
```

The required headings of a type are the `##` headings of its template.

### Editing by hand

Open the data folder in Obsidian, VS Code or any editor. A file watcher (2 s debounce) plus the periodic rescan (for network mounts and Docker Desktop, where inotify can miss events) pick up changes.

- **New hand-made `.md` files** get minimal frontmatter injected about 2 s after you save: `id`, `created`, `title` (first `#` heading or file name) and `summary: ""`. Only files without an `id` are rewritten. Documents without a summary are listed in the `kb_context` housekeeping line.
- **Edited files** are re-indexed. The index uses the file's modification time as `updated` when it is newer than the frontmatter value, so hand-edited docs show up as recent; the file itself is not rewritten.
- **Copied files** (the same `id` in two files): the newer copy gets a fresh `id`; the original keeps its own.
- **Broken frontmatter** (invalid YAML): the file is left alone and not indexed until fixed; `kb_context` lists it under housekeeping and the server logs a warning.
- `projects.yaml` and `kb.yaml` may be edited by hand; the server reloads them on change.
- **Delete is soft**: `kb_delete` moves the file to `.trash/<date>/<original path>` and `kb_restore` moves it back (adding a suffix if the path is taken). The trash is never purged automatically. Deleting a file by hand just removes it from the index.

## Projects

Paths differ per machine, so the server resolves the project from what the client observes. `projects.yaml`:

```yaml
billing-api:
  description: Payments backend
  match:
    - git_remote: github.com/acme/billing-api
    - dirs: [/home/me/work/billing, /Users/me/Projects/billing-api]
  meta: { jira: BILL, tags: [backend, payments] }
monorepo-web:
  description: Web app in the monorepo
  match:
    - { git_remote: github.com/acme/mono, subpath: apps/web }
```

`kb_resolve_project` applies, in order: (1) a project the user named explicitly; (2) `git_remote`, normalized (scheme, `user@`, port and `.git` dropped, scp form `host:path` converted, host lowercased), with `subpath` longest-match for monorepos; (3) `dirs` by longest path prefix; (4) otherwise `unknown`. Two equally good matches give `ambiguous`.

The server never guesses: on `unknown` or `ambiguous` the **agent asks you** whether to link the location to an existing project (`kb_project_update` with `add_match`) or create a new one (`kb_project_create`). When the same repo is opened on another machine, its normalized git remote matches the existing project and the new folder is added to `dirs` automatically. Rename a project with `kb_project_update(rename_to)` (moves the folder, ids stay valid); merging is manual (move the files, edit `projects.yaml`). A folder `projects/<slug>/` without a registry entry is still a valid (unregistered) project.

## Save modes

Agents save at concrete checkpoints: **plan approved**, **user chose between options**, **root cause found**, **task finished with a result worth keeping**. They search before creating and prefer updating or superseding to duplicating. Saving is never silent.

- `KB_SAVE_MODE=offer` (default): the agent asks first and waits.
  `💾 Save decision "JWT over sessions" → billing-api? (y/n)`
- `KB_SAVE_MODE=auto`: the agent saves, then announces; "undo" deletes it (soft).
  `💾 Saved decision "…" (id …) — say "undo" to delete`

`kb_context` and `kb_search` results end with a one-line checkpoint reminder stating the active mode, because adherence decays in long sessions. Reads are on demand (no hooks): the agent calls `kb_context` before non-trivial work or when you mention past work.

## Tools

13 tools. Most return JSON; `kb_context` and `kb_guide` return text. Failures are tool errors whose text is the JSON `{code, message, hint, ...}`; codes: `PROJECT_UNKNOWN`, `NOT_FOUND`, `VERSION_CONFLICT`, `DUPLICATE`, `MISSING_HEADINGS`, `EDIT_MISMATCH`, `AMBIGUOUS_SECTION`, `VALIDATION`. Every write result includes `size: {before, after, delta}` (body characters) so an accidental wipe is noticeable.

| Tool | What it does |
|---|---|
| `kb_resolve_project` | Map git remote / directory / explicit name to a project (`matched`, `unknown` or `ambiguous`) |
| `kb_projects` | List projects with description, doc counts and matchers |
| `kb_project_create` | Register a project |
| `kb_project_update` | Edit description/meta, add or remove matchers, rename |
| `kb_context` | Briefing for a project: pinned and active plans, recent docs, top tags, housekeeping |
| `kb_search` | Full-text search (RU+EN) with scope and type/status/tag filters (default 10 hits, max 50) |
| `kb_list` | List documents with filters and sorting; `deleted=true` lists the trash (default 20, max 100) |
| `kb_get` | Read a document: metadata, body, `version`, path; optional line numbers |
| `kb_create` | Create a document (summary and template headings required; blocks near-duplicates) |
| `kb_update` | Apply `edits` (exact text), `inserts` (by line, heading or end) and frontmatter `meta` patches |
| `kb_delete` | Soft delete to `.trash/` |
| `kb_restore` | Restore from the trash |
| `kb_guide` | Return the full agent guide, or one template or section |

### Duplicate check

`kb_create` is blocked with `DUPLICATE` only for a near-identical document in the same project and type (not `superseded`/`archived`): title word overlap >= 0.8 **and** summary word overlap >= 0.5, or summary word overlap >= 0.9 (overlap of normalized lemmas/stems). The agent then updates the existing document, or retries with `confirm_new=true` or `links.supersedes`. Weaker matches come back as non-blocking `possible_duplicates`. Series such as "Phase 1 results" and "Phase 2 results" are not blocked. `links.supersedes` marks the old document `superseded`.

### Optimistic locking

`kb_get`, `kb_create` and `kb_update` return a `version` (first 12 hex characters of the file's SHA-256). Every mutating call (`kb_update`, `kb_delete`) takes it back as `expected_version`. If the file changed in between (another machine, or you in an editor), the call fails with `VERSION_CONFLICT` and includes the current body, so the agent re-reads and re-applies. There is no full-content replace; a large rewrite is a new document that `supersedes` the old one. Writes are atomic (temp file, fsync, rename).

## Search

Keyword search with proper Russian morphology, which plain FTS5 tokenizers get wrong. Text is normalized in Python before indexing and at query time: Cyrillic words become `pymorphy3` lemmas (`токенами` → `токен`), Latin words get a Snowball English stem (`authorization` → `author`). Queries also match word **prefixes** on the original text, so partial words and identifiers work.

- Input is plain words, matched with OR and ranked by BM25 (title x10, tags x5, summary x3, body x1). A `"quoted phrase"` is kept together. FTS5 operators are never passed through.
- `superseded` and `archived` documents are shown but ranked lower (x0.5).
- **Cross-language search does not exist**: a Russian query will not find an English document. Retry the query in the other language (agents are told to do this), or use shorter or partial words, then `scope: "all"`.
- Scopes: `project+global` (default), `project`, `global`, `all`. Without a `project`, search and list use `all` and say so.
- Zero hits return a hint to rephrase.

## Maintenance

- **Reindex:** the index is rebuilt from the data folder on every server start, so a restart (`docker compose restart`, `systemctl --user restart kb-mcp`) is the normal way. `kb-mcp reindex` does the same offline and prints stats; run it only while the server is stopped.
- **The index is disposable.** Deleting `index.sqlite` (or the `kb-index` volume) is always safe.
- **Backup:** copy the data folder (preserve file modification times, e.g. `rsync -a`, `cp -a`). That is all there is; the index is not needed. Backups may contain sensitive data.
- **Upgrade:** Docker `git pull && docker compose up -d --build`; native `uv tool install --reinstall .` and restart.
- **Token rotation:** change `KB_TOKEN`, restart the server, re-run `install-client.sh` on each machine.
- **Self-test:** from a repo checkout, `KB_MCP_TOKEN=<token> uv run python scripts/selftest.py http://HOST:8765` checks save, search (EN/RU), duplicates, supersedes, version conflicts and delete end to end (exit code 0 = all passed). It creates test notes in `global` tagged `kb-selftest` and moves them to the trash afterwards, where they stay.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `curl http://HOST:8765/health` fails | Server not running or port not reachable; check logs (`docker compose logs`, `journalctl --user -u kb-mcp`) |
| **401** `unauthorized` | Token missing or wrong in the client config; with `--token-env`, the variable is not exported in the agent's environment |
| **421** `host_not_allowed` | The `Host` the client used is not in `KB_ALLOWED_HOSTS`; add it and restart |
| **403** `origin_not_allowed` | A request carried an `Origin` header that is not allowed; add its host to `KB_ALLOWED_HOSTS` |
| Startup: `KB_TOKEN is required` | Non-loopback `KB_HOST` without a token |
| Startup: `data dir not writable` / tool error `IO_ERROR` (`Permission denied`) | The server user (`PUID:PGID`) cannot write `KB_DATA_DIR`; a folder Docker created itself is owned by root. Fix: `sudo chown -R PUID:PGID <KB_DATA_DIR>`. For `IO_ERROR` at runtime no restart is needed; after a startup failure run `docker compose up -d` |
| Tools not visible in the agent | Restart the agent after `install-client.sh`; check the URL ends at `/mcp` |
| Hand edit not found by search | Wait for the 2 s watcher debounce or the rescan; check the file is under `projects/<slug>/<type folder>/` and the frontmatter is valid YAML (see `kb_context` housekeeping and the logs) |

Rejected requests are logged at warning level. `KB_LOG_LEVEL=debug` shows more.

## Development

```bash
uv sync
uv run pytest -q
```

See `CLAUDE.md` for the module map, invariants and testing rules, and `DESIGN.md` for the spec and decision log.

## Limitations and non-goals

- No semantic/vector search (keyword search only) and no cross-language matching.
- Single user: no multi-user, permissions or sharing.
- No offline mode or multi-master sync: one central writer.
- No version history or git (only soft delete; use external backups).
- No built-in TLS; use Tailscale, a VPN or a reverse proxy.
- No stdio transport.
- No secret filtering; the data folder is treated as sensitive.
- Native Windows is not supported (use WSL).
- The index is fully rebuilt on every start (fast at personal scale).
- Restoring a backup without preserved modification times makes every document look recently updated.
