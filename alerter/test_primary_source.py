import unittest
from unittest.mock import patch

import alerter

UP = {"status": 1, "latency": 100}
DOWN = {"status": 0, "latency": 0}
LOCAL = {"name": "ctl-host", "container": "c"}
RU = {"name": "node-f", "host": "203.0.113.13", "port": 2114}


def run(cfg, data):
    """data: {имя источника: ответ scrape}."""
    state, events = {"checks": {}}, []
    with patch.object(alerter, "scrape", lambda src: data.get(src["name"])):
        out = alerter.primary_source(cfg, "ip", state, events)
    return out, state, events


class PrimarySourceTest(unittest.TestCase):
    def test_ru_primary_with_local_hint(self):
        (src, d, other, local), state, _ = run({"sources": {"ip": LOCAL, "ip_ru": RU}},
                                              {"ctl-host": {("A", "x"): UP}, "node-f": {("A", "x"): DOWN}})
        self.assertIs(src, RU)
        self.assertEqual(d, {("A", "x"): DOWN})
        self.assertEqual(other, {("A", "x"): UP})
        self.assertFalse(state["checks"]["source:ip_ru"]["fails"])

    def test_fallback_to_local_when_ru_down(self):
        (src, d, other, _), state, _ = run({"sources": {"ip": LOCAL, "ip_ru": RU}}, {"ctl-host": {("A", "x"): UP}})
        self.assertIs(src, LOCAL)
        self.assertEqual(d, {("A", "x"): UP})
        self.assertIsNone(other)
        self.assertEqual(state["checks"]["source:ip_ru"]["fails"], 1)
        self.assertIn("тревоги идут по чекеру ctl-host", state["checks"]["source:ip_ru"]["last_detail"])

    def test_without_ru_config_behaves_as_before(self):
        (src, d, other, _), state, _ = run({"sources": {"ip": LOCAL}}, {"ctl-host": {("A", "x"): UP}})
        self.assertIs(src, LOCAL)
        self.assertIsNone(other)
        self.assertNotIn("source:ip_ru", state["checks"])


class HintTest(unittest.TestCase):
    def test_hints(self):
        self.assertEqual(alerter.hint_text(None, ("A", "x")), "")
        self.assertEqual(alerter.hint_text({}, ("A", "x")), "")
        self.assertIn("работает", alerter.hint_text({("A", "x"): UP}, ("A", "x")))
        self.assertIn("тоже не работает", alerter.hint_text({("A", "x"): DOWN}, ("A", "x")))


class RunCycleTest(unittest.TestCase):
    def test_location_alert_uses_ru_and_mentions_canada(self):
        cfg = {"sources": {"ip": dict(LOCAL, interval_seconds=300), "ip_ru": dict(RU, interval_seconds=300,
               failures_before_alert=1)}, "failures_before_alert": 1, "mass_outage_ratio": 0.9}
        locs_ru = {("A", "1.1.1.1"): DOWN, ("B", "2.2.2.2"): UP, ("C", "3.3.3.3"): UP}
        locs_ca = {("A", "1.1.1.1"): UP, ("B", "2.2.2.2"): UP, ("C", "3.3.3.3"): UP}
        state = {"checks": {}}
        sent = []
        with patch.object(alerter, "scrape", lambda src: {"node-f": locs_ru, "ctl-host": locs_ca}.get(src["name"])), \
                patch.object(alerter, "checker_errors", lambda src: None), \
                patch.object(alerter, "send_events", lambda cfg, ev, *a, **k: sent.extend(ev), create=True):
            events = []
            try:
                alerter.run_cycle(cfg, state)
            except Exception:
                pass  # остальные блоки цикла (YouTube, квоты…) в тесте не настроены
        st = state["checks"].get("loc:A")
        self.assertIsNotNone(st)
        self.assertTrue(st["alerted"])
        self.assertIn("снаружи РФ работает", st["last_detail"])
        self.assertFalse(state["checks"]["loc:B"]["alerted"])


if __name__ == "__main__":
    unittest.main()
