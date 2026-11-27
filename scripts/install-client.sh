#!/usr/bin/env bash
# Register the kb-mcp server (and the kb skill) in the user-level config of every
# installed coding agent: Claude Code, Codex CLI, Cursor, Gemini CLI.
# Compatible with bash 3.2 (macOS): no associative arrays, mapfile or sed -i.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_NAME="kb"

usage() {
  cat <<'USAGE'
Usage: install-client.sh <server-url> [token] [options]
       install-client.sh --uninstall [options]

Registers the kb-mcp server in every detected agent (Claude Code, Codex CLI,
Cursor, Gemini CLI) and copies the kb skill.

Arguments:
  server-url        http://host:8765 or http://host:8765/mcp (normalized to /mcp)
  token             bearer token (optional; omit for a server without auth)

Options:
  --machine NAME    value of the X-KB-Machine header (default: hostname -s)
  --token-env VAR   write references to environment variable VAR instead of the
                    plaintext token (you must export VAR for the agent)
  --skill-dir DIR   skill source (default: <script dir>/../skill/kb)
  --force           replace/remove an existing skill dir even if this script
                    did not install it (default: skip it with a warning)
  --uninstall       remove the server entry and the skill from detected agents
  -h, --help        show this help
USAGE
}

die_usage() {
  echo "error: $1" >&2
  echo "Run with --help for usage." >&2
  exit 2
}

URL_ARG=""
TOKEN=""
MACHINE=""
TOKEN_ENV=""
SKILL_DIR="$SCRIPT_DIR/../skill/kb"
UNINSTALL=0
FORCE=0
POSITIONAL=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --uninstall) UNINSTALL=1; shift ;;
    --force) FORCE=1; shift ;;
    --machine|--token-env|--skill-dir)
      [ $# -ge 2 ] || die_usage "$1 needs a value"
      case "$1" in
        --machine) MACHINE="$2" ;;
        --token-env) TOKEN_ENV="$2" ;;
        --skill-dir) SKILL_DIR="$2" ;;
      esac
      shift 2 ;;
    --machine=*) MACHINE="${1#*=}"; shift ;;
    --token-env=*) TOKEN_ENV="${1#*=}"; shift ;;
    --skill-dir=*) SKILL_DIR="${1#*=}"; shift ;;
    -*) die_usage "unknown option: $1" ;;
    *)
      POSITIONAL=$((POSITIONAL + 1))
      case "$POSITIONAL" in
        1) URL_ARG="$1" ;;
        2) TOKEN="$1" ;;
        *) die_usage "too many arguments" ;;
      esac
      shift ;;
  esac
done

URL=""
if [ "$UNINSTALL" -eq 0 ]; then
  [ -n "$URL_ARG" ] || die_usage "server-url is required"
  case "$URL_ARG" in
    http://*|https://*) ;;
    *) die_usage "server-url must start with http:// or https://" ;;
  esac
  URL="$URL_ARG"
  while [ "${URL%/}" != "$URL" ]; do URL="${URL%/}"; done
  case "$URL" in
    */mcp) ;;
    *) URL="$URL/mcp" ;;
  esac
  if [ -n "$TOKEN_ENV" ]; then
    case "$TOKEN_ENV" in
      [A-Za-z_]*) ;;
      *) die_usage "--token-env must be a valid variable name" ;;
    esac
    case "$TOKEN_ENV" in
      *[!A-Za-z0-9_]*) die_usage "--token-env must be a valid variable name" ;;
    esac
  fi
  if [ -z "$MACHINE" ]; then
    MACHINE="$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo unknown)"
    [ -n "$MACHINE" ] || MACHINE="unknown"
  fi
fi

# Authorization header value ("" when no token is configured).
AUTH_VALUE=""
if [ -n "$TOKEN_ENV" ]; then
  AUTH_VALUE="Bearer \${$TOKEN_ENV}"
elif [ -n "$TOKEN" ]; then
  AUTH_VALUE="Bearer $TOKEN"
fi

CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
CODEX_CFG="$CODEX_DIR/config.toml"
CURSOR_DIR="$HOME/.cursor"
CURSOR_CFG="$CURSOR_DIR/mcp.json"
GEMINI_DIR="$HOME/.gemini"
GEMINI_CFG="$GEMINI_DIR/settings.json"
CLAUDE_SKILL="$HOME/.claude/skills/kb"
AGENTS_SKILL="$HOME/.agents/skills/kb"

have() { command -v "$1" >/dev/null 2>&1; }
say() { printf '%s\n' "$*"; }

need_jq() {
  if ! have jq; then
    say "  $1: FAILED - jq is required but not installed (install jq and re-run)"
    return 1
  fi
}

backup() {
  [ -f "$1" ] && cp "$1" "$1.kb-mcp.bak" && chmod 600 "$1.kb-mcp.bak"
  return 0
}

# Replace $1 with the content of temp file $2, mode 600.
commit_file() {
  chmod 600 "$2" && mv "$2" "$1"
}

new_tmp() {
  mkdir -p "$(dirname "$1")"
  (umask 077; mktemp "$1.kb-mcp.XXXXXX")
}

toml_esc() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

# Print the file $1 without the [mcp_servers.kb] table and its subtables.
# Everything else is copied unchanged; blank lines directly before the removed
# table are dropped so repeated runs do not accumulate blank lines.
strip_codex_table() {
  awk '
    function flush() { if (nb > 0) { printf "%s", buf; buf = ""; nb = 0 } }
    {
      line = $0
      if (line ~ /^[ \t]*\[/) {
        h = line
        sub(/^[ \t]*\[+[ \t]*/, "", h)
        sub(/[ \t]*\]+.*$/, "", h)
        gsub(/"/, "", h)
        if (h == "mcp_servers.kb" || index(h, "mcp_servers.kb.") == 1) {
          buf = ""; nb = 0; skip = 1; next
        }
        skip = 0
        flush()
        print line
        next
      }
      if (line ~ /^[ \t]*$/) { buf = buf line "\n"; nb++; next }
      if (skip) { buf = ""; nb = 0; next }
      flush()
      print line
    }
    END { if (!skip) flush() }
  ' "$1"
}

# ---------------------------------------------------------------- Claude Code
install_claude() {
  local out
  claude mcp remove "$SERVER_NAME" --scope user >/dev/null 2>&1 || true
  if [ -n "$AUTH_VALUE" ]; then
    out=$(claude mcp add --transport http --scope user "$SERVER_NAME" "$URL" \
      --header "Authorization: $AUTH_VALUE" --header "X-KB-Machine: $MACHINE" 2>&1 >/dev/null) || {
      say "  claude: FAILED - 'claude mcp add' returned an error: $out"; return 1; }
  else
    out=$(claude mcp add --transport http --scope user "$SERVER_NAME" "$URL" \
      --header "X-KB-Machine: $MACHINE" 2>&1 >/dev/null) || {
      say "  claude: FAILED - 'claude mcp add' returned an error: $out"; return 1; }
  fi
  say "  claude: registered '$SERVER_NAME' (user scope)"
}

uninstall_claude() {
  local out
  claude mcp remove "$SERVER_NAME" --scope user >/dev/null 2>&1 || true
  say "  claude: removed '$SERVER_NAME' (user scope)"
}

# ------------------------------------------------------------------ Codex CLI
install_codex() {
  local tmp url_e mach_e auth_e
  mkdir -p "$CODEX_DIR" || { say "  codex: FAILED - cannot create $CODEX_DIR"; return 1; }
  tmp="$(new_tmp "$CODEX_CFG")" || { say "  codex: FAILED - cannot write $CODEX_DIR"; return 1; }
  if [ -f "$CODEX_CFG" ]; then
    strip_codex_table "$CODEX_CFG" > "$tmp" || { rm -f "$tmp"; say "  codex: FAILED - cannot edit $CODEX_CFG"; return 1; }
  fi
  url_e="$(toml_esc "$URL")"
  mach_e="$(toml_esc "$MACHINE")"
  {
    [ -s "$tmp" ] && printf '\n'
    printf '[mcp_servers.%s]\n' "$SERVER_NAME"
    printf 'url = "%s"\n' "$url_e"
    if [ -n "$TOKEN_ENV" ]; then
      printf 'bearer_token_env_var = "%s"\n' "$TOKEN_ENV"
      printf 'http_headers = { "X-KB-Machine" = "%s" }\n' "$mach_e"
    elif [ -n "$TOKEN" ]; then
      auth_e="$(toml_esc "$AUTH_VALUE")"
      printf 'http_headers = { "Authorization" = "%s", "X-KB-Machine" = "%s" }\n' "$auth_e" "$mach_e"
    else
      printf 'http_headers = { "X-KB-Machine" = "%s" }\n' "$mach_e"
    fi
  } >> "$tmp"
  backup "$CODEX_CFG"
  commit_file "$CODEX_CFG" "$tmp" || { rm -f "$tmp"; say "  codex: FAILED - cannot write $CODEX_CFG"; return 1; }
  say "  codex: wrote [mcp_servers.$SERVER_NAME] to $CODEX_CFG (mode 600)"
}

uninstall_codex() {
  local tmp
  if [ ! -f "$CODEX_CFG" ]; then
    say "  codex: nothing to remove ($CODEX_CFG missing)"
    return 0
  fi
  tmp="$(new_tmp "$CODEX_CFG")" || { say "  codex: FAILED - cannot write $CODEX_DIR"; return 1; }
  strip_codex_table "$CODEX_CFG" > "$tmp" || { rm -f "$tmp"; say "  codex: FAILED - cannot edit $CODEX_CFG"; return 1; }
  backup "$CODEX_CFG"
  commit_file "$CODEX_CFG" "$tmp" || { rm -f "$tmp"; say "  codex: FAILED - cannot write $CODEX_CFG"; return 1; }
  say "  codex: removed [mcp_servers.$SERVER_NAME] from $CODEX_CFG"
}

# --------------------------------------------------------------------- Cursor
install_cursor() {
  local tmp
  need_jq cursor || return 1
  mkdir -p "$CURSOR_DIR" || { say "  cursor: FAILED - cannot create $CURSOR_DIR"; return 1; }
  if [ ! -f "$CURSOR_CFG" ]; then
    printf '{"mcpServers":{}}\n' > "$CURSOR_CFG" || { say "  cursor: FAILED - cannot write $CURSOR_CFG"; return 1; }
    chmod 600 "$CURSOR_CFG"
  fi
  tmp="$(new_tmp "$CURSOR_CFG")" || { say "  cursor: FAILED - cannot write $CURSOR_DIR"; return 1; }
  local cursor_auth="$AUTH_VALUE"
  [ -n "$TOKEN_ENV" ] && cursor_auth="Bearer \${env:$TOKEN_ENV}"
  if ! jq --arg u "$URL" --arg a "$cursor_auth" --arg m "$MACHINE" \
    '.mcpServers = ((.mcpServers // {}) + {kb: {url: $u, headers: ((if $a == "" then {} else {Authorization: $a} end) + {"X-KB-Machine": $m})}})' \
    "$CURSOR_CFG" > "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    say "  cursor: FAILED - $CURSOR_CFG is not valid JSON (left unchanged)"
    return 1
  fi
  backup "$CURSOR_CFG"
  commit_file "$CURSOR_CFG" "$tmp" || { rm -f "$tmp"; say "  cursor: FAILED - cannot write $CURSOR_CFG"; return 1; }
  say "  cursor: wrote mcpServers.$SERVER_NAME to $CURSOR_CFG (mode 600)"
}

uninstall_cursor() {
  local tmp
  if [ ! -f "$CURSOR_CFG" ]; then
    say "  cursor: nothing to remove ($CURSOR_CFG missing)"
    return 0
  fi
  need_jq cursor || return 1
  tmp="$(new_tmp "$CURSOR_CFG")" || { say "  cursor: FAILED - cannot write $CURSOR_DIR"; return 1; }
  if ! jq 'del(.mcpServers.kb)' "$CURSOR_CFG" > "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    say "  cursor: FAILED - $CURSOR_CFG is not valid JSON (left unchanged)"
    return 1
  fi
  backup "$CURSOR_CFG"
  commit_file "$CURSOR_CFG" "$tmp" || { rm -f "$tmp"; say "  cursor: FAILED - cannot write $CURSOR_CFG"; return 1; }
  say "  cursor: removed mcpServers.$SERVER_NAME from $CURSOR_CFG"
}

# ---------------------------------------------------------------- Gemini CLI
gemini_edit_json() { # $1 = jq filter; remaining args passed to jq
  local filter="$1" tmp
  shift
  need_jq gemini || return 1
  if [ ! -f "$GEMINI_CFG" ]; then
    mkdir -p "$GEMINI_DIR" && printf '{}\n' > "$GEMINI_CFG" && chmod 600 "$GEMINI_CFG" || {
      say "  gemini: FAILED - cannot write $GEMINI_CFG"; return 1; }
  fi
  tmp="$(new_tmp "$GEMINI_CFG")" || { say "  gemini: FAILED - cannot write $GEMINI_DIR"; return 1; }
  if ! jq "$@" "$filter" "$GEMINI_CFG" > "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    return 2
  fi
  backup "$GEMINI_CFG"
  commit_file "$GEMINI_CFG" "$tmp" || { rm -f "$tmp"; say "  gemini: FAILED - cannot write $GEMINI_CFG"; return 1; }
}

gemini_manual() {
  say "  gemini: $GEMINI_CFG is not plain JSON (comments?); add this entry to \"mcpServers\" by hand:"
  say "    \"$SERVER_NAME\": {\"httpUrl\": \"$URL\", \"headers\": {${1}\"X-KB-Machine\": \"$MACHINE\"}}"
}

install_gemini() {
  local rc=0 hdr=""
  if [ -n "$TOKEN_ENV" ] || ! have gemini; then
    # Env references must not go through the CLI (it writes resolved values back).
    local auth="$AUTH_VALUE"
    gemini_edit_json '.mcpServers = ((.mcpServers // {}) + {kb: {httpUrl: $u, headers: ((if $a == "" then {} else {Authorization: $a} end) + {"X-KB-Machine": $m})}})' \
      --arg u "$URL" --arg a "$auth" --arg m "$MACHINE" || rc=$?
    case "$rc" in
      0) say "  gemini: wrote mcpServers.$SERVER_NAME to $GEMINI_CFG (mode 600)"; return 0 ;;
      2)
        [ -n "$auth" ] && hdr="\"Authorization\": \"$auth\", "
        gemini_manual "$hdr"
        say "  gemini: skipped (manual step needed)"
        return 0 ;;
      *) return 1 ;;
    esac
  fi
  local out
  gemini mcp remove --scope user "$SERVER_NAME" >/dev/null 2>&1 || true
  if [ -n "$AUTH_VALUE" ]; then
    out=$(gemini mcp add --scope user --transport http "$SERVER_NAME" "$URL" \
      -H "Authorization: $AUTH_VALUE" -H "X-KB-Machine: $MACHINE" 2>&1 >/dev/null) || {
      say "  gemini: FAILED - 'gemini mcp add' returned an error: $out"; return 1; }
  else
    out=$(gemini mcp add --scope user --transport http "$SERVER_NAME" "$URL" \
      -H "X-KB-Machine: $MACHINE" 2>&1 >/dev/null) || {
      say "  gemini: FAILED - 'gemini mcp add' returned an error: $out"; return 1; }
  fi
  say "  gemini: registered '$SERVER_NAME' (user scope)"
}

uninstall_gemini() {
  local rc=0
  if have gemini; then
    gemini mcp remove --scope user "$SERVER_NAME" >/dev/null 2>&1 || true
    say "  gemini: removed '$SERVER_NAME' (user scope)"
    return 0
  fi
  if [ ! -f "$GEMINI_CFG" ]; then
    say "  gemini: nothing to remove ($GEMINI_CFG missing)"
    return 0
  fi
  gemini_edit_json 'del(.mcpServers.kb)' || rc=$?
  case "$rc" in
    0) say "  gemini: removed mcpServers.$SERVER_NAME from $GEMINI_CFG" ;;
    2) say "  gemini: $GEMINI_CFG is not plain JSON; remove mcpServers.$SERVER_NAME by hand"; return 0 ;;
    *) return 1 ;;
  esac
}

# --------------------------------------------------------------------- skills
SKILL_MARKER=".kb-mcp-installed"

# 0 if $1 may be replaced/removed: absent, ours (has marker), or --force.
skill_dir_ours() {
  [ ! -e "$1" ] || [ -f "$1/$SKILL_MARKER" ] || [ "$FORCE" -eq 1 ]
}

install_skill() { # $1 = target dir
  rm -rf "$1" && mkdir -p "$1" && cp -R "$SKILL_DIR/." "$1/" && : > "$1/$SKILL_MARKER"
}

install_one_skill() { # $1 = target dir
  if ! skill_dir_ours "$1"; then
    say "  skill: WARNING - $1 exists and was not installed by this script; skipped (use --force to replace)"
  elif install_skill "$1"; then say "  skill: copied to $1"
  else say "  skill: FAILED - could not copy to $1"; fi
}

install_skills() {
  local want_claude=$1 want_agents=$2
  if [ ! -d "$SKILL_DIR" ]; then
    say "  skill: skipped - skill source not found at $SKILL_DIR"
    return 0
  fi
  if [ "$want_claude" -eq 1 ]; then install_one_skill "$CLAUDE_SKILL"; fi
  if [ "$want_agents" -eq 1 ]; then install_one_skill "$AGENTS_SKILL"; fi
}

uninstall_skills() {
  local d
  for d in "$CLAUDE_SKILL" "$AGENTS_SKILL"; do
    if [ ! -e "$d" ]; then continue
    elif skill_dir_ours "$d"; then rm -rf "$d"; say "  skill: removed $d"
    else say "  skill: WARNING - $d was not installed by this script; left in place (use --force to remove)"; fi
  done
}

# ------------------------------------------------------------------- security
url_host() {
  local h="${URL#*://}"
  h="${h%%/*}"
  h="${h##*@}"
  case "$h" in
    \[*) h="${h%%]*}"; h="${h#[}" ;;
    *) h="${h%%:*}" ;;
  esac
  printf '%s' "$h"
}

security_reminder() {
  case "$URL" in
    http://*) ;;
    *) return 0 ;;
  esac
  case "$(url_host)" in
    localhost|127.*|::1) return 0 ;;
  esac
  say ""
  say "SECURITY: $URL is plain http:// on a non-loopback host; the token and all"
  say "content travel unencrypted. Reach the server over Tailscale/WireGuard or"
  say "behind a TLS reverse proxy, and do not expose it on untrusted networks."
}

# ------------------------------------------------------------------- main
D_CLAUDE=0; D_CODEX=0; D_CURSOR=0; D_GEMINI=0
have claude && D_CLAUDE=1
{ have codex || [ -d "$CODEX_DIR" ]; } && D_CODEX=1
{ [ -d "$CURSOR_DIR" ] || have cursor || have cursor-agent || [ -d /Applications/Cursor.app ]; } && D_CURSOR=1
{ have gemini || [ -d "$GEMINI_DIR" ]; } && D_GEMINI=1

DETECTED=$((D_CLAUDE + D_CODEX + D_CURSOR + D_GEMINI))
OK=0; FAILED=0

run_client() { # $1 = name; $2 = function
  if "$2"; then OK=$((OK + 1)); else FAILED=$((FAILED + 1)); fi
}

if [ "$UNINSTALL" -eq 1 ]; then
  say "Uninstalling kb from detected agents:"
  [ "$D_CLAUDE" -eq 1 ] && run_client claude uninstall_claude
  [ "$D_CODEX" -eq 1 ] && run_client codex uninstall_codex
  [ "$D_CURSOR" -eq 1 ] && run_client cursor uninstall_cursor
  [ "$D_GEMINI" -eq 1 ] && run_client gemini uninstall_gemini
  [ "$D_CLAUDE" -eq 0 ] && say "  claude: skipped (not detected)"
  [ "$D_CODEX" -eq 0 ] && say "  codex: skipped (not detected)"
  [ "$D_CURSOR" -eq 0 ] && say "  cursor: skipped (not detected)"
  [ "$D_GEMINI" -eq 0 ] && say "  gemini: skipped (not detected)"
  uninstall_skills
  say "Summary: $OK reverted, $FAILED failed, $((4 - DETECTED)) not detected."
else
  say "Installing kb ($URL, machine '$MACHINE') into detected agents:"
  [ "$D_CLAUDE" -eq 1 ] && run_client claude install_claude
  [ "$D_CODEX" -eq 1 ] && run_client codex install_codex
  [ "$D_CURSOR" -eq 1 ] && run_client cursor install_cursor
  [ "$D_GEMINI" -eq 1 ] && run_client gemini install_gemini
  [ "$D_CLAUDE" -eq 0 ] && say "  claude: skipped (not detected)"
  [ "$D_CODEX" -eq 0 ] && say "  codex: skipped (not detected)"
  [ "$D_CURSOR" -eq 0 ] && say "  cursor: skipped (not detected)"
  [ "$D_GEMINI" -eq 0 ] && say "  gemini: skipped (not detected)"
  if [ "$DETECTED" -eq 0 ]; then
    say "No supported agent detected (claude, codex, cursor, gemini); nothing to install."
  else
    WANT_AGENTS=0
    [ $((D_CODEX + D_CURSOR + D_GEMINI)) -gt 0 ] && WANT_AGENTS=1
    install_skills "$D_CLAUDE" "$WANT_AGENTS"
  fi
  say "Summary: $OK configured, $FAILED failed, $((4 - DETECTED)) not detected."
  if [ -z "$TOKEN" ] && [ -z "$TOKEN_ENV" ]; then
    say "No token given: no Authorization header was written."
  fi
  if [ -n "$TOKEN_ENV" ]; then
    [ -n "$TOKEN" ] && say "Note: the token argument was ignored because --token-env is set."
    say "Export $TOKEN_ENV=<token> in the environment of every agent (GUI apps such as Cursor"
    say "launched from the Dock/menu do not see shell rc exports)."
  elif [ -n "$TOKEN" ]; then
    say "Note: the token is stored in plaintext in the client configs (files written by this"
    say "script are chmod 600). Use --token-env VAR to store a reference instead."
  fi
  security_reminder
fi

if [ "$DETECTED" -gt 0 ] && [ "$FAILED" -eq "$DETECTED" ]; then
  exit 1
fi
exit 0
