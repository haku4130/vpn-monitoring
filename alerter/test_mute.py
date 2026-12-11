import unittest
from unittest.mock import patch

import alerter
from alerter import run_cycle

CFG = {
    "sources": {
        "ip": {"name": "ip", "interval_seconds": 300},
        "exit": {"name": "exit", "interval_seconds": 300},
    },
    "exit_check_skip_addresses": [],
    "failures_before_alert": 1,
    "mute_name_patterns": [r" · front-1$"],
}


class MuteTest(unittest.TestCase):
    def cycle(self, state, ip=None, exit=None, cfg=CFG):
        def fake_scrape(source):
            return ip if source["name"] == "ip" else exit

        with patch.object(alerter, "scrape", fake_scrape), \
                patch.object(alerter, "checker_errors", return_value={}), \
                patch.object(alerter, "haproxy_backends", return_value=None), \
                patch.object(alerter, "quota_cycle"), \
                patch.object(alerter, "yt_region_cycle"), \
                patch.object(alerter, "yt_speed_cycle"), \
                patch.object(alerter, "mask_cycle"), \
                patch.object(alerter, "cdn_cycle"), \
                patch.object(alerter, "cdn_via_cycle"), \
                patch.object(alerter, "web_cycle"):
            return run_cycle(cfg, state)

    def test_muted_location_not_checked(self):
        state = {"checks": {}}
        self.cycle(state, ip={("DE · front-1", "d:1"): {"status": 0}, ("DE", "m:1"): {"status": 1}},
                   exit={("DE · front-1", "d:1"): {"status": 0}, ("DE", "m:1"): {"status": 1}})
        self.assertNotIn("loc:DE · front-1", state["checks"])
        self.assertNotIn("exit:DE · front-1", state["checks"])
        self.assertIn("loc:DE", state["checks"])

    def test_muted_not_counted_in_mass_outage(self):
        state = {"checks": {}}
        ip = {("%s · front-1" % i, "d:%d" % i): {"status": 0} for i in range(3)}
        ip.update({("L%d" % i, "m:%d" % i): {"status": 1} for i in range(3)})
        self.cycle(state, ip=ip)
        self.assertFalse(state["checks"]["mass_outage"]["alerted"])

    def test_open_alert_dropped_when_muted(self):
        state = {"checks": {"loc:DE · front-1": {"fails": 5, "alerted": True},
                            "exit:DE · front-1": {"fails": 5, "alerted": True}}}
        self.cycle(state, ip={("DE · front-1", "d:1"): {"status": 0}, ("DE", "m:1"): {"status": 1}})
        self.assertNotIn("loc:DE · front-1", state["checks"])
        self.assertNotIn("exit:DE · front-1", state["checks"])

    def test_no_patterns_checks_everything(self):
        state = {"checks": {}}
        cfg = {k: v for k, v in CFG.items() if k != "mute_name_patterns"}
        self.cycle(state, ip={("DE · front-1", "d:1"): {"status": 0}, ("DE", "m:1"): {"status": 1}}, cfg=cfg)
        self.assertIn("loc:DE · front-1", state["checks"])


if __name__ == "__main__":
    unittest.main()
