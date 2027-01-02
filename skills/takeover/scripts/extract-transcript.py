#!/usr/bin/env python3
"""Condense an agent transcript into what a successor needs to read.

Supports:
  - Antigravity:  ~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl
  - Claude Code:  ~/.claude/projects/<cwd-slug>/<session-id>.jsonl
  - Codex CLI:    ~/.codex/sessions/YYYY/MM/DD/rollout-*-<thread-id>.jsonl
  - OpenCode:     ~/.local/share/opencode/opencode.db (pass ses_... id)

Output (stdout or --out FILE):
  META line, every user-role message, then the last N items (assistant text +
  tool calls) so the successor sees intent and the exact point where the
  predecessor stopped. Harness-injected noise (environment context, AGENTS.md,
  memory refresh banners) is dropped. A message or item longer than its limit
  ends with a [CUT ...] marker naming the command that prints all of it.

Usage:
  extract-transcript.py <transcript.jsonl|ses_id> [--out FILE] [--last 25]
                        [--user-max 4000] [--item-max 3000] [--since ISO]
  extract-transcript.py <transcript.jsonl|ses_id> --at TIMESTAMP
"""
import argparse, json, shlex, sys

from transcripts import load

def clip(text, limit, ts, source):
    """text, or its first `limit` characters and how to read the rest (0 = no limit)."""
    if not limit or len(text) <= limit: return text, ""
    return text[:limit], f" [CUT: {limit} of {len(text)} characters; read all: extract-transcript.py {shlex.quote(source)} --at {ts}]"

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source"); ap.add_argument("--out"); ap.add_argument("--last", type=int, default=25)
    ap.add_argument("--user-max", type=int, default=4000, help="characters kept of each user message; 0 keeps all")
    ap.add_argument("--item-max", type=int, default=3000, help="characters kept of each last item; 0 keeps all")
    ap.add_argument("--since", default="", help="only items with timestamp >= this ISO prefix")
    ap.add_argument("--at", default="", help="print only the items with this exact timestamp, uncut")
    a = ap.parse_args()
    meta, rows = load(a.source)
    if a.at:
        found = [r for r in rows if r[0] == a.at]
        for ts, r, m in found: print(f"## {ts} {r}\n{m}\n")
        sys.exit(0 if found else f"no item at {a.at}")
    if a.since: rows = [r for r in rows if r[0] >= a.since]
    users = [(ts, *clip(m, a.user_max, ts, a.source)) for ts, r, m in rows if r == "user"]
    cut = sum(1 for u in users if u[2])
    out = open(a.out, "w") if a.out else sys.stdout
    out.write("META " + json.dumps(meta) + f"\n\n=== ALL {len(users)} USER MESSAGES ({cut} cut) ===\n")
    out.write("(Verify message provenance: user-role turns can include human instructions, peer relays, or harness content. Style and length do not identify the author.)\n")
    for ts, m, mark in users: out.write(f"{ts} {m!r}{mark}\n")
    out.write(f"\n=== LAST {a.last} ITEMS ===\n")
    for ts, r, m in rows[-a.last:]:
        text, mark = clip(m, a.item_max, ts, a.source)
        out.write(f"\n## {ts} {r}\n{text}{mark}\n")
    if a.out: print(f"wrote {a.out} ({len(rows)} items, {len(users)} user messages, {cut} cut)")

if __name__ == "__main__": main()
