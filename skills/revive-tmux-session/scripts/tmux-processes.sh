#!/usr/bin/env bash

# Live tmux pane PIDs across every session on the default socket, one per
# line. Empty (not an error) if no tmux server is running.
live_panes() {
  tmux list-panes -a -F '#{pane_pid}' 2>/dev/null || true
}

is_tracked_by_tmux() {
  local cur="$1" panes="$2" ppid
  while [ -n "$cur" ] && [ "$cur" != "1" ]; do
    if grep -qx "$cur" <<<"$panes"; then
      return 0
    fi
    ppid=$(awk '/^PPid:/{print $2}' "/proc/$cur/status" 2>/dev/null) || return 1
    [ -n "$ppid" ] || return 1
    cur="$ppid"
  done
  return 1
}

# Classify a NUL-split argv array (passed by name) as "claude", "codex", or
# "" (neither). codex is recognized either as the node-wrapped launcher
# (argv[0]=node, argv[1] basename codex|codex.js) or, defensively, a
# directly-invoked native binary (argv[0] basename codex, no node parent).
cli_kind() {
  local -n _args="$1"
  [ "${#_args[@]}" -ge 1 ] || { echo ""; return; }
  local a0 a1
  a0=$(basename -- "${_args[0]}")
  if [ "$a0" = "claude" ]; then
    echo "claude"
  elif [ "$a0" = "node" ] && [ "${#_args[@]}" -ge 2 ]; then
    a1=$(basename -- "${_args[1]}")
    if [[ "$a1" =~ ^codex(\.js)?$ ]]; then echo "codex"; else echo ""; fi
  elif [ "$a0" = "codex" ]; then
    echo "codex"
  else
    echo ""
  fi
}

# Index of the first "real" codex arg (past the node+scriptpath prefix, if
# any) within a NUL-split argv array passed by name.
codex_offset() {
  local -n _args="$1"
  if [ "$(basename -- "${_args[0]}")" = "node" ]; then
    echo 2
  else
    echo 1
  fi
}
