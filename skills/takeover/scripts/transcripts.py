#!/usr/bin/env python3
"""Locate and parse coding-agent transcripts. The one parser for these stores.

Used by takeover (extract-transcript.py) and revive-tmux-session (its shell
scripts call the CLI below; infer-worktree.py imports it).

Stores:
  - Claude Code:  ~/.claude/projects/<cwd-slug>/<session-id>.jsonl
                  subagents: <project>/<parent-session>/subagents/agent-<hash>.jsonl
  - Codex CLI:    ~/.codex/sessions/YYYY/MM/DD/rollout-<local-ts>-<thread-id>.jsonl
  - Antigravity:  ~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl
  - OpenCode:     ~/.local/share/opencode/opencode.db (ses_... id)

CLI:
  transcripts.py meta [--fast] <path>... | -     one identity row per file
  transcripts.py locate <claude|codex> <session-id> [cwd]

`meta` rows are separated by ASCII Unit Separator (0x1f), NOT tab:

  path kind session_id cwd interactive mtime_epoch start_epoch parent_id classification

Callers must use `IFS=$'\\x1f' read`: tab is IFS whitespace in bash, so runs
of tabs collapse and an empty parent_id would shift classification left.
`--fast` stops each file once identity is known and leaves classification
empty; correlation scans every candidate, so that early exit matters.

Read every field from the top level of each JSON record, scanning forward.
Ad-hoc grep over these files caused every historical bug: nested payloads
carry the same key names (a wrong cwd), a large compaction `summary` record
can lead a Claude file (a fixed byte window finds no timestamp), and a
missing field under `set -o pipefail` aborts the caller. Unreadable or
partially written files are skipped silently.
"""
import datetime
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

NOISE_PREFIXES = ("<environment_context>", "# AGENTS.md", "<hindsight", "<system-reminder>",
                  "<command-message>", "<local-command")

# Claude: the first line is not reliably the session header (compaction forks
# start with a summary record), so scan forward this far in --fast mode.
CLAUDE_SCAN_LINES = 400

# Codex: the filename is the authority for the thread id; a subagent rollout's
# payload session_id can name the parent. Its timestamp is LOCAL time.
CODEX_NAME_RE = re.compile(
    r"^rollout-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-([0-9a-fA-F]{8}-[0-9a-fA-F-]+)\.jsonl$")


def clean(txt):
    return not txt.startswith(NOISE_PREFIXES)


def records(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict):
                yield o


def parse_iso(ts):
    """'2026-08-11T04:24:02.203Z' -> epoch seconds, or None."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return int(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def claude_project(cwd):
    """Claude Code's project-dir encoding: every '/' and '.' becomes '-'."""
    return Path.home() / ".claude" / "projects" / cwd.replace("/", "-").replace(".", "-")


def locate(kind, session_id, cwd=None):
    """Transcript path for a session id, or None."""
    if kind == "codex":
        found = sorted((Path.home() / ".codex" / "sessions").glob(f"*/*/*/rollout-*-{session_id}.jsonl"))
        return found[0] if found else None
    if cwd:
        path = claude_project(cwd) / f"{session_id}.jsonl"
        return path if path.is_file() else None
    found = sorted((Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"))
    return found[0] if found else None


# ---- identity and end state (revive-tmux-session) ----

def claude_identity(path, fast):
    base = os.path.basename(path)
    parent_dir = os.path.basename(os.path.dirname(path))
    is_sub = base.startswith("agent-") or parent_dir == "subagents"
    ident = {"kind": "claude", "id": base[:-len(".jsonl")], "cwd": "", "start": None,
             "timestamp": None, "interactive": not is_sub, "classification": "",
             # Subagents are keyed by the PARENT session id in the grandparent dir.
             "parent_id": os.path.basename(os.path.dirname(os.path.dirname(path)))
             if parent_dir == "subagents" else ""}
    last = None  # (role, text, has_tool_use, has_tool_result)
    for i, d in enumerate(records(path)):
        if fast and (i >= CLAUDE_SCAN_LINES or (ident["cwd"] and ident["start"] is not None)):
            break
        if not ident["cwd"] and isinstance(d.get("cwd"), str) and d["cwd"].startswith("/"):
            ident["cwd"] = d["cwd"]
        if ident["start"] is None and parse_iso(d.get("timestamp")) is not None:
            ident["timestamp"], ident["start"] = d["timestamp"], parse_iso(d["timestamp"])
        if is_sub and d.get("agentId"):
            ident["agent_id"] = d["agentId"]
        if fast or d.get("type") not in ("user", "assistant"):
            continue
        msg = d.get("message") or {}
        content = msg.get("content")
        text, has_tool_use, has_tool_result = None, False, False
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                bt = block.get("type")
                has_tool_use |= bt == "tool_use"
                has_tool_result |= bt == "tool_result"
                if bt == "text" and text is None:
                    text = block.get("text")
        last = (msg.get("role"), text, has_tool_use, has_tool_result)
    if not fast:
        ident["classification"] = "unknown"
        if last:
            role, text, has_tool_use, has_tool_result = last
            if role == "user" and text and "Request interrupted by user" in text:
                ident["classification"] = "interrupted by user"
            elif role == "assistant" and has_tool_use:
                ident["classification"] = "ended mid tool-call (no result) -- possibly killed"
            elif role == "assistant":
                ident["classification"] = "idle (assistant replied, nothing pending)"
            elif role == "user" and has_tool_result:
                ident["classification"] = "idle (tool result delivered, no reply yet) -- possibly killed"
            elif role == "user":
                ident["classification"] = "idle (user prompt sent, no reply yet) -- possibly killed"
    return ident


def codex_identity(path, fast):
    m = CODEX_NAME_RE.match(os.path.basename(path))
    if not m:
        return None
    file_ts, session_id = m.groups()
    try:
        start = int(datetime.datetime.strptime(file_ts, "%Y-%m-%dT%H-%M-%S").timestamp())
    except ValueError:
        start = None
    ident = {"kind": "codex", "id": session_id, "cwd": "", "start": start, "timestamp": None,
             "interactive": False, "parent_id": "", "classification": ""}
    last_type = last_payload_type = None
    open_calls = set()
    meta_seen = False
    for d in records(path):
        payload = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        # A subagent rollout has MORE THAN ONE session_meta: the first is its
        # own (thread_source "subagent"); a later one replays the parent's.
        if d.get("type") == "session_meta" and not meta_seen:
            meta_seen = True
            ident["cwd"] = payload.get("cwd") or ""
            ident["timestamp"] = payload.get("timestamp")
            # `originator` is NOT a discriminator: subagents report codex-tui too.
            thread_source = payload.get("thread_source")
            ident["interactive"] = thread_source == "user"
            src = payload.get("source")
            if isinstance(src, dict):
                spawn = (src.get("subagent") or {}).get("thread_spawn") or {}
                ident["parent_id"] = spawn.get("parent_thread_id") or ""
            sid = payload.get("session_id")
            if not ident["parent_id"] and isinstance(sid, str) and sid and sid != session_id:
                ident["parent_id"] = sid
            if thread_source is None:  # older rollouts predate thread_source
                ident["interactive"] = not ident["parent_id"]
            if fast:
                break
            continue
        pt = payload.get("type")
        if d.get("type") == "response_item":
            if pt in ("function_call", "local_shell_call", "custom_tool_call"):
                cid = payload.get("call_id") or payload.get("id")
                if cid:
                    open_calls.add(cid)
            elif pt in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
                open_calls.discard(payload.get("call_id"))
        last_type, last_payload_type = d.get("type"), pt
    if not fast:
        ident["classification"] = "unknown"
        if last_payload_type == "task_complete":
            ident["classification"] = "completed"
        elif open_calls:
            ident["classification"] = "ended mid tool-call (no result) -- possibly killed"
        elif last_payload_type in ("error", "stream_error"):
            ident["classification"] = "error"
        elif last_type == "response_item" and last_payload_type == "message":
            ident["classification"] = "idle (assistant message sent, turn state unclear)"
    return ident


def identity(path, fast=False):
    """Identity and end state of a Claude or Codex transcript, or None."""
    if os.path.basename(path).startswith("rollout-"):
        return codex_identity(path, fast)
    return claude_identity(path, fast)


# ---- conversation rows (takeover extract, worktree inference) ----

def load_claude(path):
    ident = claude_identity(path, fast=True)
    meta = {"id": ident["id"], "cwd": ident["cwd"], "timestamp": ident["timestamp"], "harness": "claude"}
    if not ident["interactive"]:
        meta.update(harness="claude-subagent", parent_session=ident["parent_id"],
                    id=ident.get("agent_id") or ident["id"].removeprefix("agent-"))
    rows = []
    for o in records(path):
        ts, t, m = o.get("timestamp", ""), o.get("type"), o.get("message") or {}
        c = m.get("content")
        if t == "user":
            if isinstance(c, str):
                if clean(c): rows.append((ts, "user", c))
            elif isinstance(c, list):
                for b in c:
                    if b.get("type") == "text" and clean(b.get("text", "")): rows.append((ts, "user", b["text"]))
                    elif b.get("type") == "tool_result":
                        cc = b.get("content"); s = cc if isinstance(cc, str) else json.dumps(cc)
                        rows.append((ts, "RESULT", s))
        elif t == "assistant" and isinstance(c, list):
            for b in c:
                if b.get("type") == "text": rows.append((ts, "assistant", b["text"]))
                elif b.get("type") == "tool_use": rows.append((ts, "CALL " + str(b.get("name")), json.dumps(b.get("input"))))
    return meta, rows


def load_codex(path):
    meta, rows = {}, []
    for o in records(path):
        t, p, ts = o.get("type"), o.get("payload", {}), o.get("timestamp", "")
        if t == "session_meta" and not meta:
            meta = {k: p.get(k) for k in ("id", "cwd", "timestamp")}; meta["harness"] = "codex"
        if t != "response_item": continue
        pt = p.get("type")
        if pt == "message":
            role = p.get("role")
            txt = "".join(x.get("text", "") for x in p.get("content", []) if isinstance(x, dict))
            if role == "developer" or not clean(txt): continue
            rows.append((ts, role, txt))
        elif pt in ("function_call", "custom_tool_call"):
            rows.append((ts, "CALL " + str(p.get("name")), str(p.get("arguments") or p.get("input"))))
        elif pt in ("function_call_output", "custom_tool_call_output"):
            rows.append((ts, "RESULT", str(p.get("output"))))
    return meta, rows


def iso(ms):
    return datetime.datetime.fromtimestamp(int(ms) / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(ms) % 1000:03d}Z"


def load_opencode(session_id, db=os.path.expanduser("~/.local/share/opencode/opencode.db")):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    s = con.execute("select id, directory, title, time_created from session where id=?", (session_id,)).fetchone()
    if not s: sys.exit(f"opencode session not found: {session_id}")
    meta = {"id": s[0], "cwd": s[1], "title": s[2], "timestamp": iso(s[3]), "harness": "opencode"}
    rows = []
    for mid, tc, data in con.execute("select id, time_created, data from message where session_id=? order by time_created, id", (session_id,)):
        role = json.loads(data).get("role")
        for (pd,) in con.execute("select data from part where message_id=? order by time_created, id", (mid,)):
            part = json.loads(pd); pt = part.get("type")
            ts = iso(tc)
            if pt == "text" and part.get("text"): rows.append((ts, role, part["text"]))
            elif pt == "tool":
                state = part.get("state") or {}
                rows.append((ts, "CALL " + str(part.get("tool")), json.dumps(state.get("input"))))
                result = state.get("error") or state.get("output")
                if result: rows.append((ts, "RESULT" + (" (error)" if state.get("error") else ""), str(result)))
    return meta, rows


def load_agy(path):
    sid = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(path)))))
    meta, rows = {"id": sid, "harness": "agy"}, []
    for o in records(path):
        ts, t, c = o.get("created_at", ""), o.get("type"), o.get("content", "")
        if not meta.get("timestamp") and ts: meta["timestamp"] = ts
        if t == "USER_INPUT" and c:
            rows.append((ts, "user", c))
        elif t == "PLANNER_RESPONSE":
            if c: rows.append((ts, "assistant", c))
            for tc in o.get("tool_calls") or []:
                rows.append((ts, "CALL " + str(tc.get("name")), json.dumps(tc.get("args"))))
        elif t == "GENERIC" and c:
            rows.append((ts, "RESULT", c))
    return meta, rows


def load(source):
    """(meta, rows) for a transcript path or an OpenCode ses_ id.

    rows are (timestamp, role, text); role is user, assistant, "CALL <tool>"
    or "RESULT", with harness noise dropped from user and assistant text."""
    source = str(source)
    if source.startswith("ses_"):
        return load_opencode(source)
    with open(source, encoding="utf-8", errors="replace") as fh:
        head = fh.readline()
    if '"step_index"' in head:
        return load_agy(source)
    if '"session_meta"' in head or os.path.basename(source).startswith("rollout-"):
        return load_codex(source)
    return load_claude(source)


# ---- CLI ----

def meta_rows(paths, fast):
    for path in paths:
        try:
            mtime = int(os.path.getmtime(path))
            ident = identity(path, fast)
        except Exception:
            continue
        if not ident or not ident["id"]:
            continue
        print("\x1f".join([path, ident["kind"], ident["id"], ident["cwd"],
                           "yes" if ident["interactive"] else "no", str(mtime),
                           "" if ident["start"] is None else str(ident["start"]),
                           ident["parent_id"], ident["classification"]]))


def main(argv):
    if argv[:1] == ["meta"]:
        args = [a for a in argv[1:] if a != "--fast"]
        paths = [ln.strip() for ln in sys.stdin if ln.strip()] if args == ["-"] else args
        meta_rows(paths, "--fast" in argv[1:])
        return 0
    if argv[:1] == ["locate"] and len(argv) in (3, 4):
        path = locate(argv[1], argv[2], argv[3] if len(argv) == 4 else None)
        if path:
            print(path)
        return 0 if path else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
