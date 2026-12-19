#!/usr/bin/env bash
# Сторож реле: install.sh <ssh-host> relay|mask-exit-4 — поставить, install.sh <ssh-host> remove — убрать.
# На сервере нужен root. Если реле сейчас нездорово, ничего не ставится.
set -euo pipefail

usage() { echo "usage: $0 <ssh-host> relay|mask-exit-4|remove" >&2; exit 2; }
[ $# -eq 2 ] || usage
host=$1 mode=$2
here=$(cd "$(dirname "$0")" && pwd)

case $mode in
  remove)
    ssh "$host" 'bash -s' <<'REMOTE'
set -eu
systemctl disable --now zanity-keeper.timer || true
systemctl stop zanity-keeper.service || true
rm -f /etc/systemd/system/zanity-keeper.service /etc/systemd/system/zanity-keeper.timer
rm -f /etc/zanity-keeper.json /etc/zanity-keeper.json.bak-* /run/zanity-keeper.hold
rm -rf /opt/zanity-keeper /run/zanity-keeper
systemctl daemon-reload
echo "сторож убран, контейнер не тронут"
REMOTE
    exit ;;
  relay|mask-exit-4) ;;
  *) usage ;;
esac

tmp=$(ssh "$host" 'mktemp -d')
trap 'ssh "$host" "rm -rf $tmp"' EXIT
scp -q "$here/../../keeper/keeper.py" "$here/$mode.json" "$here/zanity-keeper.service" "$here/zanity-keeper.timer" "$host:$tmp/"

ssh "$host" 'bash -s' -- "$tmp" "$mode" <<'REMOTE'
set -eu
cd "$1"
if ! python3 keeper.py --config "$2.json" --check; then
  echo "реле сейчас не в порядке — ничего не установлено" >&2
  exit 1
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
for f in /opt/zanity-keeper/keeper.py /etc/zanity-keeper.json; do
  if [ -e "$f" ]; then cp -p "$f" "$f.bak-$stamp"; fi
done
install -d /opt/zanity-keeper
install -m 0755 keeper.py /opt/zanity-keeper/keeper.py
install -m 0644 "$2.json" /etc/zanity-keeper.json
install -m 0644 zanity-keeper.service zanity-keeper.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now zanity-keeper.timer
systemctl start zanity-keeper.service
cat /run/zanity-keeper/status.json
echo
REMOTE
