# Установка

🇬🇧 [In English](INSTALL.md)

## Что понадобится

- Сервер с Docker и плагином Compose. Подойдёт любой, **кроме ваших выходов**: чекер сравнивает свой IP с IP за VPN,
  поэтому локация с выходом через этот же сервер всегда будет выглядеть упавшей. Лучше всего сервер, с которого сеть
  выглядит как у ваших пользователей, например в той же стране.
- Токен бота от [@BotFather](https://t.me/BotFather) и чат, куда бот может писать.
- Отдельный пользователь Remnawave для мониторинга: с нужными сквадами и без лимита трафика. Если включён лимит
  устройств по HWID, разрешите ему одно устройство.

Каждая локация скачивает 1 МБ четыре раза в час, это около 100 МБ в сутки на локацию.

## Установка

```bash
git clone https://github.com/haku4130/vpn-monitoring.git
cd vpn-monitoring
cp .env.example .env
cp config.example.json config.json
nano .env
docker compose up -d --build
```

В `.env` заполните `BOT_TOKEN`, `CHAT_ID` и `SUBSCRIPTION_URL`. Остальное необязательно и описано в самом файле.

Через минуту отправьте себе суточную сводку с живыми данными:

```bash
docker compose exec alerter sh -c 'python alerter.py --test-summary "$CHAT_ID"'
```

Пришли четыре карточки — всё подключено. Тепловая карта и скорость наполнятся за первые сутки.

## Что работает сразу

| Проверка | Когда тревога |
|---|---|
| Локации: каждая запись подписки подключается | 3 неудачи подряд, 10–15 минут |
| Выходы: каждая локация скачивает 1 МБ за 10 секунд | 2 неудачи подряд, 15–30 минут |
| Массовое падение: лежит половина локаций | одно сообщение вместо отдельного на каждую |
| Суточная сводка | каждый день в 07:00 UTC (`heartbeat_hour_utc`) |

## Настройка

Измените `config.json` и выполните `docker compose restart alerter`. После правки `.env` — `docker compose up -d`.

- `mute_name_patterns`: регулярные выражения для имён локаций, которые не нужно проверять, например `["Тест"]`.
- `exit_check_skip_addresses`: `host:port` локаций, которым не нужна проверка скачиванием.
- `DOWNLOAD_URL` в `.env`: по умолчанию проверку проходит любое рабочее соединение. Если пользователи подключаются
  через входной сервер в стране с блокировками, укажите файл, который там заблокирован. Тогда будет пойман и вход,
  который выпускает трафик напрямую. Локации с выходом в этой стране добавьте в `exit_check_skip_addresses`.

Остальные проверки включаются добавлением их блока в `config.json`. Все блоки с комментариями лежат в
[`deploy/alerter/config.example.json`](../deploy/alerter/config.example.json); берите только нужный.

| Блок | Что делает | В Docker |
|---|---|---|
| `web_checks` | кабинет, лендинг или любой адрес; с `via_location` открывает его через локацию | да |
| `yt_region` | YouTube видит локацию как `RU` и не показывает рекламу. Нужно, только если YouTube у вас идёт через российские IP | да |
| `yt_speed` | YouTube не режут на локациях из `exit_check_skip_addresses` | да |
| `selfsteal_mask` | selfsteal-домен ведёт на ноду, сертификат не истекает | да |
| `cdn_subscription` | ссылка подписки за CDN | да |
| `quota_nodes`, `peer_watch`, `conntrack` | трафик нод, блокировки DPI, таблица conntrack; нужны SSH и `deploy/node/zanity-counters` на нодах | нет |
| `haproxy_socket` | бэкенды HAProxy на том же сервере | нет |

Для проверок с пометкой «нет» запускайте алертер прямо на сервере: Python 3.10+, `curl`, `openssl`, `ssh` и Pillow, юнит systemd
лежит в `deploy/alerter/`. Если файлы лежат в другом месте, задайте `ALERTER_CONFIG` и `ALERTER_STATE`. Без `bot_env`
в конфиге токен и чат берутся из тех же переменных окружения, что и в `.env`.

## Кто следит за самим мониторингом

Если умрёт сервер с алертером, алертер тоже замолчит. Сторож работает раз в минуту на **другой** машине, ему нужен
только Python 3.10+:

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

Он сообщит об адресе, который три раза подряд не ответил 2xx или 3xx. Проверки сертификатов, текста ответа и вебхука
бота описаны в [`deploy/watchdog/checks.json`](../deploy/watchdog/checks.json): укажите `CHECKS_FILE` вместо `CHECK_URLS`.

## Обновление и удаление

```bash
git pull && docker compose up -d --build
```

```bash
docker compose down -v   # -v удаляет и историю
```

## Если что-то не так

- **Нет сообщений.** `docker compose logs alerter`. `телеграм ответил 401` — неверный токен, `400` — неверный ID чата
  или темы, `403` — бота нет в чате. `000` — api.telegram.org недоступен, задайте `PROXY_URL`.
- **Лежат все локации.** `docker compose logs checker-ip`. Одинаковые `Source IP` и `Proxy IP` означают, что выход — этот
  же сервер. Если локаций нет совсем, откройте ссылку подписки и проверьте, что пользователь активен и у него есть сквады.
- **Лежат все локации, в логах `checker-ip` ошибка `EOF`, а `checker-download` работает.** Ноды блокируют адрес из
  `IP_CHECK_URL`. Укажите в `.env` другой сервис, который отвечает вашим IP обычным текстом.
- **`no valid proxy configurations found` при первом запуске.** Оба чекера одновременно регистрируют одно устройство
  HWID, и один может получить отказ. Он перезапустится сам. Если ошибка повторяется, проверьте ссылку подписки.
- **Почему упала локация?** Причина в `docker compose logs checker-ip checker-download`. В тревоге её нет: чтобы читать
  чужие логи, алертеру понадобился бы доступ к `docker.sock`.
