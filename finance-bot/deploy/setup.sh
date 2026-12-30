#!/usr/bin/env bash
# Выполняется на сервере (Ubuntu 24.04 или Debian 13). Запускает её to-server.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
sudo -n true 2>/dev/null || { echo "Нужен пользователь с sudo без пароля"; exit 1; }
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv ffmpeg curl ca-certificates >/dev/null
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Нужен Python 3.12 или новее, возьмите Ubuntu 24.04"; exit 1; }
if [ "$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)" -lt 1800 ] && [ -z "$(swapon --show)" ]; then
  # Мало памяти: чтение чека может не поместиться
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap -q /swapfile && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
if ! command -v cloudflared >/dev/null; then
  case "$(uname -m)" in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; *) echo "Неизвестный процессор: $(uname -m)"; exit 1 ;; esac
  mkdir -p ~/.local/bin
  curl -sSfL -o ~/.local/bin/cloudflared.part "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$arch"
  chmod +x ~/.local/bin/cloudflared.part && mv ~/.local/bin/cloudflared.part ~/.local/bin/cloudflared
fi
[ -d backend/.venv ] || python3 -m venv backend/.venv
backend/.venv/bin/pip install -q --disable-pip-version-check -r backend/requirements.txt
./run.sh prepare
(cd backend && BOT_TOKEN='' .venv/bin/python -m pytest -q -p no:cacheprovider 2>&1 | tail -1)  # чеки читаются и здесь
mkdir -p ~/.config/systemd/user
cp systemd/finance-bot.service systemd/finance-tunnel.service ~/.config/systemd/user/
sudo loginctl enable-linger "$USER"  # службы работают и без входа на сервер
for _ in $(seq 20); do systemctl --user daemon-reload 2>/dev/null && break; sleep 0.5; done
