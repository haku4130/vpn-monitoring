import alerter
import summary

NOW = 1_797_000_000.0


def run(tmp_path, text, state=None):
    path = tmp_path / 'heartbeat'
    if text is not None:
        path.write_text(text)
    state, events = state or {'checks': {}}, []
    alerter.duty_check({'duty_heartbeat': {'path': str(path), 'max_age': 300}}, state, events, NOW)
    return events, state


def test_fresh_mark_is_silent(tmp_path):
    assert run(tmp_path, '%d\n' % (NOW - 290))[0] == []


def test_old_or_missing_mark_is_alert_at_once(tmp_path):
    events, state = run(tmp_path, '%d\n' % (NOW - 420))
    assert [(e[0], e[1]) for e in events] == [('down', 'duty:heartbeat')] and '7 мин' in events[0][2]
    assert run(tmp_path, '%d\n' % NOW, state)[0][0][0] == 'up'
    for broken in (None, 'мусор'):
        (tmp_path / 'heartbeat').unlink(missing_ok=True)
        assert run(tmp_path, broken)[0][0][0] == 'down'


def test_not_configured(tmp_path):
    state, events = {'checks': {'duty:heartbeat': {'fails': 5, 'alerted': True}}}, []
    alerter.duty_check({}, state, events, NOW)
    assert events == [] and state['checks'] == {}


def test_name():
    assert summary.pretty('duty:heartbeat') == 'Дежурный на ctl-host'
