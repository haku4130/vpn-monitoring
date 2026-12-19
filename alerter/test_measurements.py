import json
import time
from unittest import mock

import alerter

SRC = {'name': 'РФ', 'host': 'x', 'interval_seconds': 300}
CFG = {'sources': {'ip': {'name': 'ctl-host', 'host': 'y', 'interval_seconds': 300}, 'ip_ru': SRC}, 'mass_outage_ratio': 0.4}


def cycle(ru, local=None):
    with mock.patch.object(alerter, 'scrape', lambda s: ru if s is SRC else local):
        return alerter.run_cycle(dict(CFG), {'checks': {}})[1]


def test_mass_outage_still_lists_every_location():
    ru = {('Л%d' % i, 'a:1'): {'status': 0.0, 'latency': 0.0} for i in range(9)}
    ru['Л9', 'a:1'] = {'status': 1.0, 'latency': 120.0}
    data = alerter.measurements(cycle(ru), 5.0)
    assert (data['ts'], data['ip']['ru'], data['ip']['interval']) == (5.0, True, 300)
    assert len(data['ip']['locations']) == 10
    assert data['ip']['locations']['Л0'] == [0.0, 0.0] and data['ip']['locations']['Л9'] == [1.0, 120.0]


def test_fallback_checker_is_marked():
    data = alerter.measurements(cycle(None, {('Л', 'a:1'): {'status': 1.0, 'latency': 1.0}}), 5.0)
    assert data['ip']['ru'] is False


def test_both_checkers_silent():
    assert alerter.measurements(cycle(None, None), 5.0) == {'ts': 5.0, 'ip': None, 'web': {}}


def test_web_results_are_recorded():
    cfg = dict(CFG, bot_env='/nope', web_checks={'checks': [{'label': 'Кабинет', 'url': 'https://x/'}]})
    summary = {}
    with mock.patch.object(alerter.subprocess, 'run') as run:
        run.return_value = mock.Mock(returncode=28, stdout=b'\n000')
        alerter.web_cycle(cfg, {'checks': {}}, [], summary)
    assert summary['web'] == {'Кабинет': {'ok': False, 'detail': 'не ответил за отведённое время'}}


def test_write_failure_does_not_raise(tmp_path):
    good = tmp_path / 'm.json'
    assert alerter.write_measurements(str(good), {'ts': time.time()}) is True
    assert json.loads(good.read_text())['ts'] and good.stat().st_mode & 0o777 == 0o644
    assert alerter.write_measurements(str(tmp_path / 'нет' / 'm.json'), {}) is False


def test_main_writes_measurements_before_telegram(tmp_path, monkeypatch):
    path = tmp_path / 'm.json'
    order = []

    class Stop(BaseException):
        pass

    def stop(*_):
        raise Stop

    monkeypatch.setattr(alerter, 'load_json', lambda p, d: dict(CFG, measurements_path=str(path)) if p == alerter.CONFIG_PATH else d)
    monkeypatch.setattr(alerter, 'run_cycle', lambda cfg, state: ([('down', 'loc:Л', 'x')], {'web': {}}))
    monkeypatch.setattr(alerter, 'send_telegram', lambda *a, **k: order.append(path.exists()) or True)
    monkeypatch.setattr(alerter, 'save_state', lambda s: None)
    monkeypatch.setattr(alerter.time, 'sleep', stop)
    try:
        alerter.main([])
    except Stop:
        pass
    assert order == [True]


def test_broken_measurements_do_not_stop_telegram(tmp_path, monkeypatch):
    sent = []

    class Stop(BaseException):
        pass

    def stop(*_):
        raise Stop
    monkeypatch.setattr(alerter, 'load_json', lambda p, d: dict(CFG, measurements_path=str(tmp_path / 'm')) if p == alerter.CONFIG_PATH else d)
    monkeypatch.setattr(alerter, 'run_cycle', lambda cfg, state: ([('down', 'loc:Л', 'x')], {'ip_source': {'ru': True}, 'locations': {'битый': 1}}))
    monkeypatch.setattr(alerter, 'send_telegram', lambda cfg, text, *a, **k: sent.append(text) or True)
    monkeypatch.setattr(alerter, 'save_state', lambda s: None)
    monkeypatch.setattr(alerter.time, 'sleep', stop)
    try:
        alerter.main([])
    except Stop:
        pass
    assert len(sent) == 1
