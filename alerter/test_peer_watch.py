import unittest

import alerter

STDOUT = """host front-1
uptime 100
ens3 rx 1 tx 2
peer 46.138.1.1 3455 8 0
peer 46.138.2.2 3459 7 0
peer 91.79.3.3 443 5 0
peer 192.0.2.51 3455 8 8
peer 203.0.113.10 4447 300 300
peer 95.24.1.1 3443 1 0
"""


def cfg(**pw):
    base = {"min_dead_ips": 3, "dead_ratio": 0.5, "ignore_ips": ["203.0.113.10"], "failures_before_alert": 2}
    base.update(pw)
    return {"peer_watch": base, "failures_before_alert": 3}


class ParseTest(unittest.TestCase):
    def test_peers_parsed(self):
        d = alerter._parse_counters(STDOUT)
        self.assertEqual(d["ifaces"], {"ens3": [1, 2]})
        self.assertIn(("46.138.1.1", 3455, 8, 0), d["peers"])

    def test_old_output_has_no_peers_key(self):
        d = alerter._parse_counters("uptime 1\nens3 rx 1 tx 2\n")
        self.assertNotIn("peers", d)


class StatsTest(unittest.TestCase):
    def test_dead_live_ignore_and_single_conn(self):
        peers = alerter._parse_counters(STDOUT)["peers"]
        dead, live = alerter.peer_block_stats(peers, {"203.0.113.10"})
        # одиночное соединение без данных (95.24.1.1) — обычный только что открытый сокет, не считаем
        self.assertEqual(dead, ["46.138.1.1", "46.138.2.2", "91.79.3.3"])
        self.assertEqual(live, ["192.0.2.51"])

    def test_ports_filter(self):
        peers = alerter._parse_counters(STDOUT)["peers"]
        dead, live = alerter.peer_block_stats(peers, set(), ports={443})
        self.assertEqual((dead, live), (["91.79.3.3"], []))

    def test_data_on_one_port_makes_ip_live(self):
        dead, live = alerter.peer_block_stats([("1.2.3.4", 443, 5, 0), ("1.2.3.4", 3442, 2, 1)])
        self.assertEqual((dead, live), ([], ["1.2.3.4"]))


class CheckTest(unittest.TestCase):
    def run_cycles(self, c, stdout, n):
        state, events = {"checks": {}}, []
        for _ in range(n):
            cur = alerter._parse_counters(stdout)
            alerter.peer_watch_check("front-1", cur, c, state, events, {})
        return state, events

    def test_alert_after_two_bad_polls(self):
        state, events = self.run_cycles(cfg(), STDOUT, 1)
        self.assertEqual(events, [])
        state, events = self.run_cycles(cfg(), STDOUT, 2)
        self.assertEqual(len(events), 1)
        kind, key, detail = events[0]
        self.assertEqual((kind, key), ("down", "peers:front-1"))
        self.assertIn("3 из 4", detail)
        self.assertIn("46.138.x ×2", detail)
        self.assertNotIn("46.138.1.1", detail)  # IP клиентов в чат не уходят

    def test_no_alert_when_most_clients_live(self):
        stdout = STDOUT + "".join("peer 10.0.%d.1 3455 3 3\n" % i for i in range(10))
        _, events = self.run_cycles(cfg(), stdout, 3)
        self.assertEqual(events, [])

    def test_below_min_dead(self):
        _, events = self.run_cycles(cfg(min_dead_ips=5), STDOUT, 3)
        self.assertEqual(events, [])

    def test_disabled_without_config_or_peers(self):
        state, events = {"checks": {}}, []
        alerter.peer_watch_check("front-1", alerter._parse_counters(STDOUT), {}, state, events, {})
        alerter.peer_watch_check("front-1", alerter._parse_counters("uptime 1\nens3 rx 1 tx 2\n"), cfg(), state, events, {})
        self.assertEqual((events, state["checks"]), ([], {}))

    def test_skip_node(self):
        _, events = self.run_cycles(cfg(skip_nodes=["front-1"]), STDOUT, 3)
        self.assertEqual(events, [])

    def test_skip_node_forgets_open_alert(self):
        # 2026-11-25: ноду добавили в skip_nodes при открытой тревоге — она висела в сводке вечно
        state, events = self.run_cycles(cfg(), STDOUT, 2)
        self.assertTrue(state["checks"]["peers:front-1"]["alerted"])
        events.clear()
        alerter.peer_watch_check("front-1", alerter._parse_counters(STDOUT), cfg(skip_nodes=["front-1"]), state, events, {})
        self.assertNotIn("peers:front-1", state["checks"])
        self.assertEqual(events, [])

    def test_disabled_detector_forgets_open_alert(self):
        state, events = self.run_cycles(cfg(), STDOUT, 2)
        alerter.peer_watch_check("front-1", alerter._parse_counters(STDOUT), {}, state, events, {})
        self.assertNotIn("peers:front-1", state["checks"])


if __name__ == "__main__":
    unittest.main()
