"""Minimal provider user-input records written by the fake terminals."""
import json
import os
from pathlib import Path
import sqlite3
import time


def opencode_session(home, parent, child=None):
    db = Path(home) / '.local/share/opencode/opencode.db'
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as con:
        if child:
            con.executescript('CREATE TABLE session_v2(id, fork_session_id); CREATE TABLE session_message(session_id, type, time_created, data);')
            con.execute('INSERT INTO session_v2 VALUES(?,?)', (child, parent))
        else:
            con.execute('CREATE TABLE session(id)')
            con.execute('INSERT INTO session VALUES(?)', (parent,))


def accept(notice):
    if not notice.startswith("You are a fork of "):
        return
    label, _, parent = notice.split()[5:8]
    parent = parent.rstrip(',')
    mode = os.getenv('TEST_DELIVERY')
    if mode == 'missing':
        return
    if mode == 'partial':
        notice = notice[:-4]
    child = parent if mode == 'parent' else 'ses_child'
    count = 2 if mode == 'duplicate' else 1
    home = Path.home()
    if label == 'OpenCode':
        db = home / '.local/share/opencode/opencode.db'
        db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db) as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='session_v2'").fetchone():
                con.execute("INSERT INTO session_message VALUES(?, 'user', ?, ?)",
                            (child, int(time.time()*1000), json.dumps(dict(text=notice))))
                return
            con.executescript('CREATE TABLE message(id, time_created, data); CREATE TABLE part(session_id, message_id, data);')
            for i in range(count):
                con.execute('INSERT INTO message VALUES(?,?,?)', (i, int(time.time()*1000), json.dumps(dict(role='user'))))
                con.execute('INSERT INTO part VALUES(?,?,?)', (child, i, json.dumps(dict(type='text', text=notice))))
        return
    if label == 'Antigravity':
        db = home / '.gemini/antigravity-cli/conversations' / (child + '.db')
        db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db) as con:
            con.executescript('CREATE TABLE steps(idx,step_type,step_payload); CREATE TABLE parent_references(data);')
            con.execute('INSERT INTO parent_references VALUES(?)', (parent.encode(),))
            for i in range(count):
                con.execute('INSERT INTO steps VALUES(?,14,?)', (i, notice.encode()*2))
        return
    message = dict(role='user', content=[dict(type='text', text=notice)])
    if label == 'Codex':
        path = home / '.codex/sessions/2026/01/01/rollout-child.jsonl'
        rows = [dict(type='session_meta', payload=dict(id=child, forked_from_id=parent)),
                dict(type='event_msg', payload=dict(type='user_message', message=notice))]
        rows += [dict(type='response_item', payload=dict(message, type='message'))]*count
    elif label == 'Claude':
        path = home / '.claude/projects/-repo' / (child + '.jsonl')
        rows = [dict(type='user', sessionId=child, message=message)]*count
    else:
        assert label == 'Pi'
        path = home / '.pi/agent/sessions/test/child.jsonl'
        rows = [dict(type='session', id=child, parentSession=os.environ['PI_SESSION_FILE'])]
        rows += [dict(type='message', message=message)]*count
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
