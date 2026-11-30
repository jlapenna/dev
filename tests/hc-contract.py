#!/usr/bin/env python3
"""Snapshot of the herdr-core (hc) API surface that agent-fork depends on.

agent-fork talks to hc's JSON-RPC API (`terminal.run`) and its CLI. The tests
fake hc, and a fake that invents fields hides real bugs (#26: the fake
reported `first_message.sent` for plain argv launches, which real hc never
does). The fake validates every request and reply against this snapshot, and
`--check` compares the snapshot with the installed hc's OpenRPC document.

  python3 tests/hc-contract.py --check    # compare with installed hc; skip without it
  python3 tests/hc-contract.py --update   # rewrite the snapshot from installed hc
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

SNAPSHOT = Path(__file__).parent / 'fixtures' / 'hc-api.json'
METHODS = ('terminal.run', 'terminal.send')
SCHEMAS = ('RunResult', 'FirstMessage', 'SendResult')


def live():
    req = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'rpc.discover'})
    out = subprocess.run(['hc', 'connect', '--json'], input=req + '\n',
                         capture_output=True, text=True, timeout=20).stdout
    for line in out.splitlines():
        try:
            doc = json.loads(line).get('result')
        except ValueError:
            continue
        if isinstance(doc, dict) and 'methods' in doc:
            break
    else:
        sys.exit('hc returned no OpenRPC document')
    methods = {m['name']: m for m in doc['methods']}
    schemas = doc['components']['schemas']
    return {
        'hc_version': doc['info']['version'],
        'methods': {
            name: {
                # The description carries delivery rules the fake models (for
                # example: first_message is reported only for template runs).
                'description': methods[name].get('description', ''),
                'params': sorted(p['name'] for p in methods[name]['params']),
                'errors': sorted(e['message'] for e in methods[name].get('errors', [])),
            } for name in METHODS},
        'schemas': {name: sorted(schemas[name]['properties']) for name in SCHEMAS},
    }


def shape(doc):
    return {k: v for k, v in doc.items() if k != 'hc_version'}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else '--check'
    if mode == '--update':
        SNAPSHOT.write_text(json.dumps(live(), indent=2) + '\n')
        print(f'wrote {SNAPSHOT}')
        return
    if mode != '--check':
        sys.exit(__doc__)
    if not shutil.which('hc'):
        print('SKIP: hc is not installed; the snapshot cannot be compared here')
        return
    want, got = json.loads(SNAPSHOT.read_text()), live()
    if shape(want) != shape(got):
        sys.exit(f'hc {got["hc_version"]} API differs from the snapshot '
                 f'(hc {want["hc_version"]}). Review agent-fork against the change, then '
                 f'run: python3 tests/hc-contract.py --update')
    print(f'PASS: hc {got["hc_version"]} matches the agent-fork API snapshot')


if __name__ == '__main__':
    main()
