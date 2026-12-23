"""Find a submitted fork notice in local user input, without writing session state."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time


def text(content):
    if isinstance(content, str):
        return content
    return ''.join(block.get('text', '') for block in content or []
                   if isinstance(block, dict) and block.get('type') in ('text', 'input_text'))


def messages(path, kind, parent, notice):
    """Count canonical user records only. Codex also logs the same turn as an event."""
    with path.open('rb') as stream:
        if kind != 'claude':
            header = json.loads(stream.readline())
        if kind == 'codex':
            meta = header.get('payload', {})
            if header.get('type') != 'session_meta' or meta.get('forked_from_id') != parent:
                return
            sid = meta.get('id')
        elif kind == 'pi':
            if header.get('type') != 'session' or header.get('parentSession') != os.environ['PI_SESSION_FILE']:
                return
            sid = header.get('id')
        else:
            sid = path.stem
        for line in stream:
            if b'Fork reference: ' not in line:
                continue
            entry = json.loads(line)
            if kind == 'codex':
                if entry.get('type') != 'response_item':
                    continue
                message = entry.get('payload', {})
            else:
                if kind == 'claude' and (entry.get('type') != 'user' or entry.get('sessionId') != sid):
                    continue
                message = entry.get('message', {})
            if message.get('role') == 'user' and notice in text(message.get('content')):
                yield sid


def recent_files(root, pattern, since):
    for path in root.glob(pattern):
        try:
            modified = path.stat().st_mtime
            if path.suffix == '.db':
                wal = Path(str(path) + '-wal')
                if wal.exists():
                    modified = max(modified, wal.stat().st_mtime)
            if modified >= since:
                yield path
        except OSError:
            continue


def opencode_db():
    return Path(os.getenv('XDG_DATA_HOME', Path.home() / '.local/share')) / 'opencode/opencode.db'


def check_opencode(parent, child, where):
    # OpenCode 2's interactive CLI opens an arbitrary --session, creating it
    # if absent. Only the command hook can supply an already forked child.
    with sqlite3.connect(opencode_db().absolute().as_uri() + '?mode=ro', uri=True) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_v2'").fetchone():
            if not child:
                sys.exit(f'Use /fork-{where} in OpenCode to create the child first.')
            if not conn.execute('SELECT 1 FROM session_v2 WHERE id=? AND fork_session_id=?',
                                (child, parent)).fetchone():
                sys.exit('OpenCode child does not belong to the supplied parent')
        else:
            for sid in (parent, child):
                if sid and not conn.execute('SELECT 1 FROM session WHERE id=?', (sid,)).fetchone():
                    sys.exit('OpenCode session not found')


def matches(kind, parent, notice, since):
    home = Path.home()
    if kind == 'opencode':
        db = opencode_db()
        with sqlite3.connect(db.absolute().as_uri() + '?mode=ro', uri=True, timeout=1) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_message'").fetchone():
                rows = conn.execute("""
                    SELECT m.session_id FROM session_message m
                    JOIN session_v2 s ON s.id = m.session_id
                    WHERE m.type = 'user' AND m.time_created >= ?
                      AND s.fork_session_id = ? AND instr(json_extract(m.data, '$.text'), ?) > 0
                """, (since * 1000, parent, notice))
                return [row[0] for row in rows]
            rows = conn.execute("""
                SELECT p.session_id FROM part p JOIN message m ON p.message_id = m.id
                WHERE m.time_created >= ? AND json_extract(m.data, '$.role') = 'user'
                  AND json_extract(p.data, '$.type') = 'text'
                  AND instr(json_extract(p.data, '$.text'), ?) > 0
            """, (since * 1000, notice))
            return [row[0] for row in rows]
    if kind == 'agy':
        results = []
        for path in recent_files(home / '.gemini/antigravity-cli/conversations', '*.db', since):
            # A user step (14) can encode the same text in several protobuf fields.
            # Count steps, never raw occurrences or text in tool output.
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1) as conn:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='steps'").fetchone():
                    continue
                rows = conn.execute('SELECT idx FROM steps WHERE step_type=14 AND instr(step_payload, ?)',
                                    (notice.encode(),))
                for _ in rows:
                    if not conn.execute('SELECT 1 FROM parent_references WHERE instr(data, ?)',
                                        (parent.encode(),)).fetchone():
                        raise ValueError('Antigravity input lacks the expected parent reference')
                    results.append(path.stem)
        return results
    if kind == 'pi':
        root = Path(os.getenv('PI_CODING_AGENT_DIR', home / '.pi/agent'))
        roots = {Path(os.environ['PI_SESSION_FILE']).parent,
                 Path(os.getenv('PI_CODING_AGENT_SESSION_DIR', root / 'sessions'))}
        pattern = '**/*.jsonl'
    elif kind == 'codex':
        roots = {Path(os.getenv('CODEX_HOME', home / '.codex')) / 'sessions'}
        pattern = '*/*/*/rollout-*.jsonl'
    else:
        roots = {Path(os.getenv('CLAUDE_CONFIG_DIR', home / '.claude')) / 'projects'}
        pattern = '*/*.jsonl'
    paths = {p for root in roots for p in recent_files(root, pattern, since)}
    results = []
    for path in paths:
        try:
            results.extend(messages(path, kind, parent, notice))
        except (FileNotFoundError, json.JSONDecodeError):
            # Another session may be starting or appending a partial line.
            continue
    return results


def verify():
    kind, parent, expected, start = sys.argv[1:]
    if kind == 'opencode-parent':
        return check_opencode(parent, expected, start)
    notice = sys.stdin.read().rstrip('\n')
    deadline = time.monotonic() + int(os.getenv('AGENT_FORK_RECEIPT_TIMEOUT', '60'))
    reason = 'no complete user input found'
    while True:
        try:
            ids = matches(kind, parent, notice, int(start) - 1)
        except (OSError, sqlite3.Error, json.JSONDecodeError) as error:
            # The child may be creating its file or committing a transaction.
            reason = type(error).__name__
        else:
            if len(ids) > 1:
                sys.exit('duplicate fork input detected')
            if ids:
                child = ids[0]
                if not child or child == parent or (expected and child != expected):
                    sys.exit('fork input reached the wrong session')
                print(child)
                return
        if time.monotonic() >= deadline:
            sys.exit(reason)
        time.sleep(0.5)


if __name__ == '__main__':
    try:
        verify()
    except (ValueError, sqlite3.Error) as error:
        sys.exit(str(error))
