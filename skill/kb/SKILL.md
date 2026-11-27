---
name: kb
description: "Use the kb knowledge base MCP tools. Call kb_context before planning, debugging or a new feature, and when the user mentions past work. Save a plan, decision or result at checkpoints: plan approved, option chosen, root cause found, task done. Covers project resolution, search, save modes, templates."
---

# kb: read and save project knowledge

Use the kb MCP tools to read what was decided or learned before, and to save what is worth keeping.
Nothing is injected automatically: you must call the tools at the moments below.

## Triggers: when to call kb

- **Start of non-trivial work** (planning, debugging, a new feature): `kb_context`.
- **The user refers to past work** ("as we decided", "continue the plan", "what did we do about X"): `kb_context`, then `kb_search`.
- **Checkpoints, save something**:
  1. plan approved (type plan)
  2. user chose between options (type decision)
  3. root cause found (type result)
  4. task finished with a result worth keeping (type result, or knowledge for reusable facts)

## Projects: resolve once per session

Call `kb_resolve_project(git_remote, dir, subpath)` once per session, before other kb tools.

- `git_remote`: output of `git remote get-url origin` (omit if none).
- `dir`: output of `git rev-parse --show-toplevel`, or the cwd outside git.
- `subpath`: cwd relative to the toplevel (matters in monorepos; omit at the root).
- `project`: only if the user named the project explicitly.

Result `status`: `matched` (use `project`), `unknown` or `ambiguous`. On unknown/ambiguous, **ask the user**
whether to link this location to an existing project (`kb_project_update(slug, add_match={...})`, see
`kb_projects` for the list) or create a new one (`kb_project_create(slug, description, git_remote, dir)`,
`suggested_slug` is a good default). Never guess. The `global` project holds knowledge shared by all projects.

## Read: context, search, get

1. `kb_context(project)`: pinned docs, active plans, recent docs, top tags. Pinned docs always show.
2. `kb_search(query, project)`: default scope is the project plus `global`. Strategy: try 2-3 rephrasings
   (synonyms, shorter or partial words, **the other language, RU and EN**), then widen with `scope="all"`.
3. `kb_get(id)`: read a hit in full. Use `line_numbers=true` only when you will insert by line.
4. `kb_list(project, type="plan", status="active")` browses without a query; `deleted=true` lists the trash.

Search before you create anything, and before re-solving a problem.

## Save: checkpoints and modes

The server runs in one of two modes. The active mode is stated in the reminder line at the end of
every kb_context and kb_search result; follow that line.

- **offer** (default): do not write until the user says yes. Ask in exactly this format and wait:
  `💾 Save decision "JWT over sessions" → billing-api? (y/n)`
- **auto**: save at the checkpoint, then announce in exactly this format:
  `💾 Saved decision "JWT over sessions" (id 01JDXK…) — say "undo" to delete`
  On "undo", call `kb_delete(id, expected_version)` with the version from the save result.

Rules for every save:
- Never silent: always offer or announce.
- Search first (`kb_search`). If a doc on the same topic exists, update it (`kb_update`) or supersede it.
- Small progress: update in place. Significant revision of a plan or decision: create a new doc with
  `links={"supersedes": [old_id]}`; the server marks the old one superseded.
- Types: `plan`, `decision`, `result`, `note` (free-form), `knowledge` (reusable fact; put it in project `global`
  when it applies beyond one project).

## Write: kb_create and kb_update

Create (summary is required: 1-2 sentences saying what it is and the outcome):

```
kb_create(project="billing-api", type="decision", title="JWT over sessions",
          summary="Chose JWT access tokens over server sessions; refresh via rotating cookie.",
          body="## Context\n...\n\n## Decision\n...\n\n## Alternatives\n...\n\n## Consequences\n...",
          tags=["auth", "jwt"])
```

- plan, decision and result bodies need their template headings (see Templates). A missing heading returns
  `MISSING_HEADINGS` with the template.
- `pinned=true` makes a doc always appear in `kb_context`; use it sparingly for rules every session needs.
- The result has `id`, `version`, `size` and `possible_duplicates` (weak matches: skim them).

Update (`expected_version` comes from the latest `kb_get`, `kb_create` or `kb_update` result):

```
kb_update(id="01JDXK...", expected_version="a1b2c3d4e5f6",
          inserts=[{"text": "- Phase 1 done: JWT middleware merged.", "after_heading": "Progress"}])
kb_update(id="01JDXK...", expected_version="a1b2c3d4e5f6",
          edits=[{"old": "2. Phase 2 — pending", "new": "2. Phase 2 — done", "expected_replacements": 1}])
kb_update(id="01JDXK...", expected_version="a1b2c3d4e5f6", meta={"status": "done"})
```

- Plan progress goes under `## Progress`: `inserts` with `after_heading: "Progress"` (created at the end if absent).
- `after_heading` accepts a path such as `Phases::Phase 2`. Other insert anchors: `after_line` (numbers from
  `kb_get(id, line_numbers=true)`, 0 = top) or `at: "end"`.
- `edits` are exact-match: `old` must occur exactly `expected_replacements` times (default 1).
- `meta` patches frontmatter: status (draft, active, done, superseded, archived), tags, pinned, links, summary, title.
- There is no full-content replace: for a big rewrite create a new doc that supersedes the old one.
- After every write check `size.delta`: a large negative number means text was lost by accident.

## Errors: what to do

- `PROJECT_UNKNOWN`: `kb_resolve_project`, or `kb_projects`; ask the user before `kb_project_create`.
- `VERSION_CONFLICT`: someone changed the doc. Re-read with `kb_get`, re-apply your edits to the current text.
- `DUPLICATE`: a similar doc exists (matches are listed). Update it with `kb_update`; or, if this replaces it,
  create with `links={"supersedes": [id]}`; or, if genuinely different, `confirm_new=true`.
- `MISSING_HEADINGS`: rewrite `body` with the headings from the returned template.
- `EDIT_MISMATCH`: `old` was found a different number of times; re-read and use a more exact `old`.
- `AMBIGUOUS_SECTION`: several headings match; use one of the listed paths (`Parent::Child`).
- `NOT_FOUND`: find the doc with `kb_search` or `kb_list`; a trashed doc needs `kb_restore(id)`.
- `VALIDATION`: read the message; it names the valid values.

## Templates

Required headings (exact). Full templates: `kb_guide(section="plan")`, `"decision"`, `"result"`, or `references/`.

- plan: `## Goal`, `## Approach`, `## Phases`, `## Open questions`
- decision: `## Context`, `## Decision`, `## Alternatives`, `## Consequences`
- result: `## Question`, `## Method`, `## Findings`, `## Next steps`
- note, knowledge: free-form
