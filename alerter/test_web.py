import os
import subprocess
import tempfile
import unittest
from unittest import mock

import alerter
from alerter import web_problem, web_url
from summary import format_events

CAB = {"label": "Кабинет из РФ (ctl-host → front-1)", "url": "https://cabinet.example.net/",
       "contains": "<title>ZanityVPN</title>"}
HOOK = {"label": "Бот: путь Telegram → реле → бот (через socks бота)", "webhook_from_env": "WEBHOOK_URL",
        "path": "/health/telegram-webhook", "proxy": True, "contains": '"status":"ok"'}


def env_file(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False)
    f.write(text)
    f.close()
    return f.name


class Problem(unittest.TestCase):
    def test_ok(self):
        self.assertIsNone(web_problem(0, 200, "<title>ZanityVPN</title>", CAB))

    def test_curl_errors(self):
        self.assertIn("не ответил", web_problem(28, 0, "", CAB))
        self.assertIn("отклонено", web_problem(7, 0, "", CAB))
        self.assertIn("кодом 99", web_problem(99, 0, "", CAB))

    def test_status_and_marker(self):
        self.assertIn("502 вместо 200", web_problem(0, 502, "", CAB))
        self.assertIn("нет «<title>ZanityVPN</title>»", web_problem(0, 200, "<title>Caddy</title>", CAB))


class Url(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(web_url(CAB, {}), "https://cabinet.example.net/")

    def test_webhook_base_from_env(self):
        path = env_file("BOT_TOKEN=x\nWEBHOOK_URL=https://exit-4.example.net:88  # реле\nWEBHOOK_PATH=/webhook\n")
        try:
            self.assertEqual(web_url(HOOK, {"bot_env": path}), "https://exit-4.example.net:88/health/telegram-webhook")
        finally:
            os.unlink(path)

    def test_webhook_missing(self):
        path = env_file("BOT_TOKEN=x\n")
        try:
            self.assertIsNone(web_url(HOOK, {"bot_env": path}))
        finally:
            os.unlink(path)


class Cycle(unittest.TestCase):
    def setUp(self):
        self.env = env_file("BOT_TOKEN=t\nPROXY_URL=socks5://u:p@172.17.0.1:1080\n"
                            "WEBHOOK_URL=https://exit-4.example.net:88\n")
        self.cfg = {"bot_env": self.env, "failures_before_alert": 3,
                    "web_checks": {"failures_before_alert": 3, "checks": [CAB, HOOK]}}
        self.state = {"checks": {}}
        self.calls = []
        self.replies = {}

    def tearDown(self):
        os.unlink(self.env)

    def fake_run(self, cmd, **kw):
        self.calls.append(cmd)
        exit_code, code, body = self.replies[cmd[-1]]
        return subprocess.CompletedProcess(cmd, exit_code, ("%s\n%s" % (body, code)).encode(), b"")

    def cycle(self):
        events = []
        with mock.patch.object(alerter.subprocess, "run", self.fake_run), \
                mock.patch.object(alerter, "log", lambda m: None):
            alerter.web_cycle(self.cfg, self.state, events, {})
        return events

    def test_proxy_only_for_webhook_and_alert_after_three(self):
        hook_url = "https://exit-4.example.net:88/health/telegram-webhook"
        self.replies = {CAB["url"]: (0, 200, "<title>ZanityVPN</title>"), hook_url: (0, 502, "")}
        for _ in range(2):
            self.assertEqual(self.cycle(), [])
        events = self.cycle()
        self.assertEqual(events, [("down", "web:" + HOOK["label"], "ответил 502 вместо 200")])
        cab_cmd, hook_cmd = self.calls[-2:]
        self.assertNotIn("--proxy", cab_cmd)
        self.assertIn("socks5h://u:p@172.17.0.1:1080", hook_cmd)
        text = format_events(events)
        self.assertIn("Бот: путь Telegram → реле → бот (через socks бота) — ответил 502 вместо 200", text)

        self.replies[hook_url] = (0, 200, '{"status":"ok","mode":"webhook"}')
        events = self.cycle()
        self.assertEqual(events, [("up", "web:" + HOOK["label"], "открывается")])

    def test_poll_seconds_throttles(self):
        self.cfg["web_checks"]["poll_seconds"] = 600
        self.replies = {CAB["url"]: (28, 0, ""), "https://exit-4.example.net:88/health/telegram-webhook": (28, 0, "")}
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.calls), 2)


RU = {"label": "Кабинет из РФ («Россия» → front-1)", "url": "https://cabinet.example.net/",
      "via_location": "🇷🇺 Россия", "contains": "<title>ZanityVPN</title>"}
XRAY = '{"inbounds": [{"port": 10001, "tag": "🇳🇱 Нидерланды_vless_0_Inbound"},' \
       ' {"port": 10007, "tag": "🇷🇺 Россия_vless_1_Inbound"}]}'


class ViaLocation(unittest.TestCase):
    """РФ-пробы с ctl-host: curl внутри контейнера чекера через socks-порт локации (IP её выхода)."""

    def setUp(self):
        self.env = env_file("BOT_TOKEN=t\nPROXY_URL=\n")
        self.cfg = {"bot_env": self.env, "failures_before_alert": 3,
                    "sources": {"ip": {"container": "checker"}},
                    "web_checks": {"failures_before_alert": 2, "timeout_seconds": 15, "checks": [RU, CAB]}}
        self.state = {"checks": {}}
        self.calls = []
        self.xray = XRAY
        self.reply = (0, 200, "<title>ZanityVPN</title>")

    def tearDown(self):
        os.unlink(self.env)

    def fake_run(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[-1] == "/app/xray_config.json":
            if self.xray is None:
                return subprocess.CompletedProcess(cmd, 1, b"", b"no such container")
            return subprocess.CompletedProcess(cmd, 0, self.xray.encode(), b"")
        exit_code, code, body = self.reply
        return subprocess.CompletedProcess(cmd, exit_code, ("%s\n%s" % (body, code)).encode(), b"")

    def cycle(self):
        events = []
        with mock.patch.object(alerter.subprocess, "run", self.fake_run), \
                mock.patch.object(alerter, "log", lambda m: None):
            alerter.web_cycle(self.cfg, self.state, events, {})
        return events

    def test_curl_runs_in_checker_through_location_socks(self):
        self.assertEqual(self.cycle(), [])
        via = [c for c in self.calls if c[:3] == ["docker", "exec", "checker"] and "curl" in c]
        self.assertEqual(len(via), 1)
        self.assertIn("socks5h://127.0.0.1:10007", via[0])
        self.assertEqual(via[0][-1], RU["url"])
        plain = [c for c in self.calls if c[0] == "curl"]
        self.assertEqual(len(plain), 1)  # обычная проверка — как раньше, с хоста
        self.assertNotIn("docker", plain[0])

    def test_failure_through_location_alerts_after_threshold(self):
        self.reply = (28, 0, "")
        self.assertEqual(self.cycle(), [])
        events = self.cycle()
        self.assertIn(("down", "web:" + RU["label"], "не ответил за отведённое время"), events)

    def test_missing_location_is_a_problem(self):
        self.xray = '{"inbounds": [{"port": 10001, "tag": "🇳🇱 Нидерланды_vless_0_Inbound"}]}'
        self.cycle()
        events = self.cycle()
        self.assertIn(("down", "web:" + RU["label"], "локации «🇷🇺 Россия» нет в чекере"), events)

    def test_checker_down_skips_via_checks_without_alert(self):
        self.xray = None
        for _ in range(3):
            self.cycle()
        self.assertNotIn("web:" + RU["label"], self.state["checks"])
        self.assertIn("web:" + CAB["label"], self.state["checks"])

    def test_removed_check_is_forgotten(self):
        self.state["checks"]["web:Старая проверка"] = {"alerted": True, "fails": 3}
        self.cycle()
        self.assertNotIn("web:Старая проверка", self.state["checks"])


if __name__ == "__main__":
    unittest.main()
