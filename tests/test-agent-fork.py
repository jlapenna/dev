"""Verify fork targets without creating live panes, terminals or agents."""
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

import sys
sys.dont_write_bytecode = True
from fork_records import accept, opencode_session

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'bin/agent-fork'
HC_API = json.loads((Path(__file__).parent / 'fixtures' / 'hc-api.json').read_text())
PANE = {'pane_id': 'wE:p7', 'workspace_id': 'wE', 'agent': 'codex',
        'agent_session': {'agent': 'codex', 'kind': 'id', 'value': 'parent-session'}}

MOCK_SHIM = '''#!/usr/bin/env bash
dir=__RPC_DIR__
id="$$.$RANDOM.$RANDOM"
done_fifo="$dir/$id.done"
mkfifo "$done_fifo"
exec {done_fd}<>"$done_fifo"
if [ "$#" -gt 0 ]; then
  printf '%s\\0' "$@" > "$dir/$id.argv"
else
  : > "$dir/$id.argv"
fi
if [ "${1:-}" = connect ]; then
  cat > "$dir/$id.in"
fi
if [ -n "${HC_TERMINAL_ID+x}" ]; then
  printf '1\\n%s' "$HC_TERMINAL_ID" > "$dir/$id.hc_tid"
fi
printf '%s\\n' "$id" > "$dir/req.fifo"
read -r rc <&"$done_fd"
exec {done_fd}<&-
[ -s "$dir/$id.out" ] && cat "$dir/$id.out"
[ -s "$dir/$id.err" ] && cat "$dir/$id.err" >&2
exit "${rc:-1}"
'''


class MockServer:
    """Serve mocked CLI binaries in-process over a FIFO to avoid per-call Python startup."""

    def __init__(self, directory, bin_name, env, handler):
        self.dir = directory / f'.mock-{bin_name}'
        self.dir.mkdir()
        self.req_fifo = self.dir / 'req.fifo'
        os.mkfifo(self.req_fifo)
        self.env = env
        self.handler = handler
        self._fd = os.open(self.req_fifo, os.O_RDWR)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        shim = directory / bin_name
        shim.write_text(MOCK_SHIM.replace('__RPC_DIR__', shlex.quote(str(self.dir))))
        shim.chmod(0o700)

    def _serve(self):
        with os.fdopen(self._fd, 'r', encoding='utf-8') as stream:
            for line in stream:
                req_id = line.strip()
                if req_id == '__STOP__':
                    return
                if req_id:
                    self._handle_one(req_id)

    def _handle_one(self, req_id):
        argv_path = self.dir / f'{req_id}.argv'
        in_path = self.dir / f'{req_id}.in'
        tid_path = self.dir / f'{req_id}.hc_tid'
        out_path = self.dir / f'{req_id}.out'
        err_path = self.dir / f'{req_id}.err'
        done_fifo = self.dir / f'{req_id}.done'
        raw_argv = argv_path.read_bytes()
        args = raw_argv[:-1].decode('utf-8').split('\0') if raw_argv else []
        stdin_text = in_path.read_text(encoding='utf-8') if in_path.exists() else ''
        hc_tid = None
        if tid_path.exists():
            hc_tid = tid_path.read_text(encoding='utf-8').split('\n', 1)[1]
        saved = {}
        for key in ('HOME', 'TEST_DELIVERY', 'PI_SESSION_FILE'):
            saved[key] = os.environ.get(key)
            if key in self.env:
                os.environ[key] = self.env[key]
            else:
                os.environ.pop(key, None)
        try:
            stdout, stderr, rc = self.handler(args, stdin_text, hc_tid)
        except Exception as exc:
            stdout, stderr, rc = '', f'{exc}\n', 1
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if stdout:
            out_path.write_text(stdout, encoding='utf-8')
        if stderr:
            err_path.write_text(stderr, encoding='utf-8')
        try:
            fd = os.open(done_fifo, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return
        try:
            os.write(fd, f'{rc}\n'.encode('ascii'))
        finally:
            os.close(fd)

    def close(self):
        try:
            fd = os.open(self.req_fifo, os.O_WRONLY | os.O_NONBLOCK)
            try:
                os.write(fd, b'__STOP__\n')
            finally:
                os.close(fd)
        except OSError:
            pass
        self._thread.join(timeout=5)

def run_with_watcher(argv, wait_for_watcher, watcher_timeout, **kwargs):
    """Run argv, and for detached `exit` watchers wait via inherited-pipe EOF."""
    if not wait_for_watcher:
        return subprocess.run(argv, **kwargs)
    r_fd, w_fd = os.pipe()
    os.set_inheritable(w_fd, True)
    try:
        result = subprocess.run(argv, pass_fds=(w_fd,), **kwargs)
    finally:
        os.close(w_fd)
    try:
        if result.returncode == 0:
            deadline = time.monotonic() + watcher_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([r_fd], [], [], remaining)
                if not ready or not os.read(r_fd, 64):
                    break
    finally:
        os.close(r_fd)
    return result


def run(topology, inherited, missing=False, title=None, taken=None, kind=None,
        status=None, session_ids=(), extra_env=()):
    with tempfile.TemporaryDirectory(prefix='agent-fork-fixture-') as d:
        d = Path(d)
        pane = dict(PANE)
        pane['agent_session'] = dict(PANE['agent_session'])
        if session_ids:
            pane['agent_session']['value'] = 'ses_parent'
        if kind:
            pane['agent'] = kind
            pane['agent_session']['agent'] = kind
        if taken:
            pane['name'] = taken
        if missing:
            pane.pop('agent_session', None)
        if status:
            pane['agent_status'] = status
        calls = []

        def handle_herdr(args, _stdin, _hc_tid):
            calls.append(args)
            if args[:2] == ['agent', 'prompt']:
                accept(args[-1])
                return '', '', 0
            if args[:2] == ['pane', 'get']:
                cur = dict(pane)
                if args[2] == 'wE:pNEW':
                    cur['agent_session'] = {'value': 'ses_child'}
                return json.dumps({'result': {'pane': cur}}) + '\n', '', 0
            if args[:2] == ['pane', 'read']:
                return 'Forked conversation.\nTo go back, use: /resume parent-session\n', '', 0
            if args[:2] == ['agent', 'list']:
                return json.dumps({'result': {'agents': [pane]}}) + '\n', '', 0
            if args[:2] == ['tab', 'create']:
                return json.dumps({'result': {'root_pane': {'pane_id': 'wE:pNEW'}}}) + '\n', '', 0
            if args[:2] == ['pane', 'split']:
                return json.dumps({'result': {'pane': {'pane_id': 'wE:pNEW'}}}) + '\n', '', 0
            if args[:2] in (['agent', 'start'], ['agent', 'wait'], ['pane', 'close']):
                return '', '', 0
            return '', 'Unexpected command: ' + repr(args) + '\n', 1

        # Do not inherit exported shell functions or BASH_ENV: they can bypass
        # the mock PATH and contact the real Herdr server.
        env = dict(PATH=str(d) + ':' + os.environ['PATH'],
                   HERDR_ENV='1', HERDR_PANE_ID=inherited,
                   HERDR_WORKSPACE_ID=inherited.split(':')[0],
                   AGENT_EXIT_DELAY='0')
        env.update(HOME=str(d), PYTHONPATH=str(ROOT / 'tests'), PYTHONDONTWRITEBYTECODE='1',
                   AGENT_FORK_RECEIPT_TIMEOUT='0')
        env.update(extra_env)
        if kind == 'opencode':
            opencode_session(d, 'ses_parent' if session_ids else 'parent-session',
                             'ses_child' if session_ids else None)
        argv = ['bash', str(SCRIPT), topology] + ([title] if title is not None else [])
        argv.extend(session_ids)
        server = MockServer(d, 'herdr', env, handle_herdr)
        try:
            result = run_with_watcher(argv, topology == 'exit', 5, env=env,
                                      input='Debug task\n', text=True,
                                      capture_output=True, timeout=30)
        finally:
            server.close()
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
def run_hc(topology='pane', title='', kind='codex', fg_agent='codex', taken=(),
           exit_term=None, exit_status=None, home=None, extra_env=(),
           caller_labels=None, thread_matches=None, resume_id=None, shared_server=False):
    with tempfile.TemporaryDirectory(prefix='agent-fork-hc-') as d:
        d = Path(d)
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
        env = dict(PATH=str(d) + ':' + os.environ['PATH'],
                   HC_TERMINAL_ID='t1k', HC_TERMINAL_SOCKET=str(d / 'core.sock'),
                   FORK_TEST_VAR='keep=me',
                   AGENT_EXIT_DELAY='0', HOME=str(home or d),
                   AGENT_FORK_SEND_RETRY_SECONDS='0', AGENT_EXIT_TIMEOUT='3',
                   AGENT_EXIT_POLL='0.05', AGENT_FORK_READY_TIMEOUT='5',
                   HC_EXIT_TERM=exit_term or '')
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

        calls, request, send_envs = [], [None], []
        counts = {'gets': 0, 'sends': 0}

        def handle_hc(args, stdin_text, hc_tid):
            calls.append(args)
            if args[:1] == ['get']:
                if args[1] not in got:
                    return '', 'unknown terminal ' + args[1] + '\n', 1
                term = got[args[1]]
                # Model a turn still running when the exit watcher starts: the first
                # HC_WORKING_GETS reads of the exiting terminal report it working.
                if args[1] == env.get('HC_EXIT_TERM'):
                    n = counts['gets']
                    counts['gets'] = n + 1
                    if n < int(env.get('HC_WORKING_GETS', '0')):
                        term = dict(term, status={'app': 'codex', 'state': 'working'})
                return json.dumps(term) + '\n', '', 0
            if args[:1] == ['ls']:
                return json.dumps(ls) + '\n', '', 0
            if args[:1] == ['read'] and args[1] == 't99':
                if 'ANTIGRAVITY_CONVERSATION_ID' in env and env.get('TEST_DELIVERY') != 'no-branch':
                    return ('Forked conversation.\nTo go back, use: /resume '
                            + env['ANTIGRAVITY_CONVERSATION_ID'] + '\n'), '', 0
                return '', '', 0
            if args[:1] == ['read']:
                thread = env['CODEX_THREAD_ID']
                if env.get('HC_COVERED'):
                    other = env['HC_OTHER_THREAD']
                    return ('  Allow this command?\n\n'
                            + ('  ' + other + ' · Codex' if other else '  1. Yes   2. No')
                            + '\n'), '', 0
                if args[1] not in env['HC_MATCHING_TERMS'].split(','):
                    return ('  ' + thread + ' · quoted in conversation\n\n'
                            + '› visible conversation mentions ' + thread + '\n\n'
                            + '  11111111-1111-1111-1111-111111111111 · Codex model\n'), '', 0
                if env.get('HC_NARROW'):
                    return ('› Ask anything\n\n'
                            + '  ' + thread + ' · Codex\n'
                            + '  model high · main · ~/repo · Investigate\n'
                            + '  cache misses · Main [default]\n'
                            + '  ← for agents             ⚠ 1 warning\n'), '', 0
                return '  ' + thread + ' · Codex model\n', '', 0
            if args[:1] == ['connect']:
                req = json.loads(stdin_text)
                request[0] = req
                p = req['params']
                # Hold the fake to hc's published API (tests/fixtures/hc-api.json).
                method = HC_API['methods'][req['method']]
                unknown = set(p) - set(method['params'])
                if unknown:
                    return '', 'terminal.run has no params ' + repr(sorted(unknown)) + '\n', 1
                if p['name'] in {t['name'] for t in ls['terminals']}:
                    return '', '', 1
                # first_message is reported only when argv[0] names a template; agent-fork
                # starts the agent's own command, so real hc never reports it here.
                accept(p['argv'][-1])
                if env.get('TEST_DELIVERY') == 'lost-reply':
                    return '', '', 1
                result_obj = {'address': 't99', 'argv': p['argv'], 'state': 'live'}
                assert set(result_obj) <= set(HC_API['schemas']['RunResult']), result_obj
                return json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': result_obj}) + '\n', '', 0
            if args[:1] == ['send']:
                send_envs.append({'caller': hc_tid})
                # HC_SEND_UNAVAILABLE refusals first, as real hc does while the agent starts.
                n = counts['sends']
                counts['sends'] = n + 1
                if n < int(env.get('HC_SEND_UNAVAILABLE', '0')):
                    err_kind = env.get('HC_SEND_ERROR_KIND', 'unavailable')
                    msg = json.dumps({'error': {'kind': err_kind, 'message':
                                                args[-2] + ' is still starting: its output has not settled'}},
                                     separators=(',', ':'))
                    return msg + '\n', '', 1
                accept(args[-1])
                return '', '', 0
            if args[:1] == ['events']:
                target = args[args.index('--terminal') + 1] if '--terminal' in args else 't99'
                boot = int(env.get('HC_BOOT_GETS', '0'))
                if boot > 0:
                    lines = [
                        json.dumps({'terminals': [{'address': target, 'state': 'live', 'status': None}], 'seq': 1}),
                        json.dumps({'method': 'event', 'params': {'seq': 2, 'terminal': target, 'type': 'status',
                                    'data': {'status': {'app': 'antigravity', 'state': 'idle'}}}}),
                    ]
                    return '\n'.join(lines) + '\n', '', 0
                return json.dumps({'terminals': [{'address': target, 'state': 'live',
                                   'status': {'app': 'antigravity', 'state': 'idle'}}], 'seq': 1}) + '\n', '', 0
            if args[:1] in (['wait'], ['keys'], ['read'], ['rm']):
                return '', '', 0
            return '', 'Unexpected hc command: ' + repr(args) + '\n', 1

        argv = ['bash', str(SCRIPT), topology] + ([title] if title else [])
        executable = None
        if shared_server:
            # bash runs the file `app-server` under the argv `codex app-server …`.
            (d / 'app-server').write_text('"$@"\nexit $?\n')
            argv, executable = ['codex', 'app-server', *argv], shutil.which('bash')
        server = MockServer(d, 'hc', env, handle_hc)
        try:
            wait_limit = int(env['AGENT_EXIT_TIMEOUT']) + 3
            result = run_with_watcher(argv, topology == 'exit', wait_limit,
                                      executable=executable,
                                      cwd=d if shared_server else None,
                                      env=env, input='Debug task\n',
                                      text=True, capture_output=True, timeout=30)
        finally:
            server.close()
            if model:
                model.terminate()
                model.wait()
        return result, calls, request[0], send_envs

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

result, calls, req, _ = run_hc('exit', exit_term='t99', exit_status='working',
                               extra_env=[('AGENT_EXIT_TIMEOUT', '1')])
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
