# kb-mcp — Design

Self-hosted knowledge base for coding agents. One user, many machines, many projects.
Agents (Claude Code, Codex CLI, Cursor, Gemini CLI) save and find plans, decisions, results,
notes and knowledge through an MCP server; the data is plain Markdown files on disk.

Status: **design agreed 2026-11-27**, not yet implemented. Decision log with rationale: §17.

---

## 1. Goals

- Save the outcome of an agent session (plan, decision, investigation result, knowledge) **outside the repo**, grouped by project, and find it later from any machine.
- Markdown files are the source of truth; a human can browse/edit them with Obsidian, VS Code, vim.
- Works the same for every MCP-capable agent; guidance ships with the server and as an Agent Skill.
- Runs as Docker Compose (central server on LAN/VPN) or natively (single machine, localhost).
- Search works well for **Russian and English**.

## 2. Non-goals (v1)

- Semantic / vector search (schema leaves room for `sqlite-vec` later).
- Multi-user, permissions, sharing.
- Offline mode / multi-master sync. Single central writer only.
- Version history (backup is handled by an external system). Only soft delete.
- Built-in TLS. Use Tailscale (`tailscale serve`) or a reverse proxy.
- Native Windows (supported via WSL).
- Secret filtering — anything may be saved; the data dir is treated as sensitive.

## 3. Architecture

```
 laptop A (Claude Code)  ─┐
 laptop B (Codex/Cursor) ─┼─ MCP Streamable HTTP  ──►  kb-mcp server  ──►  $KB_DATA_DIR/*.md   (canonical)
 desktop (Gemini CLI)    ─┘   Bearer KB_TOKEN          (single process)  └─►  index.sqlite       (derived, FTS5)
                              X-KB-Machine header       ▲
                                                        └── file watcher + 60 s rescan (human edits)
```

- Single Python process, single writer. Endpoints: `/mcp` (MCP Streamable HTTP), `/health` (no auth, no data).
- MCP `instructions` served in `InitializeResult` (and in the discover result for the stateless 2026-07-28 revision when the SDK supports it).
- HTTP only. Token from env.

## 4. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `KB_DATA_DIR` | — (required) | Folder with Markdown files |
| `KB_TOKEN` | — | Bearer token. May be empty **only** if `KB_HOST` is loopback; otherwise startup fails |
| `KB_HOST` | `127.0.0.1` native, `0.0.0.0` in Docker | Bind address |
| `KB_PORT` | `8765` | Port |
| `KB_INDEX_PATH` | Docker: `/index/index.sqlite` (named volume); native: `~/.local/state/kb-mcp/index.sqlite` | SQLite index; never inside `KB_DATA_DIR` |
| `KB_SAVE_MODE` | `offer` | `offer` \| `auto` — see §11.4 |
| `KB_RESCAN_INTERVAL` | `60` | Seconds between safety-net mtime scans |
| `KB_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1,*.ts.net` | Accepted `Host` header patterns (DNS-rebinding guard). Add your LAN IP/hostname when serving on a LAN; `*` disables the check |
| `KB_LOG_LEVEL` | `info` | |
| `PUID` / `PGID` | `1000` | Compose only: container user, so files are owned by the host user |

Native run reads env and `~/.config/kb-mcp/.env`.

## 5. Data layout

```
$KB_DATA_DIR/
  kb.yaml                       # types, templates, settings (optional; defaults built in)
  projects.yaml                 # project registry (§7)
  projects/<slug>/
    plans/2026-11-27-auth-refactor.md
    decisions/
    results/
    notes/
    knowledge/
  global/                       # cross-project space, same type folders; "global" is a reserved slug
    knowledge/ …
  .trash/<YYYY-MM-DD>/<original relative path>
```

- **Project and type are derived from the path**, never stored in frontmatter. Moving a file by hand re-types / re-projects it; changing `type`/`project` via the API moves the file.
- File name `YYYY-MM-DD-<title-slug>.md`, fixed at creation (title changes don't rename; links use `id`).
- Dotfiles/dirs and non-`.md` files are ignored by the indexer (except `.trash/`, indexed as deleted).

## 6. Document model

### 6.1 Frontmatter

```yaml
---
id: 01JDXK3QF8M2V7R5T9W4Y6Z8AB     # ULID, server-assigned, immutable
title: Auth refactor plan
summary: Move from session cookies to JWT; 3 phases, phase 1 done.   # REQUIRED, 1–2 sentences
status: active                      # draft | active | done | superseded | archived
tags: [auth, jwt]
pinned: false                       # pinned docs always listed in kb_context
links:
  supersedes: [01JCZ…]
  related: [01JD0…]
source: { machine: work-laptop, agent: claude-code, branch: feat/jwt }
created: 2026-11-27T14:03:00Z       # server-managed
updated: 2026-11-27T15:10:00Z       # server-managed
---
```

- `source.machine` comes from the `X-KB-Machine` request header (written into client config by the install script); `agent`/`branch` supplied by the agent.
- `version` = first 12 hex chars of SHA-256 of the file bytes. Not stored; returned by reads.

### 6.2 Types and templates (configurable in `kb.yaml`)

| Type | Folder | Required headings on `kb_create` |
|---|---|---|
| plan | `plans/` | `## Goal`, `## Approach`, `## Phases`, `## Open questions` |
| decision | `decisions/` | `## Context`, `## Decision`, `## Alternatives`, `## Consequences` |
| result | `results/` | `## Question`, `## Method`, `## Findings`, `## Next steps` |
| note | `notes/` | — (free-form) |
| knowledge | `knowledge/` | — (free-form) |

Headings are enforced **only on agent create** via `kb_create`. Never on updates, never on hand-written files.
Progress on plans goes under `## Progress` (appended).

### 6.3 Lifecycle

- Small progress → update in place.
- Significant revision of a plan/decision → new doc with `links.supersedes: [old]`; server sets old doc `status: superseded`.
- `archived` = no longer relevant but kept.

### 6.4 Hand-created files

Watcher sees a `.md` without `id` → after 2 s debounce the server injects minimal frontmatter:
`id`, `created`, `title` (first `#` heading or file name), `summary: ""`. Missing summaries are reported in `kb_context` housekeeping. Only files without `id` are touched.

## 7. Projects

### 7.1 Registry — `projects.yaml`

```yaml
billing-api:
  description: Payments backend
  match:
    - git_remote: github.com/acme/billing-api
    - git_remote: gitlab.internal/acme/billing
    - dirs: [/home/me/work/billing, /Users/me/Projects/billing-api]
  meta: { jira: BILL, tags: [backend, payments] }
monorepo-web:
  description: Web app in the monorepo
  match:
    - { git_remote: github.com/acme/mono, subpath: apps/web }
```

- Matchers: `git_remote`, `subpath`, `dirs[]` (absolute paths, differ per machine), plus **arbitrary extra keys** (stored and matchable).
- Editable by hand; the server reloads it on change.

### 7.2 Resolution — `kb_resolve_project`

Client sends what it observes (`git_remote`, `dir`, `subpath`, `project`, `extra`). Precedence:

1. Explicit `project` named by the user.
2. `git_remote` (normalized: scheme, `user@`, `.git` stripped; scp form `host:path` → `host/path`; host lowercased), with `subpath` longest-match for monorepos.
3. `dirs` — longest path-component prefix match.
4. No match → `{status: "unknown", suggested_slug, candidates}`; the agent **asks the user** to link to an existing project (`kb_project_update add_match`) or create one (`kb_project_create`). The server never guesses.

On a match via `git_remote`, the current `dir` is appended to `dirs` automatically.
Rename via `kb_project_update(rename_to)` (moves folder, updates registry). Merge is manual (move folder + edit `projects.yaml`).

## 8. Index & search

### 8.1 Storage

- SQLite at `KB_INDEX_PATH` (outside data dir: avoids backup churn and SQLite-on-NFS/SMB problems).
- Disposable: rebuilt on startup; `rm index.sqlite` is always safe.
- Tables: `docs` (id, project, type, path, title, summary, status, tags, pinned, links, source, created, updated, version, mtime, deleted, deleted_at, original_path), `docs_fts` (FTS5), `tags` (for top-tags).

### 8.2 Text normalization (RU + EN)

FTS5 tokenizers alone fail for Russian morphology (tested: `авторизация`↛`авторизации`, `токенами`↛`токены`). So text is normalized in Python **before** indexing and at query time:

- Cyrillic words → `pymorphy3` lemma (`токенами`→`токен`, `отказались`→`отказаться`).
- Latin words → Snowball English stem (`authorization`→`author`).
- LRU-cached.

FTS5 table (`tokenize='unicode61 remove_diacritics 2'`) holds both original columns (`title, tags, summary, body`) and normalized columns (`title_n, tags_n, summary_n, body_n`).

### 8.3 Query

- Input is plain words; quoted phrases preserved; FTS5 operators never passed raw.
- Match = normalized terms on `*_n` columns **OR** prefix terms (`word*`) on original columns (partial words, identifiers).
- Ranking: BM25 weights title ×10, tags ×5, summary ×3, body ×1; `superseded`/`archived` scored ×0.5 (shown, ranked lower).
- Snippet computed in Python from original body around matched terms.
- Default scope: current project + `global`; `scope: global | all` available.
- Zero hits → result carries a hint: try synonyms / other language / `scope: all`.

### 8.4 Freshness

- Writes through the API update the index synchronously.
- `watchfiles` watcher for external edits; events whose file hash equals the indexed version are no-ops (suppresses self-writes).
- Every `KB_RESCAN_INTERVAL` s a full mtime scan (inotify can miss events on Docker Desktop / network mounts).

## 9. Write path

- **Optimistic locking**: every mutating call takes `expected_version`; mismatch → `VERSION_CONFLICT` error with current version + body and hint "re-read and re-apply your edits".
- **Atomic writes**: temp file in same dir → fsync → `os.replace`. Single asyncio write lock (single process, personal scale).
- **Soft delete only**: `kb_delete` moves file to `.trash/<date>/<original path>`, marks deleted in index. `kb_restore` moves it back; if the path is taken, adds a suffix. Trash is never auto-purged.

## 10. MCP tools (13)

All return structured JSON. Errors: `{code, message, hint}` with codes
`PROJECT_UNKNOWN`, `NOT_FOUND`, `VERSION_CONFLICT`, `DUPLICATE`, `MISSING_HEADINGS`, `EDIT_MISMATCH`, `AMBIGUOUS_SECTION`, `VALIDATION`, `IO_ERROR` (the server cannot read/write its data dir: an `OSError`, message is `strerror: path`), `INTERNAL` (unexpected server exception, `Type: msg`; details only in the server log). At startup `kb-mcp serve` also checks that the data dir is writable (creates and removes a temp file) and exits with code 2 and a message naming the path and uid:gid if not.
Every write result includes `size: {before, after, delta}` (body characters) so an agent notices accidental wipes.

| Tool | Signature → result |
|---|---|
| `kb_resolve_project` | `(git_remote?, dir?, subpath?, project?, extra?)` → `{status: matched\|unknown, project, matched_by, candidates, suggested_slug}` |
| `kb_projects` | `()` → projects with description, doc counts, matchers |
| `kb_project_create` | `(slug, description, git_remote?, dir?, subpath?, meta?)` |
| `kb_project_update` | `(slug, description?, add_match?, remove_match?, meta?, rename_to?)` — link a new location, rename |
| `kb_context` | `(project)` → briefing text (§10.1) |
| `kb_search` | `(query, project?, scope=project+global\|global\|all, type?, status?, tags?, limit=10)` → hits `{id, title, type, project, status, summary, snippet, updated}` |
| `kb_list` | `(project?, scope?, type?, status?, tags?, deleted=false, sort=updated, limit=20, offset=0)` — `deleted=true` lists trash |
| `kb_get` | `(id, line_numbers=false)` → `{meta, body, version, path}`; line numbers = body lines, 1-based, frontmatter excluded |
| `kb_create` | `(project, type, title, summary, body, tags?, status=active, links?, pinned?, source?, confirm_new=false)` → `{id, version, path, possible_duplicates}` |
| `kb_update` | `(id, expected_version, edits?, inserts?, meta?)` → `{version, size}` |
| `kb_delete` | `(id, expected_version)` |
| `kb_restore` | `(id)` |
| `kb_guide` | `(section?)` → full skill content or one template |

### 10.1 `kb_context` output (~300–600 tokens)

```
billing-api — Payments backend · 42 docs (plans 5, decisions 12, results 8, notes 10, knowledge 7)
PINNED: [id] type · title — summary            (project + global)
ACTIVE PLANS: [id] title — status · updated — summary
RECENT (10, excl. superseded/archived): [id] type · title · updated — summary
TOP TAGS: auth(9) jwt(4) stripe(4) …
HOUSEKEEPING: 3 docs missing summary
💾 Checkpoint rule: offer to save when …         (one-line reminder, §11.4)
```

### 10.2 `kb_create` rules

- `summary` required (non-empty).
- Template headings required for plan/decision/result → `MISSING_HEADINGS` with the template in the error.
- **Strong duplicate** (same project + type, excluding superseded/archived) → `DUPLICATE` listing matches; agent must update one of them, or retry with `confirm_new: true` or `links.supersedes`. Rule, on token Jaccard over normalized lemma sets (not char ratios, so series like "Phase 1 results"/"Phase 2 results" don't collide): `(title ≥ 0.8 AND summary ≥ 0.5) OR summary ≥ 0.9`.
- Index-only notes: a hand-edited file whose mtime is >60 s newer than its frontmatter `updated` is indexed with `updated` = mtime (file untouched; `kb_get` still shows the frontmatter value). When two files share an `id`, the older file keeps it and the newer one is rewritten with a fresh id.
- Weak matches (top FTS hits) → returned as non-blocking `possible_duplicates`.
- `links.supersedes` → server marks superseded docs `status: superseded`.

### 10.3 `kb_update` semantics

- `edits: [{old, new, expected_replacements=1}]` — exact match; the number of occurrences of `old` must equal `expected_replacements`, otherwise `EDIT_MISMATCH` (with the actual count). Multi-replace is therefore always deliberate.
- `inserts: [{text, after_line: N}]` (0 = top of body) | `[{text, after_heading: "Progress"}]` | `[{text, at: "end"}]`.
  - `after_heading` appends to the end of that section; accepts a path `Phases::Phase 2` (ancestor chain). Several matches → `AMBIGUOUS_SECTION` listing candidate paths. A single-component heading that doesn't exist is created at the end of the body (level from given `#`s, default `##`).
- `meta: {…}` — patch frontmatter (status, tags, pinned, links, summary, title); `type`/`project` change moves the file.
- No full-content replace (big rewrites → new doc that supersedes).
- Application order, one atomic write: line-number inserts (bottom-up, against the version read) → heading/end inserts → edits (text-anchored) → meta.

## 11. Agent guidance

### 11.1 Layers

1. **Server `instructions`** — ≤ ~1,500 chars; triggers in the first 512 chars; ends with "full guide: `kb_guide`". Claude Code and Gemini CLI inject it; Codex/Cursor surface it weakly or not at all.
2. **Tool descriptions** — ≤ ~1,000 chars each; first sentence = what + when. Triggers **repeated** in `kb_context`, `kb_search`, `kb_create`; these three carry `_meta["anthropic/alwaysLoad"]` so Claude Code doesn't defer them.
3. **`SKILL.md`** (Agent Skills format) — description ≤ ~400 chars, body ≤ ~300 lines; per-type templates in `references/`. Also returned by the `kb_guide` tool (MCP prompts are user-only, so not used for this).
4. **Actionable errors and result hints** — unknown project → "call `kb_resolve_project`"; conflict → "re-read, re-apply"; zero hits → "synonyms / other language / scope all".

### 11.2 Single source

Instructions, tool descriptions, `SKILL.md` and templates are generated from one `guide/` source. A test asserts every parameter/tool name mentioned in the guide exists in the tool schemas (prevents drift).

### 11.3 Read policy

Resolve the project once per session. Call `kb_context` before non-trivial work (planning, debugging, new feature) or when the user refers to past work ("as we decided…", "continue the plan"); then `kb_search` / `kb_get` as needed. Search strategy: 2–3 rephrasings (incl. the other language), then widen scope. No automatic injection via hooks.

### 11.4 Write policy

- Concrete checkpoint events: **plan approved**, **user chose between options**, **root cause found**, **task finished with a result worth keeping**.
- `KB_SAVE_MODE=offer` (default): agent offers in a fixed format and waits:
  `💾 Save decision "JWT over sessions" → billing-api? (y/n)`
- `KB_SAVE_MODE=auto`: agent saves, then announces:
  `💾 Saved decision "…" (id …) — say "undo" to delete`
- Never silent. Search before creating; prefer updating/superseding over duplicates.
- `kb_context` and `kb_search` results end with a one-line checkpoint reminder (adherence decays over long sessions).

## 12. Security

- Single Bearer token (`KB_TOKEN`); refused startup when bound beyond loopback without a token.
- Plain HTTP. Secure transport via Tailscale/WireGuard (encrypted tunnel; `tailscale serve` gives a valid cert) or a reverse proxy (Caddy). No self-signed certs (every client would need the CA trusted).
- README warns: don't expose on untrusted LAN/Wi-Fi without VPN; data dir and its backups may contain sensitive data (no secret filtering by design).
- Token is stored in client MCP configs on each machine.

## 13. Deployment

### 13.1 Docker Compose

- Image: `python:3.13-slim` + uv.
- `${KB_DATA_DIR}` bind-mounted to `/data`; named volume for `/index`.
- `user: "${PUID}:${PGID}"`; port `${KB_PORT:-8765}`; `restart: unless-stopped`; healthcheck on `/health`.
- `.env.example` provided.

### 13.2 Native

- `uv tool install .` (or from git) → `kb-mcp serve`.
- Config from env / `~/.config/kb-mcp/.env`; defaults to `127.0.0.1`.
- HTTP only — **no stdio mode** (one process per agent session would mean multiple writers/watchers on one folder).
- Autostart templates: systemd user unit (Linux), launchd plist (macOS).

## 14. Client installation — `scripts/install-client.sh`

`install-client.sh <server-url> [token] [--machine NAME] [--uninstall]` (bash; Linux/macOS):

- Detects installed agents (`claude`, `codex`, `cursor`, `gemini`) and registers the MCP server in each one's user-level config with `Authorization: Bearer …` and `X-KB-Machine: <name>` (default hostname). Exact per-client config formats verified at implementation time.
- Copies the skill to `~/.claude/skills/kb/` (Claude Code) and `~/.agents/skills/kb/` (Codex, Gemini CLI, Cursor).
- Idempotent; `--uninstall` reverts.

## 15. Repository layout

```
kb-mcp/
  src/kb_mcp/
    server.py      # FastMCP app, HTTP, auth, /health
    tools.py       # tool definitions
    store.py       # files, frontmatter, atomic writes, trash
    index.py       # SQLite FTS5, normalization, ranking
    projects.py    # registry + resolution
    watcher.py     # watchfiles + periodic rescan
    config.py
    guide/         # single source: instructions, tool texts, skill, templates
  skill/kb/SKILL.md + references/   # generated from guide/
  scripts/install-client.sh
  deploy/systemd/kb-mcp.service  deploy/launchd/com.kb-mcp.plist
  tests/
  Dockerfile  docker-compose.yml  .env.example  pyproject.toml  README.md  DESIGN.md
```

## 16. Testing

- **Unit (pytest)**: frontmatter/atomic writes; edit/insert ordering and conflicts; resolution precedence and remote normalization; RU/EN normalization and ranking; duplicate thresholds; template enforcement; soft delete/restore; frontmatter injection for hand-created files; guide↔schema drift.
- **Integration**: real MCP client over Streamable HTTP against a temp data dir (auth, all tools, watcher pick-up of external edits).
- **Smoke**: `docker compose up` → `/health` → create/search/delete.

## 17. Decision log

| # | Decision | Why |
|---|---|---|
| 1 | All agents equal; guidance lives in the server (+ portable skill) | Works across Claude Code, Codex, Cursor, Gemini |
| 2 | One central server over LAN/VPN | One writer, no sync conflicts; offline not needed |
| 3 | Markdown files canonical, index derived | Human-editable; index always rebuildable |
| 4 | SQLite FTS5, not JSON | Ranking, phrases, filters, scales |
| 5 | Keyword search only in v1 | No model/API dependency; agents reformulate well |
| 6 | Python + FastMCP | Native SQLite, uv available |
| 7, 9, 17 | Server-side project resolution: git remote → dirs[] → ask user; extensible matchers | Paths differ per machine; never guess |
| 8, 35 | Offer to save at concrete checkpoints (fixed format, reminders); opt-in `auto` that announces | Avoid junk and missed saves; "offer" alone decays |
| 10 | Five types, type folders, ULID ids | Browsable; links survive renames |
| 11 | `global/` space; default scope project+global | Cross-project knowledge |
| 12 | Optimistic locking via version hash | Multiple machines + human edits |
| 13 | No git; external backup | Out of scope |
| 14, 18 | Single env token, plain HTTP; TLS via Tailscale/proxy | Self-signed certs are painful in every client |
| 15, 34 | Instructions + tool descriptions + SKILL.md; `kb_guide` as a tool; skill in `~/.claude/skills` and `~/.agents/skills` | Prompts are user-only; Claude Code doesn't read `.agents/skills` |
| 16 | `kb_context` on demand, no hooks | Client-agnostic, cheap |
| 19 | Soft delete only, no history | Simplicity; backup external |
| 20 | Required summary; project/type from path; supersede big revisions | Cheap scanning; single source of truth |
| 21 | Edits + inserts (line/heading/end) + meta; no full replace | Token-efficient; rewrites become new docs |
| 22 | Inject minimal frontmatter into hand-made files | Stable ids |
| 23 | 13-tool surface (§10) | Small context footprint |
| 24, 30 | pymorphy3 (RU) + Snowball (EN) normalization + prefix match | FTS5 tokenizers fail on Russian morphology (tested) |
| 25 | `kb_context` briefing format | ~300–600 tokens |
| 26 | Budgets, repeated triggers, alwaysLoad, single source + drift test, actionable errors | Research: uneven client support for instructions; drift observed in prior art |
| 27, 31 | No secret guard; no "never store secrets" rule | User choice; README warns |
| 28 | Index in named volume, PUID/PGID, watcher + 60 s rescan | Clean backups, file ownership, missed inotify events |
| 29, 32 | Repo layout; native `kb-mcp serve`, loopback without token, no stdio | Local use without Docker; single writer |
| 33 | Linux + macOS; Windows via WSL | User's machines |
| 36 | Block strong duplicates unless `confirm_new`/`supersedes` | Server enforcement beats instructions |
| 37 | Enforce template headings on agent create (plan/decision/result) | Templates help only when enforced |
| 38 | Build as designed (not adopt/fork) | No existing tool covers RU morphology + cross-machine project resolution; forking basic-memory (AGPL) costs more |
| 39 | Heading paths + `AMBIGUOUS_SECTION`; `expected_replacements`; size delta on writes; `KB_ALLOWED_HOSTS` | Safer edits; Host check must accept Tailscale/LAN names |

## 18. Deferred / future

- Semantic search (`sqlite-vec` + local embeddings).
- Skills over MCP (SEP-2640 `skill://` resources) once supported beyond Claude Code / VS Code.
- Optional client hooks (session-start context, session-end save prompt) where clients support them.
- Version history; project merge tool; native Windows; web UI.
