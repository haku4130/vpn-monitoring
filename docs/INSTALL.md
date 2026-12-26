# Installation

🇷🇺 [По-русски](INSTALL.ru.md)

## What you need

- A server with Docker and the Compose plugin. Any server works, but **not one of your exits**: the checker compares
  its own IP with the IP behind the VPN, so a location that exits through the same server always looks down.
  The best place is a server your users' traffic resembles, for example one in the same country.
- A Telegram bot token from [@BotFather](https://t.me/BotFather) and a chat the bot can write to.
- A separate user in Remnawave for monitoring, with the squads you want to check and no traffic limit.
  If the HWID device limit is on, allow this user one device.

Every location downloads 1 MB four times an hour, about 100 MB a day per location.

## Install

```bash
git clone https://github.com/haku4130/vpn-monitoring.git
cd vpn-monitoring
cp .env.example .env
cp config.example.json config.json
nano .env
docker compose up -d --build
```

In `.env` fill in `BOT_TOKEN`, `CHAT_ID` and `SUBSCRIPTION_URL`; the rest is optional and described in the file.

A minute later send yourself the daily summary with live data:

```bash
docker compose exec alerter sh -c 'python alerter.py --test-summary "$CHAT_ID"'
```

Four cards in the chat mean everything is connected. The heatmap and the speed card fill up during the first day.

## What works right away

| Check | When it alerts |
|---|---|
| Locations: every entry of the subscription connects | 3 failed checks in a row, 10–15 minutes |
| Exits: every location downloads 1 MB in 10 seconds | 2 failed checks in a row, 15–30 minutes |
| Mass outage: half of the locations are down | one message instead of one per location |
| Daily summary | every day at 07:00 UTC (`heartbeat_hour_utc`) |

Alerts and cards are in Russian.

## Settings

Edit `config.json`, then run `docker compose restart alerter`. After editing `.env`, run `docker compose up -d`.

- `mute_name_patterns`: regular expressions for location names that should not be checked, e.g. `["Test"]`.
- `exit_check_skip_addresses`: `host:port` of locations that should not run the download check.
- `DOWNLOAD_URL` in `.env`: by default any working connection passes. If your users connect through an entry server in
  a country with blocking, use a file blocked there. Then an entry that lets traffic out directly is caught too.
  Add locations that exit in that country to `exit_check_skip_addresses`.

More checks are switched on by adding their block to `config.json`. Every block is shown with comments in
[`deploy/alerter/config.example.json`](../deploy/alerter/config.example.json); take only the block you need.

| Block | What it does | In Docker |
|---|---|---|
| `web_checks` | your cabinet, landing page or any URL; `via_location` opens it through a location | yes |
| `yt_region` | YouTube sees each location as `RU`, so it shows no ads. Only useful if you route YouTube through Russian IPs | yes |
| `yt_speed` | YouTube is not throttled on the locations from `exit_check_skip_addresses` | yes |
| `selfsteal_mask` | the selfsteal domain points to the node and its certificate is not expiring | yes |
| `cdn_subscription` | the subscription link behind a CDN | yes |
| `quota_nodes`, `peer_watch`, `conntrack` | node traffic, DPI blocks, conntrack table; need SSH and `deploy/node/zanity-counters` on nodes | no |
| `haproxy_socket` | HAProxy backends on the same host | no |

For the checks marked "no", run the alerter on the host: Python 3.10+, `curl`, `openssl`, `ssh` and Pillow, with the systemd unit
from `deploy/alerter/`. Set `ALERTER_CONFIG` and `ALERTER_STATE` if you keep the files elsewhere. Without `bot_env` in
the config, the bot token and the chat come from the same environment variables as in `.env`.

## Watch the monitoring server itself

If the server with the alerter dies, the alerter is silent too. The watchdog runs on **another** machine every minute
and needs only Python 3.10+:

```bash
sudo mkdir -p /opt/zanity-watchdog
sudo cp watchdog/watchdog.py /opt/zanity-watchdog/
sudo cp deploy/watchdog/zanity-watchdog.service deploy/watchdog/zanity-watchdog.timer /etc/systemd/system/
sudo install -m 600 /dev/null /etc/zanity-watchdog.env
sudo nano /etc/zanity-watchdog.env
sudo systemctl daemon-reload
sudo systemctl enable --now zanity-watchdog.timer
```

`/etc/zanity-watchdog.env`:

```ini
BOT_TOKEN=123456:token
CHAT_ID=-1001234567890
CHECK_URLS=https://panel.example.com/,https://sub.example.com/
```

It reports a URL that has not answered with 2xx or 3xx three times in a row. For certificates, response text and the
bot's webhook, see [`deploy/watchdog/checks.json`](../deploy/watchdog/checks.json) and set `CHECKS_FILE` instead of `CHECK_URLS`.

## Update and remove

```bash
git pull && docker compose up -d --build
```

```bash
docker compose down -v   # -v also deletes the history
```

## Troubleshooting

- **No messages.** `docker compose logs alerter`. `телеграм ответил 401` means a wrong token, `400` a wrong chat ID or
  topic, `403` that the bot is not in the chat. `000` means api.telegram.org is unreachable: set `PROXY_URL`.
- **All locations are down.** `docker compose logs checker-ip`. Equal `Source IP` and `Proxy IP` mean the exit is this
  same server. No locations at all: open the subscription link and check that the user is active and has squads.
- **All locations are down, `checker-ip` logs `EOF`, but `checker-download` works.** Your nodes block the address in
  `IP_CHECK_URL`. Set another service in `.env` that answers with your IP as plain text.
- **`no valid proxy configurations found` on the first start.** Both checkers register the same HWID device at once, and
  one of them may be refused. It restarts by itself. If the error repeats, check the subscription link.
- **Why did a location fail?** The reason is in `docker compose logs checker-ip checker-download`. The alerter does not
  quote it, because reading other containers' logs would require access to `docker.sock`.
