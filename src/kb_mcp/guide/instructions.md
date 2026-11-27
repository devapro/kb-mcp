kb: the user's cross-project knowledge base (plans, decisions, results, notes, knowledge).
READ: once per session call kb_resolve_project(git_remote, dir, subpath); on unknown/ambiguous ask the user, never guess. {read_trigger}
{save_trigger} {save_action}
Search with kb_search before creating; prefer kb_update or a superseding doc over duplicates. Search: 2-3 rephrasings incl. the other language (RU/EN), then scope="all".
Writing: summary is required (1-2 sentences: what + outcome); plan/decision/result need template headings; kb_update needs expected_version from the latest read; check size.delta in write results.
Full guide: kb_guide
