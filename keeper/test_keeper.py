import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

from keeper import keeper as k

NOW = 1_000_000.0
P = {4447, 4448}
DEPLOY = Path(__file__).parent.parent / 'deploy' / 'keeper'


def d(state='running', listening=P, prev=None, hold=False, expected=P):
    return k.decide(state, expected, listening, prev or {}, NOW, hold)


def test_parse_binds():
    text = ' bind :4447\n  bind 127.0.0.1:80,*:443 ssl crt /x.pem\n bind unix@/run/a.sock\n# bind :9999\n'
    assert k.parse_binds(text) == {4447, 80, 443}


def test_parse_listening_takes_only_listen_state():
    text = ('  sl  local_address rem_address   st\n'
            '   0: 00000000:115F 00000000:0000 0A 00000000:00000000\n'
            '   1: 0100007F:1160 00000000:0000 01 00000000:00000000\n')
    assert k.parse_listening(text) == {4447}


def test_parse_listening_ipv6():
    text = '   0: 00000000000000000000000000000000:115F 00000000000000000000000000000000:0000 0A 0:0\n'
    assert k.parse_listening(text) == {4447}


def test_healthy():
    r = d(prev={'bad_runs': 1})
    assert (r['state'], r['action'], r['bad_runs']) == ('ok', None, 0)


def test_stopped_is_started_at_once():
    for state in ('exited', 'created'):
        r = d(state)
        assert (r['state'], r['action'], r['attempts']) == ('recovering', 'start', [NOW])


def test_silent_container_restarts_on_second_run():
    first = d(listening={22})
    assert (first['state'], first['action'], first['bad_runs']) == ('recovering', None, 1)
    second = d(listening={22}, prev=first)
    assert (second['action'], second['attempts'], second['bad_runs']) == ('restart', [NOW], 0)


def test_partial_ports_is_degraded_without_action():
    r = d(listening={4447}, prev={'bad_runs': 5})
    assert (r['state'], r['action']) == ('degraded', None)
    assert '4448' in r['detail']


def test_unknown_ports_never_restart():
    assert d(expected=set(), listening=set(), prev={'bad_runs': 5})['action'] is None


def test_gives_up_after_three_and_resumes_after_an_hour():
    r = d('exited', prev={'attempts': [NOW - 300, NOW - 200, NOW - 100]})
    assert (r['state'], r['action'], len(r['attempts'])) == ('gave_up', None, 3)
    r = d('exited', prev={'attempts': [NOW - 3601, NOW - 200, NOW - 100]})
    assert (r['state'], r['action'], len(r['attempts'])) == ('recovering', 'start', 3)


def test_future_attempts_are_dropped():
    r = d('exited', prev={'attempts': [NOW + 9999] * 3})
    assert (r['action'], r['attempts']) == ('start', [NOW])


def test_hold_blocks_action():
    r = d('exited', hold=True)
    assert (r['state'], r['action'], r['attempts']) == ('hold', None, [])


def test_states_we_do_not_touch():
    for state, name in (('missing', 'missing'), ('docker_down', 'docker_down'), ('paused', 'blocked'),
                        ('restarting', 'blocked'), ('что-то новое', 'blocked')):
        r = d(state, listening=set())
        assert (r['state'], r['action']) == (name, None)


# --- запуск

class FakeDocker:
    def __init__(self, status='exited', err='', rc=0, hang=False, active=True):
        self.status, self.err, self.rc, self.hang, self.active, self.calls = status, err, rc, hang, active, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        assert kw.get('timeout')
        if cmd[0] == 'systemctl':
            return SimpleNamespace(returncode=0 if self.active else 3, stdout='', stderr='')
        if self.hang:
            raise subprocess.TimeoutExpired(cmd, kw['timeout'])
        return SimpleNamespace(returncode=self.rc, stdout=self.status + '\n', stderr=self.err)

    @property
    def changes(self):
        return [c for c in self.docker if c[1] != 'inspect']

    @property
    def docker(self):
        return [c for c in self.calls if c[0] == 'docker']


def env(tmp_path, listening_hex='115F'):
    net = tmp_path / 'proc' / 'net'
    net.mkdir(parents=True)
    (net / 'tcp').write_text('  sl\n   0: 00000000:%s 00000000:0000 0A 0:0\n' % listening_hex)
    (net / 'tcp6').write_text('  sl\n')
    return k.Paths(status=tmp_path / 'run' / 'status.json', hold=tmp_path / 'hold', proc=tmp_path / 'proc')


CFG = {'container': 'zanity-exit-relay', 'ports': [4447]}


def test_starts_stopped_container_and_records_it(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    k.run_once(CFG, paths, NOW, run=docker)
    assert docker.changes == [['docker', 'start', 'zanity-exit-relay']]
    saved = json.loads(paths.status.read_text())
    assert saved['attempts'] == [NOW]
    assert saved['last_action'] == {'ts': NOW, 'action': 'start', 'ok': True, 'error': ''}


def test_limit_survives_between_runs(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    for i in range(6):
        result = k.run_once(CFG, paths, NOW + i * 60, run=docker)
    assert len(docker.changes) == 3 and result['state'] == 'gave_up'


def test_dry_run_changes_nothing(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    assert k.run_once(CFG, paths, NOW, run=docker, dry=True)['action'] == 'start'
    assert docker.changes == [] and not paths.status.exists()


def test_docker_timeout_is_docker_down(tmp_path):
    docker = FakeDocker(hang=True)
    assert k.run_once(CFG, env(tmp_path), NOW, run=docker)['state'] == 'docker_down'
    assert docker.changes == []


def test_missing_differs_from_docker_down():
    assert k.docker_state('x', run=FakeDocker(rc=1, err='Error: No such object: x')) == 'missing'
    assert k.docker_state('x', run=FakeDocker(rc=1, err='Cannot connect to the Docker daemon')) == 'docker_down'


def test_hold_expires(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    paths.hold.touch()
    os.utime(paths.hold, (NOW - 7100, NOW - 7100))
    assert k.run_once(CFG, paths, NOW, run=docker)['state'] == 'hold' and docker.changes == []
    os.utime(paths.hold, (NOW - 7201, NOW - 7201))
    assert k.run_once(CFG, paths, NOW, run=docker)['action'] == 'start'


def test_broken_state_file_starts_clean(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    paths.status.parent.mkdir()
    for broken in ('{"attempts": [', '[]', '{"attempts": "x", "bad_runs": null}'):
        paths.status.write_text(broken)
        assert k.run_once(CFG, paths, NOW, run=docker)['attempts'] == [NOW]


def test_no_action_when_attempt_cannot_be_saved(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    paths.status.parent.write_text('файл вместо каталога')
    k.run_once(CFG, paths, NOW, run=docker)
    assert docker.changes == []


def test_ports_come_from_haproxy_cfg(tmp_path):
    cfg_file = tmp_path / 'haproxy.cfg'
    cfg_file.write_text('frontend a\n bind :4447\n')
    cfg = {'container': 'zanity-exit-relay', 'haproxy_cfg': str(cfg_file)}
    assert k.run_once(cfg, env(tmp_path), NOW, run=FakeDocker('running'))['state'] == 'ok'
    cfg_file.unlink()
    assert k.run_once(cfg, k.Paths(tmp_path / 's.json', tmp_path / 'h', tmp_path / 'proc'), NOW,
                      run=FakeDocker('running'))['state'] == 'degraded'


def test_works_without_ipv6(tmp_path):
    paths = env(tmp_path)
    (paths.proc / 'net' / 'tcp6').unlink()
    assert k.run_once(CFG, paths, NOW, run=FakeDocker('running'))['state'] == 'ok'


def test_failed_start_is_recorded(tmp_path):
    paths = env(tmp_path)

    def docker(cmd, **kw):
        failed = cmd[1] == 'start'
        return SimpleNamespace(returncode=int(failed), stdout='exited\n', stderr='port is already allocated\n')

    k.run_once(CFG, paths, NOW, run=docker)
    saved = json.loads(paths.status.read_text())
    assert saved['last_action'] == {'ts': NOW, 'action': 'start', 'ok': False, 'error': 'port is already allocated'}


def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / 'cfg.json'
    assert k.main(['--config', str(cfg)]) == 2
    cfg.write_text(json.dumps(CFG))
    args = ['--config', str(cfg), '--status-file', str(tmp_path / 'status.json')]
    for state, check_code in (('ok', 0), ('gave_up', 1)):
        monkeypatch.setattr(k, 'run_once', lambda *a, **kw: {'state': state, 'action': None})
        assert k.main(args) == 0
        assert k.main(args + ['--check']) == check_code
        assert json.loads(capsys.readouterr().out)['state'] == state


def test_log_line_only_on_change(tmp_path, capsys):
    paths = env(tmp_path)
    for status, lines in (('running', 1), ('running', 0), ('exited', 1), ('running', 1)):
        k.run_once(CFG, paths, NOW, run=FakeDocker(status))
        assert len(capsys.readouterr().out.splitlines()) == lines


def test_hold_makes_no_docker_calls(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('exited')
    paths.hold.touch()
    os.utime(paths.hold, (NOW, NOW))
    k.run_once(CFG, paths, NOW, run=docker)
    assert docker.docker == []


def test_stopped_docker_is_not_woken_up(tmp_path):
    # любой вызов docker CLI через docker.socket поднял бы остановленный dockerd со всеми контейнерами
    docker = FakeDocker('exited', active=False)
    assert k.run_once(CFG, env(tmp_path), NOW, run=docker)['state'] == 'docker_down'
    assert docker.docker == []


def test_replaced_ports_do_not_restart_live_relay(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('running')
    k.run_once(CFG, paths, NOW, run=docker)
    for i in range(1, 4):
        result = k.run_once({**CFG, 'ports': [4470]}, paths, NOW + i * 60, run=docker)
    assert result['state'] == 'degraded' and docker.changes == []


def test_silent_relay_restarts_after_it_was_ok(tmp_path):
    paths, docker = env(tmp_path), FakeDocker('running')
    k.run_once(CFG, paths, NOW, run=docker)
    (paths.proc / 'net' / 'tcp').write_text('  sl\n')
    for i in (1, 2):
        k.run_once(CFG, paths, NOW + i * 60, run=docker)
    assert docker.changes == [['docker', 'restart', 'zanity-exit-relay']]


def test_hold_from_the_future_expires(tmp_path):
    hold = tmp_path / 'hold'
    hold.touch()
    os.utime(hold, (NOW + 5, NOW + 5))
    assert k.hold_active(hold, NOW)
    os.utime(hold, (NOW + 30 * 86400, NOW + 30 * 86400))
    assert not k.hold_active(hold, NOW)


def test_odd_bytes_in_haproxy_cfg(tmp_path):
    cfg_file = tmp_path / 'haproxy.cfg'
    cfg_file.write_bytes(b'# \xff\xfe\n bind :4447\n')
    assert k.expected_ports({'haproxy_cfg': str(cfg_file)}) == {4447}


def test_shipped_configs():
    assert json.loads((DEPLOY / 'relay.json').read_text()) == {
        'container': 'zanity-exit-relay', 'haproxy_cfg': '/opt/zanity-exit-relay/haproxy.cfg'}
    assert json.loads((DEPLOY / 'mask-exit-4.json').read_text()) == {
        'container': 'zanity-mask-exit-4', 'ports': [9443]}
