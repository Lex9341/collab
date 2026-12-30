#!/usr/bin/env bash
# Перенос бота с этого компьютера на сервер, а потом и обновления:
#   ./deploy/to-server.sh ubuntu@203.0.113.10
# Первый раз переносит базу, фото и .env. Дальше обновляет только код, данные на сервере не трогает.
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?Укажите сервер, например ubuntu@203.0.113.10}
key=${SSH_KEY:-$HOME/.ssh/finance_server}
remote() { ssh -i "$key" -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new "$target" "$@"; }
user_unit='export XDG_RUNTIME_DIR=/run/user/$(id -u); systemctl --user'
healthy='for i in $(seq 60); do curl -sf -m 3 http://127.0.0.1:8000/health >/dev/null && exit 0; sleep 1; done; exit 1'
count='import sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); assert c.execute("pragma integrity_check").fetchone()[0]=="ok"; print({t: c.execute("select count(*) from "+t).fetchone()[0] for t in ("users","transactions","receipt_items","limits","goals")})'

[ -f miniapp/dist/index.html ] || { echo "Сначала соберите приложение: cd miniapp && npm ci && npm run build"; exit 1; }
remote true || { echo "Не могу войти на $target с ключом $key"; exit 1; }

moved=no
remote 'test -s finance-bot/backend/finance.db' && moved=yes
if [ "$moved" = yes ]; then
  echo "1/3 На сервере уже есть база: обновляю только код"
  remote 'cd finance-bot/backend && python3 -c "
import sqlite3
a = sqlite3.connect(\"finance.db\"); b = sqlite3.connect(\"before-update.db\"); a.backup(b)" && chmod 600 before-update.db'
else
  echo "1/3 Отправляю код"
fi
# Секреты, база, фото и всё, что скачивается заново, сюда не входят
tar czf - --exclude='.env' --exclude='*.db' --exclude='*.db-*' --exclude='*.log' --exclude=photos --exclude=.venv \
  --exclude=node_modules --exclude=__pycache__ --exclude=tessdata --exclude=speech --exclude='app_address.*' \
  --exclude=.git --exclude='.*_cache' . | remote 'mkdir -p finance-bot && tar xzf - -C finance-bot'
echo "2/3 Настраиваю сервер, это займёт несколько минут"
remote 'bash finance-bot/deploy/setup.sh'

if [ "$moved" = yes ]; then
  echo "3/3 Перезапускаю бота"
  remote "$user_unit restart finance-bot && $healthy" || { echo "Бот на сервере не ответил. Копия базы: finance-bot/backend/before-update.db"; exit 1; }
  echo "Готово: код на сервере обновлён, адрес приложения прежний."
  exit 0
fi

echo "3/3 Переношу данные. Два бота с одним токеном мешают друг другу, поэтому этот останавливаю"
snapshot=$(mktemp -d)
back() {  # что-то пошло не так: всё возвращаем как было
  trap - EXIT INT TERM
  echo "Не получилось. Останавливаю бота на сервере и возвращаю его на этот компьютер"
  # Базу на сервере откладываем: пока её нет на месте, следующий запуск снова перенесёт данные
  remote "$user_unit disable --now finance-bot finance-tunnel; cd finance-bot/backend && [ ! -e finance.db ] || mv finance.db failed-move.db" || true
  systemctl --user start finance-tunnel finance-bot || true
  rm -rf "$snapshot"
  exit 1
}
trap back EXIT INT TERM  # любой выход до слова «Готово»
systemctl --user stop finance-bot finance-tunnel
backend/.venv/bin/python - "$snapshot/finance.db" <<'P'
import sqlite3, sys
a = sqlite3.connect("backend/finance.db"); b = sqlite3.connect(sys.argv[1]); a.backup(b)
P
grep -vE '^(CLOUDFLARED|TUNNEL_SERVICE)=' .env > "$snapshot/.env"
[ ! -d backend/photos ] || cp -R backend/photos "$snapshot/photos"
before=$(python3 -c "$count" "$snapshot/finance.db")
tar czf - -C "$snapshot" . | remote 'umask 077; cd finance-bot && mkdir -p .move && tar xzf - -C .move &&
  printf "\nCLOUDFLARED=%s\nTUNNEL_SERVICE=1\n" "$(PATH="$HOME/.local/bin:$PATH" command -v cloudflared)" >> .move/.env &&
  mv .move/.env .env && { [ ! -d .move/photos ] || { rm -rf backend/photos && mv .move/photos backend/photos; }; } &&
  mv .move/finance.db backend/finance.db && rm -r .move && chmod 600 .env backend/finance.db'
# Сверяем до запуска: потом на сервере могут появиться новые записи
after=$(remote "python3 -c '$count' finance-bot/backend/finance.db")
echo "Было:  $before"; echo "Стало: $after"
[ "$before" = "$after" ]
remote "$user_unit enable --now finance-tunnel finance-bot && $healthy"
trap - EXIT INT TERM
systemctl --user disable finance-bot finance-tunnel
rm -rf "$snapshot"
echo "Готово: бот работает на сервере. Здесь он выключен, база и фото остались на месте как запасные."
echo "Кнопка «Расходы» обновится сама, когда откроется адрес приложения. Обычно это до получаса."
