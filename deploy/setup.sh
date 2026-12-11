#!/usr/bin/env bash
# One-time setup for the Mug-Off bot on an Ubuntu server (e.g. Oracle Always Free).
# Run from inside the cloned repo:   bash deploy/setup.sh
# Safe to run again: it keeps an existing .env unless you choose to replace it.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUN_USER="$(whoami)"
cd "$DIR"

echo "==> Installing Python and git (needs sudo)..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip git sqlite3

echo "==> Creating the Python environment..."
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

write_env=yes
if [ -f .env ]; then
  read -r -p ".env already exists. Replace it? [y/N] " ans
  [[ "$ans" =~ ^[Yy] ]] || write_env=no
fi

if [ "$write_env" = yes ]; then
  echo "==> Enter your secrets (typing is hidden for the tokens)."
  read -r -s -p "DISCORD_TOKEN: " DISCORD_TOKEN; echo
  read -r -s -p "OPENAI_API_KEY: " OPENAI_API_KEY; echo
  read -r -p "Your Discord user ID for MUGOFF_OWNER_ID (press Enter to skip): " OWNER_ID
  umask 077
  cat > .env <<ENV
DISCORD_TOKEN=${DISCORD_TOKEN}
OPENAI_API_KEY=${OPENAI_API_KEY}
MUGOFF_OWNER_ID=${OWNER_ID:-0}
MUGOFF_DB_PATH=${DIR}/mugoff.db
MUGOFF_TOTAL_GAMES=10
ENV
  chmod 600 .env
  echo "    Saved to $DIR/.env"
fi

echo "==> Installing the always-on service..."
sed -e "s|__USER__|${RUN_USER}|g" -e "s|__DIR__|${DIR}|g" deploy/mugoff.service \
  | sudo tee /etc/systemd/system/mugoff.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable mugoff
sudo systemctl restart mugoff

sleep 5
echo
sudo systemctl --no-pager status mugoff | head -n 12 || true
echo
echo "Done. The bot now runs 24/7 and restarts itself on crash or reboot."
echo "See live logs with:  sudo journalctl -u mugoff -f"
