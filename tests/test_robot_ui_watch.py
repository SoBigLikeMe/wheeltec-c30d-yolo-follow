"""Exercise the WSL connection loop without a network or an SSH key."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='The watcher runs in WSL/Linux')
WATCHER = Path(__file__).resolve().parents[1] / 'ops/watch-robot-ui.sh'
UI = '127.0.0.1:8769:127.0.0.1:18769'
BT = '127.0.0.1:12345:127.0.0.1:12345'


def run_watcher(home, scenario, bluetooth=True):
    state = home / '.local/share/wheeltec-follow'
    state.mkdir(parents=True)
    (state / 'robot-tunnel-ed25519').touch()
    if bluetooth:
        (state / 'use-btf-ui').touch()
    if scenario == 'gateway':
        (state / 'use-console-gateway').touch()
    token = home / 'token'
    token.write_text('running')

    def stub(name, script):
        executable = home / name
        executable.write_text('#!/bin/bash\nset -eu\n' + script + '\n')
        executable.chmod(0o755)

    stub('wslpath', 'echo "$2"')
    stub('timeout', 'echo 192.0.2.10')  # No Windows DNS lookup.
    stub('ssh', '''
        action=connect
        while (( $# )); do
            case "$1" in
                -S) control=$2; shift ;;
                -O) action=$2; shift ;;
                -L) forward=$2; shift ;;
            esac
            shift
        done
        case "$action" in
            check) test -f "$control" ;;
            exit) echo "close $(basename "$control")" >> events; rm -f "$control" ;;
            connect)
                echo "$forward" >> events
                if [[ $SCENARIO == busy && $control == */ssh-robot-btf ]]; then exit 1; fi
                touch "$control" ;;
        esac
    ''')
    stub('curl', '''
        case "$SCENARIO:$*" in
            lease:*/healthz) echo '{"bf_shim":true,"view_only":true}' ;;
            lease:*|offline:*) exit 22 ;;
            *:*/status)
                echo '{"backend":"robot","view_only":false,"start_status":["boot"],"video":true,
                       "enabled":true,"control_ready":true,"sensors":{"aligned":true,"lidar":true}}' ;;
            *) exit 22 ;;
        esac
    ''')
    stub('sleep', '''
        echo tick >> ticks
        if [[ $SCENARIO == disconnect && $(wc -l < ticks) == 1 ]]; then
            rm "$HOME/.local/share/wheeltec-follow/ssh-robot-btf"
        fi
        if [[ $(wc -l < ticks) == 4 ]]; then echo done > token; fi
    ''')
    result = subprocess.run(
        ['bash', str(WATCHER), str(token), 'running'], cwd=home, timeout=10,
        env=dict(os.environ, HOME=str(home), PATH=f'{home}:/usr/bin:/bin', SCENARIO=scenario),
        check=True, text=True, capture_output=True,
    )
    return (home / 'events').read_text().splitlines(), result.stdout.splitlines()


def test_bluetooth_is_opt_in(tmp_path):
    assert run_watcher(tmp_path, 'normal', bluetooth=False) == ([UI], ['WHEELTEC_READY'])


def test_reconnect_only_lost_bluetooth_forward(tmp_path):
    assert run_watcher(tmp_path, 'disconnect') == ([UI, BT, BT], ['WHEELTEC_READY'])


def test_gateway_keeps_public_console_port_free_and_starts_both_tunnels(tmp_path):
    viewer = '127.0.0.1:18769:127.0.0.1:18769'
    assert run_watcher(tmp_path, 'gateway', bluetooth=False) == ([viewer, BT], ['WHEELTEC_READY'])


def test_busy_bluetooth_port_cannot_close_console(tmp_path):
    events, output = run_watcher(tmp_path, 'busy')
    assert events[0] == UI and len(events) > 2 and set(events[1:]) == {BT}
    assert output == ['WHEELTEC_READY']


def test_bluetooth_takeover_keeps_both_forwards(tmp_path):
    assert run_watcher(tmp_path, 'lease') == ([UI, BT], [])


def test_unreachable_console_only_recycles_its_own_forward(tmp_path):
    events, output = run_watcher(tmp_path, 'offline')
    assert events[:4] == [UI, BT, 'close ssh-robot-ui', UI]
    assert events.count(BT) == 1 and 'close ssh-robot-btf' not in events
    assert output == []
