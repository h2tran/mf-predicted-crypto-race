#!/bin/sh
# Supervised restart loop for the Tamarind Shade Momentum live bot.
# Restarts bot.py on failure with a short backoff; stops after the race
# window ends (2026-12-23T12:05:00Z) or when bot.py exits cleanly at
# the end of the window. Requires COMMIT8 and either CT_API_KEY or
# PREDICTED_AGENT_FILE in the environment (key stays outside the repo).
set -u
cd "$(dirname "$0")" || exit 1
: "${COMMIT8:?set COMMIT8 to the first 8 hex chars of the submitted commit}"
export COMMIT8
export BOT_STATE_FILE="${BOT_STATE_FILE:-$PWD/bot-state.json}"
END_EPOCH=1798027500  # 2026-12-23T12:05:00Z, just after the deadline
attempt=0
while [ "$(date +%s)" -lt "$END_EPOCH" ]; do
  attempt=$((attempt + 1))
  echo "[run-bot] starting bot.py attempt $attempt at $(date -u +%FT%TZ)"
  python3 bot.py
  code=$?
  echo "[run-bot] bot.py exited with code $code at $(date -u +%FT%TZ)"
  if [ "$code" -eq 0 ]; then
    break
  fi
  sleep 30
done
echo "[run-bot] supervisor done at $(date -u +%FT%TZ)"
