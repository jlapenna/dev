"""Verify fork targets without creating live panes, terminals or agents."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import sys
sys.dont_write_bytecode = True
from fork_records import opencode_session

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'bin/agent-fork'
PANE = {'pane_id': 'wE:p7', 'workspace_id': 'wE', 'agent': 'codex',
        'agent_session': {'agent': 'codex', 'kind': 'id', 'value': 'parent-session'}}
MOCK = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from fork_records import accept
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as f:
    f.write(json.dumps(args) + '\\n')
pane = json.loads(Path(os.environ['PANE_FIXTURE']).read_text())['result']['pane']
if args[:2] == ['agent', 'prompt']:
    accept(args[-1])
elif args[:2] == ['pane', 'get']:
    if args[2] == 'wE:pNEW':
        pane['agent_session'] = {'value': 'ses_child'}
    print(json.dumps({'result': {'pane': pane}}))
elif args[:2] == ['pane', 'read']:
    print('Forked conversation.')
    print('To go back, use: /resume parent-session')
elif args[:2] == ['agent', 'list']:
    print(json.dumps({'result': {'agents': [pane]}}))
elif args[:2] == ['tab', 'create']:
    print(json.dumps({'result': {'root_pane': {'pane_id': 'wE:pNEW'}}}))
elif args[:2] == ['pane', 'split']:
    print(json.dumps({'result': {'pane': {'pane_id': 'wE:pNEW'}}}))
elif args[:2] not in [['agent', 'start'], ['agent', 'prompt'], ['agent', 'wait'],
                      ['pane', 'close']]:
    sys.exit('Unexpected command: ' + repr(args))
'''

def run(topology, inherited, missing=False, title=None, taken=None, kind=None,
        status=None, session_ids=(), extra_env=()):
    with tempfile.TemporaryDirectory(prefix='agent-fork-fixture-') as d:
        d = Path(d)
        mock = d / 'herdr'
        mock.write_text(MOCK)
        mock.chmod(0o700)
        pane = {'result': {'pane': dict(PANE)}}
        if session_ids:
            pane['result']['pane']['agent_session']['value'] = 'ses_parent'
        if kind:
            pane['result']['pane']['agent'] = kind
            pane['result']['pane']['agent_session']['agent'] = kind
        if taken:
            pane['result']['pane']['name'] = taken
        if missing:
            pane['result']['pane'].pop('agent_session', None)
        if status:
            pane['result']['pane']['agent_status'] = status
        fixture = d / 'pane.json'
        fixture.write_text(json.dumps(pane))
        log = d / 'calls.jsonl'
        # Do not inherit exported shell functions or BASH_ENV: they can bypass
        # the mock PATH and contact the real Herdr server.
        env = dict(PATH=str(d) + ':' + os.environ['PATH'],
                   HERDR_ENV='1', HERDR_PANE_ID=inherited,
                   HERDR_WORKSPACE_ID=inherited.split(':')[0],
                   PANE_FIXTURE=str(fixture), CALL_LOG=str(log),
                   AGENT_EXIT_DELAY='0')
        env.update(HOME=str(d), PYTHONPATH=str(ROOT / 'tests'), PYTHONDONTWRITEBYTECODE='1',
                   AGENT_FORK_RECEIPT_TIMEOUT='0')
        env.update(extra_env)
        if kind == 'opencode':
            opencode_session(d, 'ses_parent' if session_ids else 'parent-session',
                             'ses_child' if session_ids else None)
        argv = ['bash', str(SCRIPT), topology] + ([title] if title is not None else [])
        argv.extend(session_ids)
        result = subprocess.run(argv, env=env,
                                input='Debug task\n', text=True, capture_output=True,
                                timeout=30)
        if topology == 'exit':
            # The waiter is detached; give it time to finish against the mock.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                done = log.exists() and log.read_text().count('\n') >= (5 if status == 'idle' else 3)
                if done:
                    break
                time.sleep(0.05)
            time.sleep(0.2)
        calls = [json.loads(s) for s in log.read_text().splitlines()] if log.exists() else []
        return result, calls

sid = PANE['agent_session']['value']
for topology, inherited in [('tab', 'wA:p15'), ('pane', 'wA:p15'), ('tab', 'wE:p7')]:
    result, calls = run(topology, inherited)
    assert result.returncode == 0, result.stderr
    creation = next(c for c in calls if c[:2] in [['tab', 'create'], ['pane', 'split']])
    option, expected = ('--workspace', 'wE') if topology == 'tab' else ('--pane', 'wE:p7')
    assert creation[creation.index(option)+1] == expected, creation
    assert '--no-focus' in creation
    start = next(c for c in calls if c[:2] == ['agent', 'start'])
    assert sid in start and '--dangerously-bypass-approvals-and-sandbox' in start
    prompt = next(c for c in calls if c[:2] == ['agent', 'prompt'])[-1]
    assert 'herdr pane wE:p7.' in prompt and 'Debug task' in prompt
    assert 'run `agent-fork exit` as your last command' in prompt
    assert 'Leave user-facing sessions open' in prompt
    assert 'parent Codex session parent-session in herdr pane wE:p7' in prompt
    assert 'Verify the recipient is still that parent session' in prompt
    assert 'confirm successful delivery' in prompt
    assert 'stay open and report the blocker' in prompt
    assert 'continues in pane wE:p7.' in result.stdout
    print(f'PASS: {topology} from {inherited} uses canonical pane/workspace/session')

result, calls = run('tab', 'wA:p15', missing=True)
assert result.returncode != 0 and 'could not resolve the session id' in result.stderr
assert len(calls) == 1
print('PASS: missing session refuses before creating a tab')

result, calls = run('tab', 'wE:p7')
start = next(c for c in calls if c[:2] == ['agent', 'start'])
assert start[2].startswith('fork-codex-'), start
prompts = [c[-1] for c in calls if c[:2] == ['agent', 'prompt']]
assert len(prompts) == 1 and '/rename <title>' in prompts[0], prompts
print('PASS: untitled fork keeps a placeholder name and is told to retitle itself')

result, calls = run('tab', 'wE:p7', title='  #2082 Toolchain   Validate split timing ')
assert result.returncode == 0, result.stderr
start = next(c for c in calls if c[:2] == ['agent', 'start'])
assert start[2] == 'fork-2082-toolchain-validate', start
prompts = [c for c in calls if c[:2] == ['agent', 'prompt']]
assert prompts[0][2:] == [start[2], '/rename #2082 Toolchain Validate split timing'], prompts
assert 'Your session title is "#2082 Toolchain Validate split timing".' in prompts[1][-1]
print('PASS: title becomes the agent name slug and is applied with /rename before the notice')

result, calls = run('pane', 'wE:p7', title='Inbox cold load', taken='inbox-cold-load')
start = next(c for c in calls if c[:2] == ['agent', 'start'])
assert start[2] == 'inbox-cold-load-2', start
print('PASS: a taken agent name gets a numeric suffix')

result, calls = run('tab', 'wE:p7', title='Spam triage', kind='opencode')
assert result.returncode == 0, result.stderr
prompts = [c for c in calls if c[:2] == ['agent', 'prompt']]
assert prompts[0][-1] == '/rename Spam triage', prompts
print('PASS: OpenCode forks are retitled with /rename too')

result, calls = run('tab', 'wE:p7', title='Agy task', kind='agy')
assert result.returncode == 0, result.stderr
start = next(c for c in calls if c[:2] == ['agent', 'start'])
assert '--dangerously-skip-permissions' in start and '--conversation' in start and sid in start, start
prompts = [c for c in calls if c[:2] == ['agent', 'prompt']]
assert prompts[0][-1] == '/fork', prompts
assert prompts[1][-1] == '/rename Agy task', prompts
assert 'parent Antigravity session parent-session in herdr pane wE:p7' in prompts[2][-1], prompts
print('PASS: Antigravity forks branch with /fork and retitle with /rename')

result, calls = run('exit', 'wA:p15', status='idle')
assert result.returncode == 0, result.stderr
assert 'pane wE:p7 closes' in result.stdout
assert calls == [['pane', 'get', 'wA:p15'],
                 ['agent', 'wait', 'wE:p7', '--until', 'idle', '--until', 'done', '--timeout', '1800000'],
                 ['pane', 'get', 'wE:p7'],
                 ['agent', 'prompt', 'wE:p7', '/exit'],
                 ['pane', 'close', 'wE:p7']], calls
print('PASS: exit waits for the turn, sends /exit, then closes the canonical pane')

result, calls = run('exit', 'wE:p7', status='working')
assert result.returncode == 0, result.stderr
assert ['agent', 'prompt', 'wE:p7', '/exit'] not in calls and ['pane', 'close', 'wE:p7'] not in calls, calls
print('PASS: exit stands down when the session is busy again')

# --- herdr-core (`hc`) backend ------------------------------------------------
HC_MOCK = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from fork_records import accept
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as f:
    f.write(json.dumps(args) + '\\n')
if args[:1] == ['get']:
    get = json.loads(Path(os.environ['HC_GET_FIXTURE']).read_text())
    if args[1] not in get:
        sys.exit('unknown terminal ' + args[1])
    term = get[args[1]]
    # Model a turn still running when the exit watcher starts: the first
    # HC_WORKING_GETS reads of the exiting terminal report it working.
    if args[1] == os.environ.get('HC_EXIT_TERM'):
        state = Path(os.environ['CALL_LOG'] + '.gets')
        n = int(state.read_text()) if state.exists() else 0
        state.write_text(str(n + 1))
        if n < int(os.environ.get('HC_WORKING_GETS', '0')):
            term = dict(term, status={'app': 'codex', 'state': 'working'})
    print(json.dumps(term))
elif args[:1] == ['ls']:
    print(Path(os.environ['HC_LS_FIXTURE']).read_text())
elif args[:1] == ['read'] and args[1] == 't99':
    if 'ANTIGRAVITY_CONVERSATION_ID' in os.environ and os.getenv('TEST_DELIVERY') != 'no-branch':
        print('Forked conversation.')
        print('To go back, use: /resume ' + os.environ['ANTIGRAVITY_CONVERSATION_ID'])
elif args[:1] == ['read']:
    thread = os.environ['CODEX_THREAD_ID']
    if os.environ.get('HC_COVERED'):
        other = os.environ['HC_OTHER_THREAD']
        print('  Allow this command?\\n\\n' + ('  ' + other + ' · Codex' if other else '  1. Yes   2. No'))
    elif args[1] not in os.environ['HC_MATCHING_TERMS'].split(','):
        print('  ' + thread + ' · quoted in conversation')
        print()
        print('› visible conversation mentions ' + thread)
        print()
        print('  11111111-1111-1111-1111-111111111111 · Codex model')
    elif os.environ.get('HC_NARROW'):
        print('› Ask anything')
        print()
        print('  ' + thread + ' · Codex')
        print('  model high · main · ~/repo · Investigate')
        print('  cache misses · Main [default]')
        print('  ← for agents             ⚠ 1 warning')
    else:
        print('  ' + thread + ' · Codex model')
elif args[:1] == ['connect']:
    req = json.loads(sys.stdin.read())
    with open(os.environ['CALL_LOG'], 'a') as f:
        f.write('REQ ' + json.dumps(req) + '\\n')
    p = req['params']
    # Hold the fake to hc's published API (tests/fixtures/hc-api.json).
    api = json.loads(Path(os.environ['HC_API_FIXTURE']).read_text())
    run = api['methods'][req['method']]
    unknown = set(p) - set(run['params'])
    if unknown:
        sys.exit('terminal.run has no params ' + repr(sorted(unknown)))
    taken = json.loads(Path(os.environ['HC_LS_FIXTURE']).read_text())
    if p['name'] in {t['name'] for t in taken['terminals']}:
        sys.exit(1)
    # first_message is reported only when argv[0] names a template; agent-fork
    # starts the agent's own command, so real hc never reports it here.
    accept(p['argv'][-1])
    if os.getenv('TEST_DELIVERY') == 'lost-reply':
        sys.exit(1)
    result = {'address': 't99', 'argv': p['argv'], 'state': 'live'}
    assert set(result) <= set(api['schemas']['RunResult']), result
    print(json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': result}))
elif args[:1] == ['send']:
    with open(os.environ['CALL_LOG'], 'a') as f:
        f.write('SEND_ENV ' + json.dumps({'caller': os.environ.get('HC_TERMINAL_ID')}) + '\\n')
    # HC_SEND_UNAVAILABLE refusals first, as real hc does while the agent starts.
    state = Path(os.environ['CALL_LOG'] + '.sends')
    n = int(state.read_text()) if state.exists() else 0
    state.write_text(str(n + 1))
    if n < int(os.environ.get('HC_SEND_UNAVAILABLE', '0')):
        kind = os.environ.get('HC_SEND_ERROR_KIND', 'unavailable')
        print(json.dumps({'error': {'kind': kind, 'message':
                                    args[-2] + ' is still starting: its output has not settled'}},
                         separators=(',', ':')))
        sys.exit(1)
    accept(args[-1])
elif args[:1] == ['events']:
    target = args[args.index('--terminal') + 1] if '--terminal' in args else 't99'
    boot = int(os.environ.get('HC_BOOT_GETS', '0'))
    if boot > 0:
        print(json.dumps({'terminals': [{'address': target, 'state': 'live', 'status': None}], 'seq': 1}), flush=True)
        print(json.dumps({'method': 'event', 'params': {'seq': 2, 'terminal': target, 'type': 'status',
                          'data': {'status': {'app': 'antigravity', 'state': 'idle'}}}}), flush=True)
    else:
        print(json.dumps({'terminals': [{'address': target, 'state': 'live',
                          'status': {'app': 'antigravity', 'state': 'idle'}}], 'seq': 1}), flush=True)
elif args[:1] in [['wait'], ['keys'], ['read'], ['rm']]:
    pass
else:
    sys.exit('Unexpected hc command: ' + repr(args))
'''

def run_hc(topology='pane', title='', kind='codex', fg_agent='codex', taken=(),
           exit_term=None, exit_status=None, home=None, extra_env=(),
           caller_labels=None, thread_matches=None, resume_id=None, shared_server=False):
    with tempfile.TemporaryDirectory(prefix='agent-fork-hc-') as d:
        d = Path(d)
        hc = d / 'hc'
        hc.write_text(HC_MOCK)
        hc.chmod(0o700)
        self_term = {'address': 't1k', 'name': 'src', 'agent': fg_agent,
                     'cwd': '/repo',
                     'created_ms': int(time.time() * 1000) - 60000,
                     'foreground': (None if fg_agent is None else
                                    {'name': fg_agent, 'pid': 0}),
                     'labels': caller_labels or {}}
        if fg_agent == 'node' and kind == 'pi':
            self_term['foreground']['argv'] = ['node', '/usr/local/bin/pi']
        if thread_matches is not None or resume_id:
            self_term.pop('foreground')
            self_term['status'] = {'app': 'codex', 'state': 'working'}
            self_term['argv'] = ['codex', 'resume', resume_id or 'stale-thread']
        got = {'t1k': self_term if not exit_term else
               {'address': exit_term, 'cwd': '/repo',
                'foreground': {'name': fg_agent, 'pid': 0}},
               't99': {'address': 't99', 'state': 'live',
                       'status': {'app': 'antigravity' if kind == 'agy' else kind,
                                  'state': 'idle'}}}
        if exit_term:
            got[exit_term] = {'address': exit_term, 'agent': 'codex',
                              # hc reports status as {"app", "state", "msg"}.
                              'status': ({'app': 'codex', 'state': exit_status}
                                         if exit_status else None),
                              'foreground': {'name': 'codex'}}
        ls = {'terminals': [{'address': 't1k', 'name': 'src'}] +
              [{'address': 'tx%d' % n, 'name': n_} for n, n_ in enumerate(taken)]}
        if thread_matches is not None:
            ls['terminals'] += [
                {'address': address, 'name': address, 'agent': 'codex', 'state': 'live'}
                for address in ('t1k', 't2k')
            ]
        (d / 'get.json').write_text(json.dumps(got))
        (d / 'ls.json').write_text(json.dumps(ls))
        log = d / 'calls.jsonl'
        env = dict(PATH=str(d) + ':' + os.environ['PATH'],
                   HC_TERMINAL_ID='t1k', HC_TERMINAL_SOCKET=str(d / 'core.sock'),
                   CALL_LOG=str(log), HC_GET_FIXTURE=str(d / 'get.json'),
                   HC_LS_FIXTURE=str(d / 'ls.json'), FORK_TEST_VAR='keep=me',
                   AGENT_EXIT_DELAY='0', HOME=str(home or d),
                   HC_API_FIXTURE=str(Path(__file__).parent / 'fixtures' / 'hc-api.json'),
                   AGENT_FORK_SEND_RETRY_SECONDS='0', AGENT_EXIT_TIMEOUT='3',
                   AGENT_FORK_READY_TIMEOUT='5',
                   HC_EXIT_TERM=exit_term or '')
        # Two early returns from hc wait already cost two full seconds of
        # sleep. Leave room for mock process startup on a loaded host.
        if exit_status == 'idle':
            env['AGENT_EXIT_TIMEOUT'] = '12'
        env['XDG_RUNTIME_DIR'] = str(d)
        env.update(PYTHONPATH=str(ROOT / 'tests'), PYTHONDONTWRITEBYTECODE='1',
                   AGENT_FORK_RECEIPT_TIMEOUT='0')
        if home and kind == 'codex':
            env['CODEX_THREAD_ID'] = 'sid-1'
        env.update(dict(extra_env))
        if kind == 'opencode' and env.get('OPENCODE_SESSION_ID'):
            opencode_session(env['HOME'], env['OPENCODE_SESSION_ID'])
        if env.get('TEST_DELIVERY') == 'exited':
            got['t99']['state'] = 'finished'
        # A child started with this env models the agent process: /proc/<pid>/
        # environ then holds exactly what the fork should inherit.
        model = None
        if thread_matches is not None:
            if shared_server:
                # The server keeps the environment of the terminal that started it.
                env['HC_TERMINAL_ID'] = 't1other'
            else:
                del env['HC_TERMINAL_ID']
            env['HC_MATCHING_TERMS'] = ','.join(thread_matches)
        if got['t1k'].get('foreground') is not None:
            model = subprocess.Popen(['sleep', '30'], env=env, close_fds=False)
            got['t1k']['foreground']['pid'] = model.pid
            if exit_term:
                got[exit_term]['foreground']['pid'] = model.pid
            (d / 'get.json').write_text(json.dumps(got))
        argv = ['bash', str(SCRIPT), topology] + ([title] if title else [])
        executable = None
        if shared_server:
            # bash runs the file `app-server` under the argv `codex app-server …`.
            (d / 'app-server').write_text('"$@"\nexit $?\n')
            argv, executable = ['codex', 'app-server', *argv], shutil.which('bash')
        try:
            result = subprocess.run(argv, executable=executable, cwd=d if shared_server else None,
                                    env=env, input='Debug task\n',
                                    text=True, capture_output=True, timeout=30)
        finally:
            if model:
                model.terminate()
        if topology == 'exit':
            # The watcher polls until the turn settles (or AGENT_EXIT_TIMEOUT
            # passes when it never does), so wait for its /exit or its timeout.
            deadline = time.monotonic() + int(env['AGENT_EXIT_TIMEOUT']) + 3
            while time.monotonic() < deadline:
                text = log.read_text() if log.exists() else ''
                if '"/exit"' in text or '"/quit"' in text:
                    break
                time.sleep(0.05)
            time.sleep(0.2)
        calls, request, send_envs = [], None, []
        if log.exists():
            for line in log.read_text().splitlines():
                if line.startswith('REQ '):
                    request = json.loads(line[4:])
                elif line.startswith('SEND_ENV '):
                    send_envs.append(json.loads(line[9:]))
                else:
                    calls.append(json.loads(line))
        return result, calls, request, send_envs

def codex_home(tmp, sid='sid-1', cwd='/repo', offset_ms=0):
    home = Path(tmp) / 'home'
    day = time.strftime('%Y-%m-%d')
    sess = home / '.codex' / 'sessions' / day
    sess.mkdir(parents=True)
    (sess / 'rollout-fixture.jsonl').write_text(json.dumps(
        {'timestamp': '2026-01-01T00:00:00Z', 'type': 'session_meta',
         'payload': {'id': sid, 'cwd': cwd}}) + '\n')
    ts = time.time() - offset_ms / 1000
    os.utime(sess / 'rollout-fixture.jsonl', (ts, ts))
    return home

with tempfile.TemporaryDirectory() as tmp:
    home = codex_home(tmp)
    result, calls, req, _ = run_hc(title='Investigate cache misses', home=home)
    assert result.returncode == 0, result.stderr
    assert req is not None, calls
    p = req['params']
    assert req['method'] == 'terminal.run'
    assert p['name'] == 'investigate-cache-misses'
    assert p['caller'] == 't1k' and p['cwd'] == '/repo'
    assert 'bg' not in p and p['outlive_parent'] is True  # bg is a CLI flag, not an API param
    assert p['argv'][:4] == ['codex', 'fork',
                            '--dangerously-bypass-approvals-and-sandbox', 'sid-1'], p['argv']
    notice = p['argv'][-1]
    assert 'fork of Codex session sid-1' in notice and 'herdr terminal t1k' in notice
    assert 'run `agent-fork exit` as your last command' in notice
    assert 'Leave user-facing sessions open' in notice
    assert 'Debug task' in notice
    assert 'Your session title is "Investigate cache misses".' in notice
    assert p['env'].get('FORK_TEST_VAR') == 'keep=me', p['env']
    assert not [k for k in p['env'] if k.startswith('HC_')], p['env']
    assert 't99' in result.stdout and 't1k' in result.stdout
    assert not [c for c in calls if c[:1] == ['run']], calls
    assert not [c for c in calls if c[:1] == ['send']], calls  # argv already carries the task
    print('PASS: hc fork asks the core to run the agent fork command with the notice and the agent env')

with tempfile.TemporaryDirectory() as tmp:
    home = codex_home(tmp)
    labels = {'herdr.space': 'ovis-s1', 'herdr.tab': 'ovis-t1',
              'ovis.workspace': 'agent tooling', 'herdr.seen': '0'}
    result, calls, req, _ = run_hc(topology='pane', title='Split beside',
                                   home=home, caller_labels=labels)
    assert result.returncode == 0, result.stderr
    assert req['params'].get('labels') == {
        'herdr.space': 'ovis-s1', 'herdr.tab': 'ovis-t1',
        'ovis.workspace': 'agent tooling'}, req['params']
    result, calls, req, _ = run_hc(topology='tab', title='New tab',
                                   home=home, caller_labels=labels)
    assert result.returncode == 0, result.stderr
    assert 'labels' not in req['params'], req['params']
    print('PASS: hc pane fork copies space/tab labels to split in-tab while tab fork omits them')

with tempfile.TemporaryDirectory() as tmp:
    home = codex_home(tmp)
    result, calls, req, _ = run_hc(home=home)
    assert result.returncode == 0, result.stderr
    assert req['params']['name'].startswith('fork-codex-'), req['params']['name']
    print('PASS: hc fork without a title keeps a placeholder name')

with tempfile.TemporaryDirectory() as tmp:
    home = codex_home(tmp)
    result, calls, req, _ = run_hc(title='Inbox cold load', taken=('inbox-cold-load',), home=home)
    assert result.returncode == 0, result.stderr
    assert req['params']['name'] == 'inbox-cold-load-2', req['params']['name']
    print('PASS: a taken hc terminal name gets a numeric suffix')

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp) / 'home'
    (home / '.codex' / 'sessions').mkdir(parents=True)
    result, calls, req, _ = run_hc(title='No session', home=home, extra_env={'CODEX_THREAD_ID': ''})
    assert result.returncode != 0 and 'could not resolve' in result.stderr, result.stderr
    assert req is None
    print('PASS: hc fork refuses before spawning when the session id is unresolved')

result, calls, req, _ = run_hc(title='No agent', fg_agent=None,
                            home=str(Path('/nonexistent')))
assert result.returncode != 0 and 'no supported coding agent' in result.stderr, result.stderr
print('PASS: hc fork refuses when the terminal foreground is not a coding agent')

thread = '01a26b56-0c6f-7ab0-aa7a-9cdd2249b15e'
result, calls, req, _ = run_hc(topology='tab', title='Resumed Codex', resume_id=thread)
assert result.returncode != 0 and req is None
print('PASS: hc does not trust a stale resume command after a session switch')

for matching_terms, narrow in [(('t1k',), ''), (('t1k',), '1'), ((), ''), (('t1k', 't2k'), '1')]:
    result, calls, req, _ = run_hc(
        topology='tab', title='Codex app server', thread_matches=matching_terms,
        extra_env=[('CODEX_THREAD_ID', thread), ('HC_NARROW', narrow)],
    )
    if matching_terms:
        assert result.returncode == 0, result.stderr
        assert req['params']['caller'] == 't1k'
        assert thread in req['params']['argv']
    else:
        assert result.returncode != 0 and req is None, result
print('PASS: Codex app-server matches live terminal status lines')

# A shared app-server hands every session the terminal ID of whoever started it.
for matching_terms in [('t1k',), (), ('t1k', 't2k')]:
    result, calls, req, _ = run_hc(
        topology='tab', title='Shared server', thread_matches=matching_terms,
        shared_server=True, extra_env={'CODEX_THREAD_ID': thread},
    )
    assert ['get', 't1other', '--json'] not in calls, calls
    if matching_terms:
        assert result.returncode == 0, result.stderr
        assert req['params']['caller'] == 't1k' and req['params']['cwd'] == '/repo'
        assert 'herdr terminal t1k' in req['params']['argv'][-1]
    else:
        assert result.returncode != 0 and req is None, result
        assert 'no terminal shows' in result.stderr, result.stderr
print('PASS: a shared Codex app-server never lends another terminal as the caller')

result, calls, _, _ = run_hc('exit', exit_term='t2k', exit_status='idle',
                             thread_matches=('t2k',), shared_server=True,
                             extra_env={'CODEX_THREAD_ID': thread})
assert result.returncode == 0, result.stderr
assert ['send', 't2k', '/exit'] in calls, calls
assert not [c for c in calls if 't1other' in c], calls
result, calls, _, _ = run_hc('exit', exit_term='t2k', exit_status='idle',
                             thread_matches=(), shared_server=True,
                             extra_env={'CODEX_THREAD_ID': thread, 'AGENT_EXIT_TIMEOUT': '1'})
assert result.returncode != 0 and not [c for c in calls if c[:1] == ['send']], calls
result, calls, _, _ = run_hc('exit', exit_term='t2k', exit_status='idle',
                             thread_matches=('t1k', 't2k'), shared_server=True,
                             extra_env={'CODEX_THREAD_ID': thread, 'AGENT_EXIT_TIMEOUT': '1'})
assert result.returncode != 0 and 'more than one' in result.stderr, result.stderr
assert not [c for c in calls if c[:1] == ['send']], calls
print('PASS: exit under a shared Codex app-server closes only its own terminal')

# A dialog covers the status line: the last terminal known to show the thread.
for other, known in [('', 't2k'), ('22222222-2222-2222-2222-222222222222', None)]:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'codex-terminal').mkdir()
        (Path(tmp) / 'codex-terminal' / thread).write_text('t2k\n')
        result, calls, _, _ = run_hc(
            'exit', exit_term='t2k', exit_status='idle', thread_matches=(), shared_server=True,
            extra_env={'CODEX_THREAD_ID': thread, 'XDG_RUNTIME_DIR': tmp, 'HC_COVERED': '1',
                       'HC_OTHER_THREAD': other, 'AGENT_EXIT_TIMEOUT': '3'})
        assert (['send', 't2k', '/exit'] in calls) == bool(known), (calls, result.stderr)
        assert (result.returncode == 0) == bool(known), result.stderr
print('PASS: a covered status line falls back to the remembered terminal, never to one showing another thread')


with tempfile.TemporaryDirectory() as tmp:
    home = codex_home(tmp)
    result, calls, req, _ = run_hc(title='Spaced  unicode 任务', home=home)
    assert result.returncode == 0, result.stderr
    assert req['params']['name'] == 'spaced-unicode', req['params']['name']
    print('PASS: hc fork slugifies spaced and unicode titles')

with tempfile.TemporaryDirectory() as tmp:
    result, calls, req, _ = run_hc(title='Opencode fork', fg_agent='opencode',
                                   kind='opencode', home=tmp, extra_env={'OPENCODE_SESSION_ID':'ses_current'})
    assert result.returncode == 0, result.stderr
    assert req['params']['argv'][:3] == ['opencode', '--session', 'ses_current'], req['params']['argv']
    assert '--fork' in req['params']['argv'] and '--auto' in req['params']['argv']
    assert 'Debug task' not in ' '.join(req['params']['argv'])
    sent = next(c for c in calls if c[:1] == ['send'])
    assert sent[1] == 't99' and 'fork of OpenCode session ses_current' in sent[2], sent
    assert 'Debug task' in sent[2]
    print('PASS: hc fork sends the OpenCode notice separately because opencode takes no positional task')


def opencode_fork(tmp, extra_env=()):
    home = Path(tmp)
    extra_env = dict(extra_env, OPENCODE_SESSION_ID='ses_current')
    return run_hc(title='Opencode fork', fg_agent='opencode', kind='opencode',
                  home=home, extra_env=extra_env)


with tempfile.TemporaryDirectory() as tmp:
    result, calls, req, _ = opencode_fork(tmp, [('HC_SEND_UNAVAILABLE', '2')])
    assert result.returncode == 0, result.stderr
    sends = [c for c in calls if c[:1] == ['send']]
    assert len(sends) == 3 and all(c[1] == 't99' for c in sends), sends
    print('PASS: hc fork retries the OpenCode notice while hc reports the fork still starting')

with tempfile.TemporaryDirectory() as tmp:
    result, calls, req, _ = opencode_fork(tmp, [('HC_SEND_UNAVAILABLE', '9'),
                                             ('AGENT_FORK_SEND_ATTEMPTS', '3')])
    assert result.returncode != 0, result.stdout
    assert 'the fork is running in terminal t99' in result.stderr, result.stderr
    assert 'still starting' in result.stderr, result.stderr
    assert len([c for c in calls if c[:1] == ['send']]) == 3, calls
    print('PASS: hc fork reports a running fork with an undelivered notice after bounded retries')

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp) / 'home'
    conv = home / '.gemini' / 'antigravity-cli' / 'conversations'
    conv.mkdir(parents=True)
    # A newer concurrent conversation .db must not beat ANTIGRAVITY_CONVERSATION_ID.
    (conv / 'other-concurrent-sid.db').write_bytes(b'')
    result, calls, req, send_envs = run_hc(
        topology='tab', title='Agy hc fork', fg_agent='agy',
        kind='agy', home=home,
        extra_env=[('ANTIGRAVITY_CONVERSATION_ID', 'agy-env-sid'),
                   ('HC_BOOT_GETS', '2'),
                   ('HC_SEND_UNAVAILABLE', '1'),
                   ('HC_SEND_ERROR_KIND', 'status_mismatch')])
    assert result.returncode == 0, result.stderr
    assert req['params']['argv'] == ['agy', '--dangerously-skip-permissions',
                                     '--conversation', 'agy-env-sid'], req['params']['argv']
    assert ['events', '--json', '--terminal', 't99'] in calls, calls
    assert calls[-1] == ['get', 't99', '--json'], calls  # check child liveness after submission
    sends = [c for c in calls if c[:1] == ['send']]
    assert len(sends) == 4 and all(c[1:4] == ['--if', 'idle', 't99'] for c in sends), sends
    assert all(e['caller'] is None for e in send_envs), send_envs
    assert sends[0][4] == '/fork' and sends[1][4] == '/fork', sends
    assert sends[2][4] == '/rename Agy hc fork', sends
    assert 'fork of Antigravity session agy-env-sid' in sends[3][4] and 'Debug task' in sends[3][4], sends
    print('PASS: hc fork resolves ANTIGRAVITY_CONVERSATION_ID, waits for idle, and sends raw /fork, /rename, and notice')

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp) / 'home'
    conv = home / '.gemini' / 'antigravity-cli' / 'conversations'
    conv.mkdir(parents=True)
    # Resumed conversation: .db is old, .db-wal is fresh.
    old_db = conv / 'agy-wal-sid.db'
    old_db.write_bytes(b'')
    old_ts = time.time() - 86400
    os.utime(old_db, (old_ts, old_ts))
    (conv / 'agy-wal-sid.db-wal').write_bytes(b'')
    result, calls, req, _ = run_hc(topology='pane', title='Agy wal fallback',
                                   fg_agent='agy', kind='agy', home=home)
    assert result.returncode != 0 and req is None
    print('PASS: hc refuses to guess an Antigravity session from a fresh WAL')

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    project = home / '.claude/projects/-repo'
    project.mkdir(parents=True)
    (project / 'claude-parent.jsonl').touch()
    result, calls, req, _ = run_hc('tab', 'Claude review', kind='claude',
                                    fg_agent='claude', home=home, extra_env={'CLAUDE_CODE_SESSION_ID':'claude-parent'})
    assert result.returncode == 0, result.stderr
    argv = req['params']['argv']
    assert argv[:-1] == ['claude', '--dangerously-skip-permissions', '--resume',
                         'claude-parent', '--fork-session'], argv
    assert 'fork of Claude session claude-parent' in argv[-1] and 'Debug task' in argv[-1]
    assert not any(c[0] == 'send' for c in calls), calls
    print('PASS: Claude resumes the parent as a fork and receives a single task')

with tempfile.TemporaryDirectory() as tmp:
    session = Path(tmp) / 'original session.jsonl'
    header = {'type': 'session', 'id': 'parent-session', 'cwd': '/repo'}
    session.write_text(json.dumps(header) + '\n{"type":"message"}\n')
    env = dict(PI_SESSION_FILE=str(session), PI_SESSION_ID=header['id'],
               PI_PROVIDER='local', PI_MODEL='model-a', PI_REASONING_LEVEL='high')
    args = ['--fork', str(session), '--name', 'Review changes', '--provider', 'local',
            '--model', 'model-a', '--thinking', 'high']
    for topology, fg in [('tab', 'pi'), ('pane', 'node')]:
        result, calls, req, _ = run_hc(topology, 'Review changes', kind='pi',
                                        fg_agent=fg, extra_env=env)
        assert result.returncode == 0, result.stderr
        argv = req['params']['argv']
        assert argv[:-1] == ['pi', *args], argv
        assert not {'PI_SESSION_ID', 'PI_SESSION_FILE'} & req['params']['env'].keys()
        assert 'fork of Pi session parent-session' in argv[-1]
        assert argv[-1].count('Debug task') == 1
        assert not any(c[0] == 'send' for c in calls), calls
    result, calls = run('tab', 'wA:p15', title='Review changes', kind='pi',
                        missing=True, extra_env=env)
    assert result.returncode == 0, result.stderr
    start = next(c for c in calls if c[:2] == ['agent', 'start'])
    assert start[start.index('--kind')+1] == 'pi'
    assert start[start.index('--')+1:] == args, start
    prompts = [c[-1] for c in calls if c[:2] == ['agent', 'prompt']]
    assert len(prompts) == 1 and 'Debug task' in prompts[0], prompts
    print('PASS: Pi forks the exact file, names the child and sends one task on both backends')

    result, calls, req, _ = run_hc('tab', kind='pi', fg_agent='pi', extra_env={
        'PI_SESSION_FILE': str(session), 'PI_SESSION_ID': header['id']})
    assert result.returncode == 0, result.stderr
    assert req['params']['argv'][:-1] == ['pi', '--fork', str(session)]
    for invalid in [dict(PI_SESSION_ID='ephemeral'), dict(env, PI_SESSION_ID='wrong'),
                    dict(env, PI_SESSION_FILE=str(session) + '.missing')]:
        result, calls, req, _ = run_hc('tab', kind='pi', fg_agent='pi', extra_env=invalid)
        assert result.returncode != 0 and 'Pi' in result.stderr and req is None, result
    session.write_text('{"type":"message","id":"parent-session"}\n')
    result, calls = run('pane', 'wA:p15', kind='pi', extra_env=env)
    assert result.returncode != 0 and len(calls) == 1, calls
    print('PASS: Pi refuses missing, ephemeral and mismatched sessions before creation')

result, calls = run('exit', 'wE:p7', kind='pi', status='idle')
assert result.returncode == 0 and ['agent', 'prompt', 'wE:p7', '/quit'] in calls, calls
result, calls, _, sends = run_hc('exit', kind='pi', fg_agent='pi', exit_term='t99',
                                exit_status='idle')
assert result.returncode == 0 and ['send', 't99', '/quit'] in calls, calls
assert sends == [{'caller': None}], sends
print('PASS: Pi exit uses the native /quit command')

result, calls, _, _ = run_hc('tab', 'Do not rename', kind='agy', fg_agent='agy',
                              extra_env={'ANTIGRAVITY_CONVERSATION_ID':'original',
                                         'AGENT_FORK_READY_TIMEOUT':'0', 'TEST_DELIVERY':'no-branch'})
assert result.returncode and 'Task withheld' in result.stderr, result.stderr
assert [c[-1] for c in calls if c[0]=='send'] == ['/fork']
print('PASS: unconfirmed Antigravity branch never receives a rename or task')

for agent in ('claude', 'opencode', 'agy', 'codex'):
    with tempfile.TemporaryDirectory() as tmp:
        home = codex_home(tmp, sid='unrelated')
        result, calls, req, _ = run_hc('tab', kind=agent, fg_agent=agent, home=home,
                                       extra_env={'CODEX_THREAD_ID': ''})
        assert result.returncode != 0 and req is None, agent
result, calls = run('tab', 'wE:p7', extra_env={'CODEX_THREAD_ID':'other-session'})
assert result.returncode and len(calls) == 1, calls
print('PASS: missing and conflicting identities stop before creating a destination')

for mode in ('missing', 'duplicate', 'partial', 'parent', 'exited', 'lost-reply'):
    result, calls, _, _ = run_hc('tab', 'Repeated task', extra_env={
        'TEST_DELIVERY': mode, 'CODEX_THREAD_ID': 'exact-parent'})
    assert result.returncode != 0 and 'Forked' not in result.stdout, (mode, result)
    assert sum(c[0] == 'connect' for c in calls) == 1, (mode, calls)
    assert not any(c[0] == 'send' for c in calls), calls
print('PASS: ambiguous launch, wrong child, duplicate, partial or missing task and early exit never retry')

# agent-fork exit runs mid-turn, so the first status read says working.
result, calls, req, _ = run_hc('exit', exit_term='t99', exit_status='idle',
                           extra_env=[('HC_WORKING_GETS', '1')])
assert result.returncode == 0, result.stderr
get_wait = [c for c in calls if c[:1] == ['wait']]
assert get_wait and get_wait[0][:2] == ['wait', 't99'], calls
final_gets = [c for c in calls if c[:1] == ['get'] and c[1] == 't99']
assert final_gets, calls
assert ['send', 't99', '/exit'] in calls, calls
assert ['rm', 't99'] not in calls  # hc kill/rm only when it exits on its own
print('PASS: hc exit waits for the turn, then sends /exit')

result, calls, req, _ = run_hc('exit', exit_term='t99', exit_status='idle',
                           extra_env=[('HC_WORKING_GETS', '2')])
assert result.returncode == 0, result.stderr
assert ['send', 't99', '/exit'] in calls, calls
assert len([c for c in calls if c[:1] == ['wait']]) >= 2, calls
print('PASS: hc exit keeps waiting when hc wait returns early mid-turn')

result, calls, req, _ = run_hc('exit', exit_term='t99', exit_status='working')
assert result.returncode == 0, result.stderr
assert ['send', 't99', '/exit'] not in calls, calls
print('PASS: hc exit stands down when the session is busy again')

print('ALL hc BACKEND TESTS PASSED')

for topology in ('opencode-pane', 'opencode-tab'):
    result, calls = run(topology, 'wE:p7', title='Child', kind='opencode',
                        session_ids=('ses_parent', 'ses_child'))
    assert result.returncode == 0, result.stderr
    start = next(c for c in calls if c[:2] == ['agent', 'start'])
    assert start[-3:] == ['--session', 'ses_child', '--auto'], start
    assert all(c[2] != 'wE:p7' for c in calls if c[:2] == ['agent', 'prompt'])
for ids in [('ses_parent', 'ses_parent'), ('ses_other', 'ses_child')]:
    result, calls = run('opencode-pane', 'wE:p7', title='Child', kind='opencode',
                        session_ids=ids)
    assert result.returncode != 0 and not any(c[:2] == ['pane', 'split'] for c in calls)
print('PASS: API-created OpenCode forks open the exact child and reject parent mismatches')
