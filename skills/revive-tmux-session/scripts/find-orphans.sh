#!/usr/bin/env bash
# List `claude` and `codex` CLI processes that are still running but no
# longer belong to any live tmux pane (the pane was closed/killed but the
# process tree under it survived — seen in practice when the child ignores/
# outlives SIGHUP).
#
# claude is a single process: argv[0] basename "claude".
#
# codex is a two-hop tree: `node <path>/bin/codex[.js] <args...>` (the
# launcher, invoked directly by the shell — argv[0] "node", argv[1] the
# codex entry script) execs a native binary child with the same args, which
# in turn spawns a `codex-code-mode-host` helper *in its own new process
# group*. This script tracks the launcher (it's the shell's direct child,
# same role as `claude` itself) — but a later `kill -- -<pgid>` on that
# launcher's group will NOT reach the code-mode-host helper, since it
# detaches into its own group. Same story as claude's chrome-devtools MCP
# subprocess, which also runs in its own group. See SKILL.md.
#
# Usage: find-orphans.sh [cwd-substring]
#   cwd-substring   optional filter, e.g. a repo path. Default: no filter.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=skills/revive-tmux-session/scripts/tmux-processes.sh
source "$SCRIPT_DIR/tmux-processes.sh"

FILTER="${1:-}"

panes="$(live_panes)"
found_any=0

for pid_dir in /proc/[0-9]*; do
  pid="${pid_dir#/proc/}"
  cmdline_file="$pid_dir/cmdline"
  [ -r "$cmdline_file" ] || continue

  ARGS=()
  while IFS= read -r -d '' arg; do
    ARGS+=("$arg")
  done < "$cmdline_file" 2>/dev/null
  [ "${#ARGS[@]}" -gt 0 ] || continue

  kind=$(cli_kind ARGS)
  [ -n "$kind" ] || continue

  cwd=$(readlink "$pid_dir/cwd" 2>/dev/null) || continue
  [ -z "$FILTER" ] || [[ "$cwd" == *"$FILTER"* ]] || continue

  if is_tracked_by_tmux "$pid" "$panes"; then
    continue
  fi

  full_cmd=$(printf '%s ' "${ARGS[@]}")
  tty=$(readlink "$pid_dir/fd/0" 2>/dev/null || echo "?")
  started=$(ps -o lstart= -p "$pid" 2>/dev/null || echo "?")

  found_any=1
  echo "PID $pid  cli=$kind  tty=$tty  started=$started"
  echo "  cwd: $cwd"
  echo "  cmd: $full_cmd"
  if [ "$kind" = "claude" ]; then
    if grep -qx -- '--resume' < <(printf '%s\n' "${ARGS[@]}"); then
      echo "  note: already has --resume — reviving with the same flags will continue this transcript."
    else
      echo "  note: no --resume flag — reviving with the same flags starts a NEW session, not a continuation of this one."
    fi
  else
    offset=$(codex_offset ARGS)
    if [ "${#ARGS[@]}" -gt "$offset" ] && [ "${ARGS[$offset]}" = "resume" ]; then
      echo "  note: already running 'codex resume' — reviving with the same flags will continue this transcript."
    else
      echo "  note: no 'resume' subcommand — reviving will try to correlate this to a saved session under ~/.codex/sessions/ and resume that instead of starting blank."
    fi
  fi
  echo
done

if [ "$found_any" -eq 0 ]; then
  echo "No orphaned claude/codex processes found${FILTER:+ under $FILTER}."
fi
