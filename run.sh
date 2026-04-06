#\!/bin/bash
cd /home/cgarciap/polybot
export PYTHONUNBUFFERED=1
exec python3 -u bot.py >> /home/cgarciap/polybot/logs/bot.log 2>&1
