"""Сторож реле: поднимает наш контейнер, если он упал или перестал слушать порты.

Запускается таймером systemd раз в минуту на сервере с реле. Только stdlib, Python 3.10+.
Состояния, ручная пауза и откат описаны в keeper/README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


MAX_ATTEMPTS = 3
WINDOW = 3600
BAD_RUNS = 2
HOLD_SECONDS = 2 * 3600
INSPECT_TIMEOUT = 15
ACTION_TIMEOUT = 60


@dataclass
class Paths:
    status: Path = Path('/run/zanity-keeper/status.json')
    hold: Path = Path('/run/zanity-keeper.hold')
    proc: Path = Path('/proc')


# --------------------------------------------------------------------------- чистая логика

def parse_binds(text: str) -> set[int]:
    """TCP-порты из строк bind конфига haproxy."""
    ports = set()
    for line in text.splitlines():
        bind = re.match(r'\s*bind\s+(\S+)', line)
        for address in bind[1].split(',') if bind else ():
            port = re.search(r':(\d+)$', address)
            if port:
                ports.add(int(port[1]))
    return ports


def parse_listening(text: str) -> set[int]:
    """Порты в состоянии LISTEN из /proc/net/tcp или tcp6."""
    rows = (line.split() for line in text.splitlines())
    return {int(row[1].rsplit(':', 1)[1], 16) for row in rows if len(row) > 3 and row[3] == '0A'}


def recent_attempts(prev: dict, now: float) -> list[float]:
    """Подъёмы за последний час. Записи из будущего остаются после перевода часов назад, их отбрасываем."""
    saved = prev.get('attempts')
    if not isinstance(saved, list):
        return []
    return [ts for ts in saved if isinstance(ts, (int, float)) and now - WINDOW <= ts <= now]


def saved_ports(prev: dict) -> set[int]:
    """Порты, которые слушались при последнем здоровом прогоне."""
    ports = prev.get('ok_ports')
    return {p for p in ports if isinstance(p, int)} if isinstance(ports, list) else set()


def decide(docker_state: str, expected: set[int], listening: set[int], prev: dict, now: float, hold: bool) -> dict:
    attempts = recent_attempts(prev, now)
    bad_runs = prev.get('bad_runs')
    bad_runs = bad_runs if isinstance(bad_runs, int) else 0
    ok_ports = saved_ports(prev)

    def result(state, detail='', action=None, bad_runs=0):
        return {'state': state, 'action': action, 'detail': detail, 'bad_runs': bad_runs,
                'attempts': attempts + [now] if action else attempts,
                'ok_ports': sorted(expected if state == 'ok' else ok_ports)}

    if hold:
        return result('hold', 'ручная пауза')
    if docker_state == 'docker_down':
        return result('docker_down', 'docker не отвечает')
    if docker_state == 'missing':
        return result('missing', 'контейнера нет')

    exhausted = len(attempts) >= MAX_ATTEMPTS
    if docker_state in ('exited', 'created'):
        detail = 'контейнер не запущен: %s' % docker_state
        return result('gave_up', detail) if exhausted else result('recovering', detail, 'start')
    if docker_state != 'running':
        return result('blocked', 'контейнер в состоянии %s' % docker_state)

    if not expected:
        return result('degraded', 'неизвестно, какие порты должны слушаться')
    silent = expected - listening
    if not silent:
        return result('ok')
    detail = 'не слушаются порты: %s' % ', '.join(map(str, sorted(silent)))
    # Порты молчат и при правке конфига, который ещё не перечитан: живое реле из-за неё не перезапускаем.
    if silent != expected or ok_ports & listening:
        return result('degraded', detail)
    bad_runs += 1
    if exhausted:
        return result('gave_up', detail, bad_runs=bad_runs)
    if bad_runs < BAD_RUNS:
        return result('recovering', detail, bad_runs=bad_runs)
    return result('recovering', detail, 'restart')


# --------------------------------------------------------------------------- сервер

def docker_state(container: str, run=subprocess.run) -> str:
    try:
        # Через docker.socket любой вызов docker запустил бы остановленный для работ dockerd.
        if run(['systemctl', 'is-active', '--quiet', 'docker.service'],
               capture_output=True, text=True, timeout=INSPECT_TIMEOUT).returncode:
            return 'docker_down'
        out = run(['docker', 'inspect', '-f', '{{.State.Status}}', container],
                  capture_output=True, text=True, timeout=INSPECT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return 'docker_down'
    if out.returncode:
        return 'missing' if re.search('no such (object|container)', out.stderr, re.I) else 'docker_down'
    return out.stdout.strip()


def docker_action(action: str, container: str, run=subprocess.run) -> tuple[bool, str]:
    try:
        out = run(['docker', action, container], capture_output=True, text=True, timeout=ACTION_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, repr(e)
    return out.returncode == 0, out.stderr.strip()[:300]


def hold_active(path: Path, now: float) -> bool:
    try:
        return abs(now - path.stat().st_mtime) < HOLD_SECONDS
    except OSError:
        return False


def expected_ports(cfg: dict) -> set[int]:
    if 'ports' in cfg:
        return set(cfg['ports'])
    try:
        return parse_binds(Path(cfg['haproxy_cfg']).read_text(encoding='utf-8', errors='replace'))
    except OSError:
        return set()


def listening_ports(proc: Path) -> set[int]:
    ports = parse_listening((proc / 'net' / 'tcp').read_text())
    try:
        return ports | parse_listening((proc / 'net' / 'tcp6').read_text())
    except FileNotFoundError:  # IPv6 выключен
        return ports


def load_status(path: Path) -> dict:
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def save_status(path: Path, status: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(json.dumps(status, ensure_ascii=False))
        os.replace(tmp, path)
    except OSError as e:
        print('не записать %s: %s' % (path, e))
        return False
    return True


def run_once(cfg: dict, paths: Paths, now: float, run=subprocess.run, dry: bool = False) -> dict:
    container = cfg['container']
    prev = load_status(paths.status)
    hold = hold_active(paths.hold, now)
    result = decide('' if hold else docker_state(container, run), expected_ports(cfg),
                    listening_ports(paths.proc), prev, now, hold)
    if dry:
        return result

    action = result['action']
    status = {key: result[key] for key in ('state', 'detail', 'bad_runs', 'attempts', 'ok_ports')}
    status.update(ts=now, container=container, last_action=prev.get('last_action'))
    if action:
        status['last_action'] = {'ts': now, 'action': action, 'ok': None, 'error': ''}
    # Попытку записываем до команды: без записи не соблюсти предел подъёмов.
    if save_status(paths.status, status) and action:
        ok, error = docker_action(action, container, run)
        status['last_action'].update(ok=ok, error=error)
        save_status(paths.status, status)
        print('%s: %s; %s — %s' % (container, result['detail'], action, 'готово' if ok else 'ошибка: ' + error))
    elif result['state'] != prev.get('state'):
        print('%s: %s %s' % (container, result['state'], result['detail']))
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='сторож реле zanity')
    ap.add_argument('--config', type=Path, default=Path('/etc/zanity-keeper.json'))
    ap.add_argument('--status-file', type=Path, default=Paths.status)
    ap.add_argument('--check', action='store_true', help='показать решение, ничего не делая')
    args = ap.parse_args(argv)
    try:
        cfg = json.loads(args.config.read_text())
    except (OSError, ValueError) as e:
        print('конфиг %s не прочитан: %s' % (args.config, e), file=sys.stderr)
        return 2
    result = run_once(cfg, Paths(status=args.status_file), time.time(), dry=args.check)
    if args.check:
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['state'] == 'ok' else 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
