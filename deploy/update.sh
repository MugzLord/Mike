#!/usr/bin/env bash
# Pull the latest code from GitHub and restart the bot.
# Run from inside the repo:   bash deploy/update.sh
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
.venv/bin/pip install -r requirements.txt
sudo systemctl restart mugoff
sleep 5
sudo systemctl --no-pager status mugoff | head -n 12 || true
