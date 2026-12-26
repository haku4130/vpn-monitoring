"""Запуск без .env бота и без доступа к docker: настройки из окружения, порты локаций — из API чекера."""
import json
import os
import subprocess
import unittest
from unittest import mock

import alerter
from summary import _tiles

API = json.dumps({"success": True, "data": [{"name": "🇩🇪 DE", "proxyPort": 10000}, {"name": "🇷🇺 RU", "proxyPort": 10001}]})
SRC = {"name": "checker", "host": "127.0.0.1", "port": 2112}


class Settings(unittest.TestCase):
    ENV = {"BOT_TOKEN": "1:a", "CHAT_ID": "-100", "THREAD_ID": "7", "PROXY_URL": "socks5://p:1"}

    def test_from_environment(self):
        with mock.patch.dict(os.environ, self.ENV, clear=True):
            self.assertEqual(alerter.tg_target({}), ("1:a", "-100", "socks5h://p:1", "7"))
            self.assertEqual(alerter.tg_target({}, chat="5", thread=False), ("1:a", "5", "socks5h://p:1", None))

    def test_empty_optional_values(self):
        with mock.patch.dict(os.environ, {"BOT_TOKEN": "1:a", "CHAT_ID": "5", "THREAD_ID": "", "PROXY_URL": ""}, clear=True):
            self.assertEqual(alerter.tg_target({}), ("1:a", "5", None, None))

    def test_bot_env_ignores_environment(self):
        with mock.patch.dict(os.environ, self.ENV, clear=True), \
                mock.patch.object(alerter, "env_value", lambda path, key: {"BOT_TOKEN": "2:b", "ADMIN_NOTIFICATIONS_CHAT_ID": "9"}.get(key)):
            self.assertEqual(alerter.tg_target({"bot_env": "/x"}), ("2:b", "9", None, None))


class Ports(unittest.TestCase):
    def ports(self, stdout, code=0, container=None, src=SRC):
        self.cmds = []

        def run(cmd, **kw):
            self.cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, code, stdout.encode(), b"")
        with mock.patch.object(alerter.subprocess, "run", run):
            return alerter.checker_socks_ports(container, src)

    def test_from_api_without_docker(self):
        self.assertEqual(self.ports(API), {"🇩🇪 DE": 10000, "🇷🇺 RU": 10001})
        self.assertEqual(self.cmds[0][0], "curl")
        self.assertEqual(self.cmds[0][-1], "http://127.0.0.1:2112/api/v1/proxies")

    def test_api_down_or_garbage(self):
        self.assertIsNone(self.ports("", code=7))
        self.assertIsNone(self.ports("Unauthorized"))

    def test_api_credentials(self):
        self.ports(API, src=dict(SRC, username="u", password="p"))
        self.assertEqual(self.cmds[0][self.cmds[0].index("-u") + 1], "u:p")

    def test_nothing_configured(self):
        self.assertIsNone(self.ports(API, src={}))

    def test_exec_prefix(self):
        self.assertEqual(alerter.in_checker("c", ["curl"]), ["docker", "exec", "c", "curl"])
        self.assertEqual(alerter.in_checker(None, ["curl"]), ["curl"])


class YoutubeWithoutDocker(unittest.TestCase):
    def test_region_cycle(self):
        cmds = []

        def run(cmd, **kw):
            cmds.append(cmd)
            if cmd[-1].endswith("/api/v1/proxies"):
                return subprocess.CompletedProcess(cmd, 0, API.encode(), b"")
            return subprocess.CompletedProcess(cmd, 0, '"GL":"RU"\n' if ":10001 " in cmd[-1] else '"GL":"DE"\n', "")
        state, events, summary = {"checks": {}}, [], {}
        cfg = {"sources": {"ip": SRC}, "yt_region": {"failures_before_alert": 1}}
        with mock.patch.object(alerter.subprocess, "run", run):
            alerter.yt_region_cycle(cfg, state, events, summary)
        self.assertEqual(summary["yt"], {"🇩🇪 DE": "DE", "🇷🇺 RU": "RU"})
        self.assertEqual([e[1] for e in events], ["yt:🇩🇪 DE"])
        self.assertFalse([c for c in cmds if c[0] == "docker"])


class YoutubeRetry(unittest.TestCase):
    def test_checker_not_ready_does_not_postpone_the_check(self):
        state = {"checks": {}}
        with mock.patch.object(alerter, "checker_socks_ports", return_value=None), mock.patch.object(alerter, "log"):
            alerter.yt_region_cycle({"sources": {"ip": SRC}, "yt_region": {}}, state, [], {})
        self.assertNotIn("yt_last_poll", state)

    def test_disabled_check_forgets_its_alerts(self):
        state = {"checks": {"yt:🇩🇪 DE": {"fails": 2, "alerted": True}, "ytspeed:🇷🇺 RU": {"fails": 0}}}
        alerter.yt_region_cycle({"sources": {"ip": SRC}}, state, [], {})
        self.assertEqual(list(state["checks"]), ["ytspeed:🇷🇺 RU"])


class OptionalChecks(unittest.TestCase):
    def test_minimal_config_marks_them_as_not_configured(self):
        cfg = {"sources": {"ip": SRC}}
        with mock.patch.object(alerter, "scrape", lambda src: {("🇩🇪 DE", "192.0.2.1:443"): {"status": 1, "latency": 90}}):
            events, summary = alerter.run_cycle(cfg, {"checks": {}})
        self.assertEqual(events, [])
        self.assertEqual([(t.value, t.sub) for t in _tiles(summary)],
                         [("1/1", "все работают")] + [("—", "не настроено")] * 3)


class ReasonWithoutLog(unittest.TestCase):
    def test_no_hint_about_missing_log(self):
        self.assertEqual(alerter.checker_problem(None, 4, 1048576, has_log=False), "не отдал 1024 КБ за 4 с")
        self.assertIn("в логе чекера не найдена", alerter.checker_problem(None, 4, 1048576))


if __name__ == "__main__":
    unittest.main()
