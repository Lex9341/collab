#!/usr/bin/env bash
# Забрать с сервера последнюю ежедневную копию базы и фото: ./deploy/fetch-copy.sh ubuntu@203.0.113.10
set -euo pipefail
target=${1:?Укажите сервер, например ubuntu@203.0.113.10}
key=${SSH_KEY:-$HOME/.ssh/finance_server}
folder=${COPIES:-$HOME/finance-bot-server-copies}
remote() { ssh -i "$key" -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new "$target" "$@"; }
day=$(remote 'ls finance-bot-copies | grep -E "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" | tail -1')
[ -n "$day" ] || { echo "На сервере пока нет копий"; exit 1; }
umask 077
mkdir -p "$folder"
[ ! -e "$folder/$day" ] || { echo "Копия за $day уже здесь"; exit 0; }
rm -rf "$folder/.part"; mkdir "$folder/.part"
remote "tar czf - -C finance-bot-copies/$day ." | tar xzf - -C "$folder/.part"
python3 -c 'import sqlite3, sys; assert sqlite3.connect(sys.argv[1]).execute("pragma integrity_check").fetchone()[0] == "ok"' "$folder/.part/finance.db"
mv "$folder/.part" "$folder/$day"
echo "Копия за $day: $folder/$day"
