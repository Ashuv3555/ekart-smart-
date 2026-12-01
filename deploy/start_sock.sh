#!/bin/sh
# Start (or keep alive) the Ekart Smart app on a UNIX socket.
#
# The PHP front controller (public_html/front.php) forwards every dynamic
# request to this socket. This script is called by:
#   - the hPanel cron job (every few minutes) -> restart after a reboot
#   - supervise.sh (every 20s)                 -> self-healing
#   - manually                                 -> one-off restart
#
# INSTALL (server):
#   cp deploy/start_sock.sh  <domain>/start_sock.sh
#   cp deploy/check_sock.sh  <domain>/check_sock.sh
#   cp deploy/supervise.sh   <domain>/supervise.sh
#   cp deploy/run_supervisor.sh <domain>/run_supervisor.sh
#   chmod +x <domain>/*.sh && sh <domain>/run_supervisor.sh
#
DOM=/home/u753709245/domains/humanrightswing.in
APP=$DOM/public_html
SOCK=$DOM/app.sock
LOG=$DOM/app.log
PIDF=$DOM/app.pid
LOCK=$DOM/.start.lock
PY=$DOM/.venv/bin/python
CHK=$DOM/check_sock.sh

cd "$APP" || exit 1

# ── only one starter at a time ──────────────────────────────────────────────
# STALE LOCK fix: agar koi starter SIGKILL / crash se mar gaya to uska lock
# dir reh jata hai aur trap nahi chalta -> har future start no-op ho jata hai
# aur app kabhi start hi nahi hota.
#  - lock holder ka PID alive hai  -> doosra starter wait kare
#  - holder mar gaya (PID gone)     -> 30s baad lock hata do
if ! mkdir "$LOCK" 2>/dev/null; then
  LP=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$LP" ] && [ -d "/proc/$LP" ]; then
    exit 0                       # holder alive - chhodo
  fi
  OLD=$(stat -c %Y "$LOCK" 2>/dev/null || echo 0)
  NOW=$(date +%s 2>/dev/null || echo 0)
  if [ "$OLD" -gt 0 ] && [ "$NOW" -gt 0 ] && [ $((NOW - OLD)) -gt 30 ]; then
    rm -rf "$LOCK" 2>/dev/null
    if ! mkdir "$LOCK" 2>/dev/null; then
      exit 0
    fi
  else
    exit 0
  fi
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK" 2>/dev/null' EXIT INT TERM

# ── already up and reachable? then nothing to do ────────────────────────────
if [ -S "$SOCK" ] && sh "$CHK" "$SOCK" >/dev/null 2>&1; then
  exit 0
fi

# ── busy app safety: ek live serve.py process socket refuse kar sakta hai ───
# Aapne live app ko maar dobara mat start karna. 3 baar retry karo, phir bhi
# socket reachable nahi hua TABHI old process ko clean up karo.
i=0
while [ $i -lt 3 ]; do
  i=$((i + 1))
  sleep 1
  if [ -S "$SOCK" ] && sh "$CHK" "$SOCK" >/dev/null 2>&1; then
    exit 0
  fi
done

# ── stale socket / dead process -> clean up ─────────────────────────────────
rm -f "$SOCK"
for p in $(ls /proc 2>/dev/null | grep -E '^[0-9]+$'); do
  [ "$p" = "$$" ] && continue
  cl=$(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null)
  case "$cl" in
    *python*serve.py*) kill -9 "$p" 2>/dev/null ;;
  esac
done

# ── start ───────────────────────────────────────────────────────────────────
if [ ! -x "$PY" ]; then
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') venv python missing: $PY" >> "$LOG"
  exit 0
fi

export EKART_UNIX_SOCKET="$SOCK"
export EKART_DATA_DIR="$APP/data"
export EKART_PRIVATE_DIR="$DOM/private"
export PYTHONUNBUFFERED=1

setsid "$PY" "$APP/serve.py" >> "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDF"
echo "$(date -u '+%Y-%m-%d %H:%M:%S') starting app (pid $!)" >> "$LOG"

# ── verify it really came up (12s max) ──────────────────────────────────────
i=0
while [ $i -lt 12 ]; do
  i=$((i + 1))
  sleep 1
  if [ -S "$SOCK" ] && sh "$CHK" "$SOCK" >/dev/null 2>&1; then
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') app up (socket ok)" >> "$LOG"
    exit 0
  fi
done

echo "$(date -u '+%Y-%m-%d %H:%M:%S') app did NOT come up (socket missing)" >> "$LOG"
exit 0
