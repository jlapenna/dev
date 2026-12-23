#!/usr/bin/env python3
"""Protect the saved-title-to-Herdr contract without changing real sessions."""

import importlib.machinery
import io
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
SCRIPT = ROOT / 'bin/herdr-session-titles'
loader = importlib.machinery.SourceFileLoader('titles', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
titles = importlib.util.module_from_spec(spec)
loader.exec_module(titles)


def agent(kind, sid):
    return {'agent': kind, 'pane_id': 'w1:p1', 'agent_session': {
        'agent': kind, 'kind': 'id', 'value': sid, 'source': 'herdr:' + kind}}


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(json.dumps(r) for r in records) + '\n')


class TitlesTest(unittest.TestCase):
    def test_saved_renames_win_and_malformed_lines_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            write(home / '.codex/session_index.jsonl', [
                {'id': 'codex-id', 'thread_name': 'Old'},
                {'id': 'codex-id', 'thread_name': 'Renamed Codex'}])
            index = home / '.codex/session_index.jsonl'
            with index.open('a') as stream:
                stream.write('null\n{"partial":\n')
            claude = agent('claude', 'claude-id')
            claude['terminal_title_stripped'] = 'Chosen Claude'
            codex = agent('codex', 'codex-id')
            codex['terminal_title_stripped'] = 'Old terminal title'
            agy = agent('agy', 'agy-id')
            agy['terminal_title_stripped'] = 'Terminal Agy Title'
            pi = agent('pi', 'pi-id')
            pi['terminal_title_stripped'] = 'Terminal Pi Title'
            original_open = Path.open

            def metadata_only(path, *args, **kwargs):
                self.assertEqual(path, index, 'must never open a transcript')
                return original_open(path, *args, **kwargs)

            with patch.dict(os.environ, {'CODEX_HOME': str(home / '.codex'),
                                         'CLAUDE_CONFIG_DIR': str(home / '.claude')}), \
                    patch.object(Path, 'open', metadata_only), \
                    patch.object(Path, 'glob', side_effect=AssertionError('no transcript scans')):
                found = titles.saved_titles([
                    codex, claude, agy, pi,
                    agent('claude', '../outside'), agent('claude', 'missing')], home)
            self.assertEqual(found, {('codex', 'codex-id'): 'Renamed Codex',
                                     ('claude', 'claude-id'): 'Chosen Claude',
                                     ('agy', 'agy-id'): 'Terminal Agy Title',
                                     ('pi', 'pi-id'): 'Terminal Pi Title'})

    def test_changed_session_is_not_given_the_previous_title(self):
        original, replacement = agent('codex', 'old'), agent('codex', 'new')
        for current, expected_writes in [(original, 2), (replacement, 0)]:
            with self.subTest(current=current), patch.object(titles, 'call') as call:
                call.side_effect = [{'result': {'agents': [original]}},
                                    {'result': {'pane': current}}, {}, {}]
                with patch.object(titles, 'saved_titles', return_value={
                        ('codex', 'old'): 'Saved title'}):
                    titles.sync()
                writes = [c.args for c in call.call_args_list
                          if c.args[:2] not in [('agent', 'list'), ('pane', 'get')]]
                self.assertEqual(len(writes), expected_writes)
                if writes:
                    self.assertEqual(writes[0], ('pane', 'rename', 'w1:p1', 'Saved title'))
                    self.assertEqual(writes[1][:2], ('pane', 'report-metadata'))
                    self.assertIn('Saved title', writes[1])

    def test_standalone_codex_tab_tracks_renames_and_releases_on_exit_or_move(self):
        terminal = dict(address='t4', state='live', status={'app': 'codex'}, title='First task')
        managed = {'ovis.tab': 'First task', titles.AUTO_TAB: 'First task'}
        self.assertEqual(titles.tab_update(terminal), managed)
        terminal['labels'] = managed
        self.assertEqual(titles.tab_update(terminal), {})
        terminal['title'] = 'Next task'
        self.assertEqual(titles.tab_update(terminal),
                         {'ovis.tab': 'Next task', titles.AUTO_TAB: 'Next task'})
        for change in [dict(status=None), dict(status={'app': 'vim'}),
                       dict(labels={**managed, 'herdr.space': 'workspace'})]:
            self.assertEqual(titles.tab_update({**terminal, **change}),
                             {'ovis.tab': '', titles.AUTO_TAB: ''})
        terminal['labels'] = {**managed, 'ovis.tab': 'Manual'}
        self.assertEqual(titles.tab_update(terminal), {titles.AUTO_TAB: ''})

    def test_only_standalone_agent_tabs_get_titles(self):
        terminal = dict(state='live', status={'app': 'codex'}, title='New task')
        # Slug-named standalone terminals (e.g. agent-fork tabs) also track live titles.
        self.assertEqual(titles.tab_update({**terminal, 'name': 'fix-fork-tab'}),
                         {'ovis.tab': 'New task', titles.AUTO_TAB: 'New task'})
        for change in [dict(labels={'ovis.tab': 'Manual'}),
                       dict(labels={'herdr.tab': 'tab'}), dict(labels={'herdr.space': 's'}),
                       dict(status={'app': 'vim'}), dict(status=None), dict(title='Codex'),
                       dict(title='codex -- prompt'), dict(title='~/repo'), dict(title='')]:
            with self.subTest(change=change):
                self.assertEqual(titles.tab_update({**terminal, **change}), {})
        terminal['title'] = 'a' * 79 + '🚀'
        self.assertEqual(titles.tab_update(terminal)['ovis.tab'], 'a' * 79)

    def test_standalone_antigravity_tab_prefers_status_title_and_ignores_generic(self):
        terminal = dict(
            address='t9', state='live',
            status={'app': 'antigravity', 'state': 'blocked', 'title': 'Add EGM support'},
            title='⚑ 1 needs you · Add EGM support',
        )
        managed = {'ovis.tab': 'Add EGM support', titles.AUTO_TAB: 'Add EGM support'}
        self.assertEqual(titles.tab_update(terminal), managed)
        terminal['labels'] = managed
        self.assertEqual(titles.tab_update(terminal), {})
        # Falls back to terminal.title when status.title is absent, and accepts app='agy'.
        fallback = dict(address='t10', state='live', status={'app': 'agy'}, title='Fallback title')
        self.assertEqual(titles.tab_update(fallback),
                         {'ovis.tab': 'Fallback title', titles.AUTO_TAB: 'Fallback title'})
        # Generic or command-like titles are ignored, and exit/workspace releases the label.
        for change in [dict(status={'app': 'antigravity', 'title': 'Antigravity'}),
                       dict(status={'app': 'antigravity'}, title='agy --resume'),
                       dict(status={'app': 'antigravity'}, title='antigravity --help'),
                       dict(status=None),
                       dict(labels={**managed, 'herdr.space': 'workspace'})]:
            with self.subTest(change=change):
                self.assertEqual(titles.tab_update({**terminal, **change}),
                                 {'ovis.tab': '', titles.AUTO_TAB: ''})

    def test_all_five_agents_sync_standalone_tabs_and_filter_generic_titles(self):
        for app, generic, cmd in [
            ('agy', 'agy', 'agy --resume'),
            ('antigravity', 'Antigravity', 'antigravity --help'),
            ('claude', 'Claude Code', 'claude --resume'),
            ('claude-code', 'claude-code', 'claude-code --print'),
            ('codex', 'Codex', 'codex -- prompt'),
            ('opencode', 'OpenCode', 'opencode --session s1'),
            ('pi', 'pi', 'pi --continue'),
        ]:
            with self.subTest(app=app):
                base = dict(address='t11', state='live', status={'app': app})
                self.assertEqual(
                    titles.tab_update({**base, 'title': f'Task for {app}'}),
                    {'ovis.tab': f'Task for {app}', titles.AUTO_TAB: f'Task for {app}'},
                )
                self.assertEqual(titles.tab_update({**base, 'title': generic}), {})
                self.assertEqual(titles.tab_update({**base, 'title': cmd}), {})
        # Pi bare glyph, Claude spinner/idle prefixes, and OpenCode records.
        self.assertEqual(titles.tab_update(dict(address='t12', state='live',
                                                status={'app': 'pi'}, title='π')), {})
        self.assertEqual(titles.tab_update(dict(address='t13', state='live',
                                                status={'app': 'claude-code'},
                                                title='✳ Claude Code')), {})
        self.assertEqual(titles.tab_update(dict(address='t13', state='live',
                                                status={'app': 'claude-code'},
                                                title='✳ Fix login bug')),
                         {'ovis.tab': 'Fix login bug', titles.AUTO_TAB: 'Fix login bug'})
        opencode = dict(address='t14', state='live', status=None,
                        records={'ses_1': {'app': 'opencode', 'state': 'working'}},
                        title='Refactor cache')
        self.assertEqual(titles.tab_update(opencode),
                         {'ovis.tab': 'Refactor cache', titles.AUTO_TAB: 'Refactor cache'})
        # Pi running without an OSC 7501 status report falls back to foreground.
        for fg in [{'name': 'pi'}, {'name': 'node', 'argv': ['node', '/usr/local/bin/pi']}]:
            pi_fg = dict(address='t15', state='live', status=None, records=None,
                         foreground=fg, title='π - Investigate cache')
            self.assertEqual(titles.tab_update(pi_fg),
                             {'ovis.tab': 'π - Investigate cache',
                              titles.AUTO_TAB: 'π - Investigate cache'})

    @patch.object(titles.shutil, 'which', return_value='/bin/hc')
    def test_core_rechecks_before_writing_only_local_changed_tabs(self, _which):
        first = dict(address='t1', state='live', status={'app': 'codex'}, title='Old')
        second = {**first, 'address': 't2'}
        remote = {**first, 'address': 'elsewhere/t3'}
        with patch.object(titles, 'core_call', side_effect=[
                {'value': None}, {'terminals': [first, second, remote]},
                {**first, 'labels': {'ovis.tab': 'Manual'}}, {**second, 'title': 'New'}, {}
        ]) as rpc:
            titles.sync_core()
        self.assertEqual(rpc.call_args_list, [
            call('doc.get', name='herdr-app'), call('terminal.list'),
            call('terminal.get', terminal='t1'), call('terminal.get', terminal='t2'),
            call('terminal.label', terminal='t2',
                 labels={'ovis.tab': 'New', titles.AUTO_TAB: 'New'})])

    def test_core_is_optional_and_skips_app_layouts(self):
        for installed in [None, '/bin/hc']:
            with patch.object(titles.shutil, 'which', return_value=installed), \
                    patch.object(titles, 'core_call', return_value={'value': {}}) as rpc:
                titles.sync_core()
                self.assertEqual(rpc.call_count, int(bool(installed)))

    def test_core_events_skip_idle_echoes_and_replayed_changes(self):
        terminal = dict(address='t1', state='live', status={'app': 'codex'}, title='One',
                        labels={'ovis.tab': 'One', titles.AUTO_TAB: 'One'})

        def event(seq, kind, data, **extra):
            return dict(method='event', params=dict(seq=seq, terminal='t1',
                                                    type=kind, data=data, **extra))

        messages = [
            dict(terminals=[terminal], seq=1),
            dict(method='heartbeat', params={}),
            event(2, 'status', {'status': {'app': 'codex', 'state': 'working'}}),
            event(3, 'title', {'title': 'Remote'}, machine='remote'),
            event(4, 'title', {'title': 'Two'}),
            event(5, 'labels', {'labels': {'ovis.tab': 'Two', titles.AUTO_TAB: 'Two'}}),
            dict(method='missed', params=dict(terminals=[terminal], seq=9)),
            event(8, 'title', {'title': 'Stale'}),
            event(10, 'status', {'status': None}),
            event(11, 'removed', {}),
            event(12, 'title', {'title': 'Closed'}),
        ]
        with patch.object(titles, 'core_call', return_value={'value': None}) as rpc, \
                patch.object(titles, 'update_core_tab') as update, \
                patch.object(titles.shutil, 'which', return_value='hc'):
            titles.core_events(map(json.dumps, messages))
        self.assertEqual(update.call_args_list, [call('t1'), call('t1')])
        self.assertEqual(rpc.call_args_list, [call('doc.get', name='herdr-app')] * 4)

    def test_core_events_follow_antigravity_status_title_without_prefix_churn(self):
        terminal = dict(
            address='t9', state='live',
            status={'app': 'antigravity', 'state': 'working', 'title': 'One'},
            title='One',
            labels={'ovis.tab': 'One', titles.AUTO_TAB: 'One'},
        )

        def event(seq, kind, data):
            return dict(method='event', params=dict(seq=seq, terminal='t9', type=kind, data=data))

        messages = [
            dict(terminals=[terminal], seq=1),
            event(2, 'status', {'status': {'app': 'antigravity', 'state': 'blocked', 'title': 'One'}}),
            event(3, 'title', {'title': '⚑ 1 needs you · One'}),
            event(4, 'status', {'status': {'app': 'antigravity', 'state': 'working', 'title': 'Two'}}),
        ]
        with patch.object(titles, 'core_call', return_value={'value': None}) as rpc, \
                patch.object(titles, 'update_core_tab') as update, \
                patch.object(titles.shutil, 'which', return_value='hc'):
            titles.core_events(map(json.dumps, messages))
        self.assertEqual(update.call_args_list, [call('t9')])
        self.assertEqual(rpc.call_args_list, [call('doc.get', name='herdr-app')] * 2)

    def test_core_events_ignore_claude_spinner_and_track_opencode_records(self):
        claude = dict(
            address='t13', state='live',
            status={'app': 'claude-code', 'state': 'working'},
            title='✳ Fix login bug',
            labels={'ovis.tab': 'Fix login bug', titles.AUTO_TAB: 'Fix login bug'},
        )
        opencode = dict(address='t14', state='live', status=None, records=None, title='Refactor cache')

        def event(seq, term, kind, data):
            return dict(method='event', params=dict(seq=seq, terminal=term, type=kind, data=data))

        messages = [
            dict(terminals=[claude, opencode], seq=1),
            event(2, 't13', 'title', {'title': '⠋ Fix login bug'}),
            event(3, 't13', 'title', {'title': '⠙ Fix login bug'}),
            event(4, 't14', 'status', {'status': None, 'records': {'ses_1': {'app': 'opencode', 'state': 'working'}}}),
            event(5, 't14', 'status', {'status': None, 'records': None}),
        ]
        with patch.object(titles, 'core_call', return_value={'value': None}) as rpc, \
                patch.object(titles, 'update_core_tab') as update, \
                patch.object(titles.shutil, 'which', return_value='hc'):
            titles.core_events(map(json.dumps, messages))
        self.assertEqual(update.call_args_list, [call('t14')])
        self.assertEqual(rpc.call_args_list, [call('doc.get', name='herdr-app')] * 2)

    def test_classic_subscribes_before_sync_and_skips_unchanged_metadata(self):
        pane = dict(agent('codex', 'id'), label='Current', title='Current')
        events = [{'result': {'type': 'subscription_started'}},
                  {'data': {'type': 'pane_updated', 'pane': pane}}]
        with patch.object(titles.socket, 'socket') as sock, \
                patch.object(titles, 'call') as cli, \
                patch.object(titles, 'saved_titles', return_value={('codex', 'id'): 'Current'}):
            client = sock.return_value.__enter__.return_value
            client.makefile.return_value = io.StringIO(''.join(json.dumps(e) + '\n' for e in events))
            cli.side_effect = [{'result': {'agents': []}}, {'result': {'pane': pane}}]
            with self.assertRaises(ConnectionError):
                titles.watch_herdr()
            request = json.loads(client.sendall.call_args.args[0])
            self.assertEqual(request['method'], 'events.subscribe')
            self.assertEqual(cli.call_args_list, [call('agent', 'list'), call('pane', 'get', 'w1:p1')])

    def test_help_never_contacts_herdr_or_reads_sessions(self):
        with patch.object(sys, 'argv', [str(SCRIPT), '--help']), \
                patch('subprocess.run', side_effect=AssertionError('help must be inert')), \
                patch.object(Path, 'open', side_effect=AssertionError('no session reads')), \
                patch('sys.stdout'), self.assertRaises(SystemExit) as result:
            runpy.run_path(str(SCRIPT), run_name='__main__')
        self.assertEqual(result.exception.code, 0)


if __name__ == '__main__':
    unittest.main()
