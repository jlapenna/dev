#!/usr/bin/env python3
"""Condense an agent transcript into what a successor needs to read.

Supports:
  - Antigravity:  ~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl
  - Claude Code:  ~/.claude/projects/<cwd-slug>/<session-id>.jsonl
  - Codex CLI:    ~/.codex/sessions/YYYY/MM/DD/rollout-*-<thread-id>.jsonl
  - OpenCode:     ~/.local/share/opencode/opencode.db (pass ses_... id)

Parsing lives in transcripts.py, shared with revive-tmux-session.

Output (stdout or --out FILE):
  META line, every user-role message (truncated), then the last N items
  (assistant text + tool calls) so the successor sees intent and the exact
  point where the predecessor stopped. Harness-injected noise (environment
  context, AGENTS.md, memory refresh banners) is dropped.

Usage:
  extract-transcript.py <transcript.jsonl|ses_id> [--out FILE] [--last 25]
                        [--user-max 600] [--item-max 3000] [--since ISO]
"""
import argparse, json, sys

from transcripts import load

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source"); ap.add_argument("--out"); ap.add_argument("--last", type=int, default=25)
    ap.add_argument("--user-max", type=int, default=600); ap.add_argument("--item-max", type=int, default=3000)
    ap.add_argument("--since", default="", help="only items with timestamp >= this ISO prefix")
    a = ap.parse_args()
    meta, rows = load(a.source)
    if a.since: rows = [r for r in rows if r[0] >= a.since]
    out = open(a.out, "w") if a.out else sys.stdout
    out.write("META " + json.dumps(meta) + "\n\n=== ALL USER MESSAGES (truncated %d) ===\n" % a.user_max)
    out.write("(Verify message provenance: user-role turns can include human instructions, peer relays, or harness content. Style and length do not identify the author.)\n")
    for ts, r, m in rows:
        if r == "user": out.write(f"{ts} {m[:a.user_max]!r}\n")
    out.write(f"\n=== LAST {a.last} ITEMS ===\n")
    for ts, r, m in rows[-a.last:]:
        out.write(f"\n## {ts} {r}\n{m[:a.item_max]}\n")
    if a.out: print(f"wrote {a.out} ({len(rows)} items, {sum(1 for r in rows if r[1]=='user')} user messages)")

if __name__ == "__main__": main()
