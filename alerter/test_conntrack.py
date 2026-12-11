import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import alerter
from summary import format_events

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "node" / "zanity-counters"
MAX = 262144


def out(count, mx=MAX, full=(0, 0), uptime=5000, peers=""):
    return ("host node-b\nuptime %d\nconntrack %d %d\nct_full %d %s\nens3 rx 1 tx 2\n%s"
            % (uptime, count, mx, full[0], full[1], peers))


PEERS = """peer 192.0.2.50 3455 9000 9000
peer 192.0.2.50 3442 500 500
peer 10.1.1.1 3461 40 40
peer 10.2.2.2 3443 30 30
peer 10.3.3.3 3450 30 30
peer 10.4.4.4 3443 20 0
peer 203.0.113.10 4447 99999 99999
peer 10.5.5.5 443 88888 88888
"""


def cfg(**ct):
    base = {"warn_percent": 70, "top_nodes": ["node-b", "node-f"], "top_ports": [3442, 3461], "top_n": 3}
    base.update(ct)
    return {"conntrack": base, "failures_before_alert": 3, "quota_poll_seconds": 600}


class Runner:
    def __init__(self, c=None, name="node-b"):
        self.c, self.name = cfg() if c is None else c, name
        self.state, self.events, self.summary = {"checks": {}}, [], {}

    def poll(self, stdout):
        self.events.clear()
        cur = alerter._parse_counters(stdout)
        alerter.conntrack_check(self.name, cur, self.c, self.state, self.events, self.summary)
        return list(self.events)


class ParseTest(unittest.TestCase):
    def test_conntrack_lines(self):
        d = alerter._parse_counters(out(16418, full=(126, "4106238.979856")))
        self.assertEqual(d["conntrack"], (16418, MAX))
        self.assertEqual(d["ct_full"], (126, 4106238.979856))

    def test_no_full_lines(self):
        self.assertEqual(alerter._parse_counters(out(1))["ct_full"], (0, 0.0))

    def test_old_script_has_no_conntrack(self):
        d = alerter._parse_counters("host x\nuptime 1\nens3 rx 1 tx 2\n")
        self.assertNotIn("conntrack", d)
        self.assertNotIn("ct_full", d)

    def test_top_sources_port_range_and_order(self):
        peers = alerter._parse_counters(out(1, peers=PEERS))["peers"]
        top = alerter.conntrack_top(peers, (3442, 3461), 3)
        # 443 и 4447 вне диапазона входов; одинаковые числа — по IP
        self.assertEqual(top, [("192.0.2.50", 9500), ("10.1.1.1", 40), ("10.2.2.2", 30)])


class ScriptTest(unittest.TestCase):
    """awk из zanity-counters по поддельному dmesg; остальной вывод скрипта зависит от машины."""

    def run_script(self, dmesg_text):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "dmesg"
            fake.write_text("#!/bin/sh\ncat <<'EOF'\n%sEOF\n" % dmesg_text)
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            env = dict(os.environ, PATH="%s:%s" % (d, os.environ["PATH"]))
            r = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=30)
        return [ln for ln in r.stdout.splitlines() if ln.startswith("ct_full")]

    def test_counts_and_last_timestamp(self):
        lines = self.run_script(
            "[    5.000001] eth0: link up\n"
            "[4106100.100000] nf_conntrack: nf_conntrack: table full, dropping packet\n"
            "[4106200.200000] net_ratelimit: 31 callbacks suppressed\n"
            "[4106238.979856] nf_conntrack: nf_conntrack: table full, dropping packet\n")
        self.assertEqual(lines, ["ct_full 2 4106238.979856"])
        self.assertEqual(alerter._parse_counters("uptime 1\ne rx 1 tx 1\n" + lines[0] + "\n")["ct_full"],
                         (2, 4106238.979856))

    def test_no_matches(self):
        self.assertEqual(self.run_script("[    5.000001] eth0: link up\n"), ["ct_full 0 0"])


class ThresholdTest(unittest.TestCase):
    def test_below_threshold_silent(self):
        r = Runner()
        self.assertEqual(r.poll(out(int(MAX * 0.69))), [])
        self.assertEqual(r.summary["conntrack"]["node-b"], (int(MAX * 0.69), MAX, False))

    def test_at_threshold_alerts_with_numbers_and_top(self):
        r = Runner()
        ev = r.poll(out(183501, peers=PEERS))  # 70.0 %
        self.assertEqual(len(ev), 1)
        kind, key, detail = ev[0]
        self.assertEqual((kind, key), ("down", "conntrack:node-b"))
        self.assertIn("183501 из 262144 (70%)", detail)
        self.assertIn("192.0.2.50 ×9500, 10.1.1.1 ×40, 10.2.2.2 ×30", detail)
        self.assertIn("3442–3461", detail)

    def test_top_only_on_entry_nodes(self):
        r = Runner(name="exit-1")
        _, _, detail = r.poll(out(200000, peers=PEERS))[0]
        self.assertNotIn("192.0.2.50", detail)

    def test_top_without_peers(self):
        _, _, detail = Runner().poll(out(200000))[0]
        self.assertIn("нет данных ss", detail)

    def test_custom_threshold_and_small_max(self):
        r = Runner(cfg(warn_percent=50))
        self.assertEqual(r.poll(out(32000, mx=65536)), [])
        self.assertEqual(r.poll(out(33000, mx=65536))[0][0], "down")


class DedupTest(unittest.TestCase):
    def test_one_alert_per_episode_then_recovery(self):
        r = Runner()
        self.assertEqual(r.poll(out(190000))[0][0], "down")
        self.assertEqual(r.poll(out(200000)), [])
        self.assertEqual(r.poll(out(190000)), [])
        ev = r.poll(out(100000))
        self.assertEqual([(k, key) for k, key, _ in ev], [("up", "conntrack:node-b")])
        self.assertIn("100000 из 262144 (38%)", ev[0][2])
        self.assertEqual(r.poll(out(100000)), [])
        self.assertEqual(r.poll(out(190000))[0][0], "down")  # новый эпизод

    def test_message_text(self):
        r = Runner()
        text = format_events(r.poll(out(190000)))
        self.assertTrue(text.startswith("🔴 <b>Проблема</b>\n• Таблица conntrack на node-b — 190000 из 262144 (72%)"))


class TableFullTest(unittest.TestCase):
    def test_fresh_line_alerts_even_below_threshold(self):
        r = Runner()
        self.assertEqual(r.poll(out(1000, full=(126, 4106238.9), uptime=4124757)), [])  # старый эпизод
        ev = r.poll(out(1000, full=(127, 4125000.5), uptime=4125357))
        self.assertEqual(ev[0][:2], ("down", "conntrack:node-b"))
        self.assertIn("table full", ev[0][2])
        self.assertEqual(r.summary["conntrack"]["node-b"][2], True)

    def test_same_last_line_not_fresh_and_recovers(self):
        r = Runner()
        self.assertEqual(r.poll(out(1000, full=(1, 3000.0), uptime=4100)), [])
        self.assertEqual(r.poll(out(1000, full=(2, 4500.0), uptime=4700))[0][0], "down")
        # ring buffer мог сдвинуться и строк стало меньше, но последняя та же — не свежая
        self.assertEqual(r.poll(out(1000, full=(1, 4500.0), uptime=5300))[0][0], "up")

    def test_first_poll_uses_window(self):
        # без прошлого замера «свежая» — не старше периода опроса
        self.assertEqual(Runner().poll(out(1000, full=(1, 4700.0), uptime=5000))[0][0], "down")
        self.assertEqual(Runner().poll(out(1000, full=(1, 4300.0), uptime=5000)), [])

    def test_after_reboot_any_line_is_fresh(self):
        r = Runner()
        r.poll(out(1000, full=(5, 900000.0), uptime=1000000))
        self.assertEqual(r.poll(out(1000, full=(1, 30.0), uptime=200))[0][0], "down")

    def test_after_reboot_without_lines_quiet(self):
        r = Runner()
        r.poll(out(1000, full=(5, 900000.0), uptime=1000000))
        self.assertEqual(r.poll(out(1000, uptime=200)), [])

    def test_no_dmesg_access_only_percent(self):
        r = Runner()
        stdout = "uptime 10\nconntrack 1000 262144\nens3 rx 1 tx 2\n"
        self.assertEqual(r.poll(stdout), [])
        self.assertEqual(r.poll(stdout.replace("1000", "200000", 1))[0][0], "down")


class NodesTest(unittest.TestCase):
    def test_disabled_without_config(self):
        r = Runner(c={})
        self.assertEqual(r.poll(out(260000)), [])
        self.assertEqual(r.state["checks"], {})

    def test_skip_and_unlisted_nodes(self):
        self.assertEqual(Runner(cfg(skip_nodes=["node-b"])).poll(out(260000)), [])
        self.assertEqual(Runner(cfg(nodes=["exit-1"])).poll(out(260000)), [])

    def test_skip_or_unlist_forgets_open_alerts(self):
        for c in (cfg(nodes=["node-b"], skip_nodes=["node-b"]), cfg(nodes=["exit-1"]), {}):
            r = Runner(cfg(nodes=["node-b"]))
            self.assertEqual(r.poll("host x\nuptime 1\nens3 rx 1 tx 2\n")[0][:2], ("down", "conntrack_src:node-b"))
            r.state["checks"]["conntrack:node-b"] = {"fails": 1, "alerted": True}
            r.c = c
            self.assertEqual(r.poll(out(260000)), [])
            self.assertNotIn("conntrack:node-b", r.state["checks"])
            self.assertNotIn("conntrack_src:node-b", r.state["checks"])

    def test_listed_node_without_data_alerts_once(self):
        r = Runner(cfg(nodes=["node-b"]))
        old = "host x\nuptime 1\nens3 rx 1 tx 2\n"
        self.assertEqual(r.poll(old)[0][:2], ("down", "conntrack_src:node-b"))
        self.assertEqual(r.poll(old), [])
        self.assertEqual(r.poll(out(1000))[0][:2], ("up", "conntrack_src:node-b"))

    def test_unlisted_node_without_data_quiet(self):
        r = Runner(cfg(nodes=["exit-1"]))
        self.assertEqual(r.poll("host x\nuptime 1\nens3 rx 1 tx 2\n"), [])


class QuotaCycleTest(unittest.TestCase):
    def test_quota_state_keeps_only_counters(self):
        c = cfg(nodes=["node-b"])
        c.update({"quota_key": "/k", "quota_nodes": [{"name": "node-b", "host": "h"}]})
        state, events, summary = {"checks": {}}, [], {}
        stdout = out(190000, full=(1, 10.0), peers=PEERS)
        orig = alerter.fetch_counters
        alerter.fetch_counters = lambda node, cfg: alerter._parse_counters(stdout)
        try:
            alerter.quota_cycle(c, state, events, summary)
        finally:
            alerter.fetch_counters = orig
        self.assertEqual([key for _, key, _ in events], ["conntrack:node-b"])
        self.assertEqual(set(state["quota"]["node-b"]["last"]), {"ifaces", "uptime"})
        self.assertEqual(state["conntrack"]["node-b"], {"full_ts": 10.0, "uptime": 5000})


if __name__ == "__main__":
    unittest.main()
