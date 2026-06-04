#!/usr/bin/env bash
#
# run_once.sh — cron wrapper for one copy-trade cycle (Linux/AWS).
#
# What it does:
#   1. Refuses to start a second copy if a previous run is still going (flock).
#   2. Runs exactly one cycle using THIS folder's venv (python run.py --once).
#   3. If that run fails (non-zero exit), sends ONE Telegram alert naming the bot,
#      throttled to at most once per 30 min so a persistent failure can't flood you.
#
# Install (from inside the bot's folder, e.g. ~/Polymarket/CopyTraders/Bot1):
#   chmod +x run_once.sh
#   crontab -e   then add (runs every minute):
#   * * * * * cd /home/ubuntu/Polymarket/CopyTraders/Bot1 && ./run_once.sh >> cron.log 2>> cron_error.log
#
# It reads BOT_LABEL / TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID from this folder's .env.
set -u

cd "$(dirname "$0")" || exit 1
BOT_DIR_NAME="$(basename "$PWD")"

# --- single-instance lock: if a previous run is still active, skip quietly ---
exec 9> "/tmp/copytrader_${BOT_DIR_NAME}.lock"
if ! flock -n 9; then
    echo "$(date -u +%FT%TZ) previous run still active — skipping this minute"
    exit 0
fi

# --- run one cycle with this folder's virtual environment ---
# Any extra args (e.g. --verbose) are forwarded to run.py. Cron passes none.
venv/bin/python run.py --once "$@"
status=$?

if [ "$status" -ne 0 ]; then
    # read alert config from .env without sourcing it (keeps the private key out of the shell)
    get_env() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'; }
    LABEL="$(get_env BOT_LABEL)"; [ -z "$LABEL" ] && LABEL="$BOT_DIR_NAME"
    TOKEN="$(get_env TELEGRAM_BOT_TOKEN)"
    CHAT="$(get_env TELEGRAM_CHAT_ID)"

    # throttle: at most one Telegram alert per 30 minutes per bot
    STAMP="/tmp/copytrader_${BOT_DIR_NAME}.lastalert"
    NOW="$(date +%s)"; LAST=0
    [ -f "$STAMP" ] && LAST="$(cat "$STAMP" 2>/dev/null || echo 0)"

    if [ -n "$TOKEN" ] && [ -n "$CHAT" ] && [ "$((NOW - LAST))" -ge 1800 ]; then
        DETAIL="$(tail -n 3 cron_error.log 2>/dev/null | tr -d '\r')"
        MSG="🔴 polymarket copy-trader [${LABEL}] crashed (exit ${status}) at $(date -u +%FT%TZ)
${DETAIL}"
        curl -s -m 15 "https://api.telegram.org/bot${TOKEN}/sendMessage" \
            --data-urlencode "chat_id=${CHAT}" \
            --data-urlencode "text=${MSG}" >/dev/null && echo "$NOW" > "$STAMP"
    fi
fi

# Always exit 0: we've handled/alerted the failure ourselves.
exit 0
