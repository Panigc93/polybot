#!/bin/bash
# Watchdog simple: reinicia bot.py si cae
BOTDIR="/home/cgarciap/polybot"
cd "$BOTDIR"

while true; do
    sleep 30
    if ! pgrep -f "python3 -u bot.py" > /dev/null; then
        echo "[$(date '+%H:%M:%S')] Bot caido — relanzando" >> logs/watchdog.log
        nohup python3 -u bot.py >> logs/bot.log 2>&1 &
    fi
done
