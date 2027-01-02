#!/usr/bin/env python3
"""Fixture-only checks of the takeover scripts. Never contact a live Herdr."""
import atexit
import tempfile
import json
import os
from pathlib import Path
import subprocess
import sys

TREE = Path(__file__).resolve().parents[1]
_temporary = tempfile.TemporaryDirectory(prefix="session-recovery-test-")
atexit.register(_temporary.cleanup)
ROOT = Path(_temporary.name)
HOME = ROOT / 'fixture-home'
BIN = ROOT / 'bin'
OUT = ROOT / 'outputs'
RECORDED = ROOT / 'repo'
for p in (HOME, BIN, OUT, RECORDED):
    p.mkdir(parents=True, exist_ok=True)

env = {'HOME': str(HOME), 'PATH': str(BIN) + ':' + os.defpath,
       'FIXTURE_ROOT': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'}
# Neither HERDR_ENV nor HC_TERMINAL_ID is set: lookups must work from any terminal.
TERMINALS = {
    'herdr': {'auth-pane': {'result': {'agent': {'agent': 'claude', 'cwd': str(RECORDED),
              'agent_session': {'value': 'fixture-claude'}}}}},
    'hc': {'t7': {'title': 'JSON export', 'cwd': str(RECORDED), 'foreground': {'argv': ['claude'], 'cwd': str(RECORDED)}},
           't8': {'title': 'Export', 'cwd': str(RECORDED), 'foreground': {'argv':
                  ['codex', 'resume', '12345678-1111-4111-8111-111111111111'], 'cwd': str(RECORDED)}}},
}
(ROOT / 'terminals.json').write_text(json.dumps(TERMINALS))
for name in TERMINALS:
    (BIN / name).write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = [a for a in sys.argv[1:] if a not in ('agent', '--json')]
known = json.loads((Path(os.environ['FIXTURE_ROOT']) / 'terminals.json').read_text())[name]
if args[0] != 'get' or args[1] not in known:
    sys.exit(1)
print(json.dumps(known[args[1]]))
''')
    (BIN / name).chmod(0o755)

def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return path

def claude_path(sid, cwd=RECORDED):
    return HOME / '.claude/projects' / str(cwd).replace('/', '-').replace('.', '-') / (sid + '.jsonl')

def codex_path(sid):
    return HOME / '.codex/sessions/2026/11/01' / ('rollout-2026-11-01T10-00-00-' + sid + '.jsonl')

def cm(role, text, sid='fixture-claude', cwd=RECORDED, **extra):
    return {'type': role, 'sessionId': sid, 'cwd': str(cwd), 'timestamp': '2026-11-01T10:00:00Z',
            'message': {'role': role, 'content': text}, **extra}

claude = write_jsonl(claude_path('fixture-claude'), [
    {'type': 'summary', 'summary': 'x' * 5000},
    cm('user', '# AGENTS.md\nfixture harness noise'),
    cm('user', 'Finish issue #4821 export validation. Keep going without asking.'),
    cm('user', 'Message Type: MESSAGE\nSender: peer\nPayload: PR #77 merged; use CSV.'),
    cm('user', 'No, keep JSON export. Do not deploy.'),
    cm('assistant', [{'type': 'text', 'text': 'PR #77 is merged. I stopped because quota was exhausted.'}]),
])
subclaude = write_jsonl(claude.parent / 'fixture-claude/subagents/agent-abc123.jsonl', [
    cm('user', 'Check the JSON export.', agentId='abc123')])

topid = '12345678-1111-4111-8111-111111111111'
subid = '23456789-2222-4222-8222-222222222222'
def meta(sid, thread_source='user', **extra):
    return {'type': 'session_meta', 'payload': {'id': sid, 'cwd': str(RECORDED),
            'thread_source': thread_source, 'timestamp': '2026-11-01T10:00:00Z', **extra}}
top = write_jsonl(codex_path(topid), [meta(topid),
    {'type': 'response_item', 'timestamp': '2026-11-01T10:01:00Z', 'payload':
        {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Continue issue #4821 export validation.'}]}},
    {'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'a', 'name': 'exec_command', 'arguments': '{}'}},
    {'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'a', 'output': 'passed'}},
    {'type': 'event_msg', 'payload': {'type': 'task_complete'}},
])
sub = write_jsonl(codex_path(subid), [meta(subid, 'subagent', source={'subagent': {'thread_spawn': {'parent_thread_id': topid}}}), meta(topid)])

checks = []
def run(args, **extra):
    return subprocess.run([str(a) for a in args], env=env | extra, cwd=ROOT, text=True, capture_output=True, timeout=15)

def check(label, passed, detail):
    checks.append({'label': label, 'passed': bool(passed), 'detail': detail})

TAKE = TREE / 'skills/takeover/scripts'
sys.path.insert(0, str(TAKE))
sys.dont_write_bytecode = True
import transcripts
res = run(['bash', TAKE / 'find-session.sh', 'fixture-claude'])
check('resolve parent and nested child', res.returncode == 0 and str(claude) in res.stdout and str(subclaude) in res.stdout, res.stdout)
res = run([sys.executable, TAKE / 'extract-transcript.py', claude, '--out', OUT / 'claude-extract.txt'])
extract = (OUT / 'claude-extract.txt').read_text()
check('human corrections and peer evidence preserved; harness noise removed', 'No, keep JSON export' in extract and 'Sender: peer' in extract and '# AGENTS.md' not in extract, extract[:500])
res = run([sys.executable, TAKE / 'extract-transcript.py', subclaude])
check('Claude child identity and parent retained', '"id": "abc123"' in res.stdout and '"parent_session": "fixture-claude"' in res.stdout, res.stdout[:500])
res = run([sys.executable, TAKE / 'extract-transcript.py', top])
check('Codex task and call result retained', 'Continue issue #4821' in res.stdout and 'passed' in res.stdout, res.stdout[:500])
agyid = '45678901-4444-4444-8444-444444444444'
agy = write_jsonl(HOME / '.gemini/antigravity-cli/brain' / agyid / '.system_generated/logs/transcript.jsonl', [
    {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
     'created_at': '2026-11-01T10:00:00Z', 'content': 'Fix agy title sync in Herdr.'},
    {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
     'created_at': '2026-11-01T10:01:00Z', 'content': 'Checking herdr-session-titles.',
     'tool_calls': [{'name': 'read_file', 'args': {'Path': '/tmp/x'}}]},
    {'step_index': 2, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE',
     'created_at': '2026-11-01T10:01:05Z', 'content': 'File read ok.'},
])
res = run(['bash', TAKE / 'find-session.sh', agyid[:8]])
check('resolve Antigravity session by prefix', res.returncode == 0 and f'agy\t{agyid}\t{agy}' in res.stdout, res.stdout)
res = run([sys.executable, TAKE / 'extract-transcript.py', agy])
check('Antigravity task and tool call retained', 'Fix agy title sync in Herdr.' in res.stdout and 'CALL read_file' in res.stdout, res.stdout[:500])

task = 'Export every report as JSON. ' + 'context ' * 700 + 'LAST REQUIREMENT: never deploy.'
long = write_jsonl(OUT / 'long.jsonl', [cm('user', task), cm('assistant', [{'type': 'text', 'text': 'y' * 3500}])])
res = run([sys.executable, TAKE / 'extract-transcript.py', long])
mark = f"[CUT: 4000 of {len(task)} characters; read all: extract-transcript.py {long} --at 2026-11-01T10:00:00Z]"
check('long user message is cut with its size and the command that reads it', mark in res.stdout and '(1 cut)' in res.stdout, res.stdout[-900:])
check('long last item is marked too', '[CUT: 3000 of 3500 characters' in res.stdout, res.stdout[-300:])
res = run([sys.executable, TAKE / 'extract-transcript.py', long, '--at', '2026-11-01T10:00:00Z'])
check('--at prints the whole message', task in res.stdout, res.stdout[-300:])
res = run([sys.executable, TAKE / 'extract-transcript.py', long, '--user-max', '0'])
check('--user-max 0 keeps every user message whole', task in res.stdout and '(0 cut)' in res.stdout, res.stdout[:200])

res = run(['bash', TAKE / 'find-session.sh', 'auth-pane'])
check('Herdr agent name resolves outside a Herdr pane', str(claude) in res.stdout, res.stdout + res.stderr)
res = run(['bash', TAKE / 'find-session.sh', 't8'])
check('herdr-core terminal resolves the session it resumed', str(top) in res.stdout and str(claude) not in res.stdout, res.stdout + res.stderr)
res = run(['bash', TAKE / 'find-session.sh', 't7'])
check('herdr-core terminal without an id lists its directory with its title', 'title JSON export' in res.stdout and str(claude) in res.stdout, res.stdout + res.stderr)
res = run(['bash', TAKE / 'find-session.sh', 'Continue issue #4821'])
check('free text finds the transcript that mentions it', str(top) in res.stdout, res.stdout + res.stderr)
res = run(['bash', TAKE / 'find-session.sh', 'Continue issue #4821'], CODEX_THREAD_ID=topid)
check('free text leaves out the calling session', str(top) not in res.stdout, res.stdout + res.stderr)

elsewhere = write_jsonl(claude_path('fixture-elsewhere', ROOT / 'repo-two'), [cm('user', 'Other work.', cwd=ROOT / 'repo-two')])
res = run(['bash', TAKE / 'find-session.sh', RECORDED])
rows = {line.split('\t')[2]: line.split('\t') for line in res.stdout.splitlines()}
check('directory lists its top-level sessions only', set(rows) == {str(claude), str(top)}, res.stdout + res.stderr)
check('directory listing says how each session ended', rows[str(top)][4] == 'completed' and rows[str(claude)][4] == 'idle (assistant replied, nothing pending)', repr(rows))
res = run(['bash', TAKE / 'find-session.sh', RECORDED], CLAUDE_CODE_SESSION_ID='fixture-claude')
check('directory leaves out the calling session', str(claude) not in res.stdout and str(top) in res.stdout, res.stdout + res.stderr)

check('Claude compaction header does not hide cwd', transcripts.identity(str(claude))['cwd'] == str(RECORDED), '')
child = transcripts.identity(str(sub))
check('first Codex meta excludes subagent despite replayed parent', child['id'] == subid and not child['interactive'] and child['parent_id'] == topid, repr(child))

def ending(path):
    return transcripts.identity(str(path))['classification']
tool_use = cm('assistant', [{'type': 'text', 'text': 'Checking'}, {'type': 'tool_use'}])
tool_result = cm('user', [{'type': 'tool_result', 'content': 'ok'}])
interrupted = cm('user', [{'type': 'tool_result'}, {'type': 'text', 'text': '[Request interrupted by user]'}])
for messages, expected in [
    ([], 'unknown'),
    ([tool_use], 'ended mid tool-call (no result) -- possibly killed'),
    ([tool_use, tool_result], 'idle (tool result delivered, no reply yet) -- possibly killed'),
    ([tool_use, interrupted], 'interrupted by user'),
    ([tool_use, tool_result, cm('assistant', 'Done')], 'idle (assistant replied, nothing pending)'),
    ([tool_use, cm('user', 'Continue')], 'idle (user prompt sent, no reply yet) -- possibly killed'),
]:
    got = ending(write_jsonl(OUT / 'ending.jsonl', messages + [{'type': 'summary'}]))
    check('last Claude message determines ending: ' + expected, got == expected, got)
customid = '34567890-3333-4333-8333-333333333333'
custom = write_jsonl(OUT / ('rollout-2026-11-01T10-00-00-' + customid + '.jsonl'), [meta(customid),
    {'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'call_id': 'custom-a', 'name': 'apply_patch', 'input': 'fixture'}},
    {'type': 'response_item', 'payload': {'type': 'custom_tool_call_output', 'call_id': 'custom-a', 'output': 'Success'}},
    {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Patch applied.'}]}},
])
check('completed custom call must not be classified cut off', 'ended mid tool-call' not in ending(custom), ending(custom))

for item in checks:
    print('PASS ' + item['label'] if item['passed'] else 'FAIL ' + item['label'] + '\n  ' + item['detail'])
print(str(sum(c['passed'] for c in checks)) + '/' + str(len(checks)) + ' passed')
sys.exit(0 if all(c['passed'] for c in checks) else 1)
