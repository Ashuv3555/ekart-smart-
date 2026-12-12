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
DOM=${EKART_DOMAIN_DIR:-/home/u753709245/domains/humanrightswing.in}
APP=$DOM/public_html
SOCK=$DOM/app.sock
LOG=$DOM/app.log
PIDF=$DOM/app.pid
STARTED=$DOM/app.started
LOCK=$DOM/.start.lock
PY=$DOM/.venv/bin/python
CHK=$DOM/check_sock.sh

# Host har background process ko ~60 minute baad maar deta hai (SSH se start
# kiya ho ya PHP se - dono me). Isliye app ko us limit se pehle hi refresh
# kar dete hain, taaki host kabhi use chhuu hi na sake.
APP_MAX_AGE=${EKART_APP_MAX_AGE_SEC:-2700}          # 45 minutes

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

# ── code freshness ──────────────────────────────────────────────────────────
# Git auto-deploy replaces the Python files but the running process keeps the
# OLD code in memory, so new routes (e.g. /api/export.txt) would answer 404
# until the app is restarted. The newest mtime of the app code is compared
# with the timestamp of the last app start; if the code is newer, the app is
# restarted so the deployment takes effect immediately.
code_mtime() {
  newest=0
  for f in "$APP/app.py" "$APP/serve.py" "$APP"/core/*.py; do
    [ -f "$f" ] || continue
    m=$(stat -c %Y "$f" 2>/dev/null || echo 0)
    [ "$m" -gt "$newest" ] && newest=$m
  done
  echo "$newest"
}
CODE_MT=$(code_mtime)
APP_MT=$(stat -c %Y "$STARTED" 2>/dev/null || echo 0)
NOW=$(date +%s 2>/dev/null || echo 0)
RESTART_NEEDED=0
REASON=""

# ── app ki umar: 60-minute host limit se pehle refresh ───────────────────────
APP_AGE=0
[ "$APP_MT" -gt 0 ] && [ "$NOW" -gt 0 ] && APP_AGE=$((NOW - APP_MT))
if [ "$APP_AGE" -gt "$APP_MAX_AGE" ]; then
  REASON="app is ${APP_AGE}s old - refreshing before the host kills it"
  RESTART_NEEDED=1
fi

# ── already up and reachable? then nothing to do ────────────────────────────
if [ -S "$SOCK" ] && sh "$CHK" "$SOCK" >/dev/null 2>&1; then
  # APP_MT == 0 -> marker missing (first run after this feature was added):
  # restart once so the marker is written and the running code matches disk.
  if [ "$CODE_MT" -gt 0 ] && { [ "$APP_MT" -eq 0 ] || [ "$CODE_MT" -gt "$APP_MT" ]; }; then
    REASON="new code deployed - restarting app"
    RESTART_NEEDED=1
  fi
  if [ "$RESTART_NEEDED" -eq 0 ]; then
    exit 0
  fi
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') $REASON" >> "$LOG"
fi

# ── busy app safety: ek live serve.py process socket refuse kar sakta hai ───
# Aapne live app ko maar dobara mat start karna. 3 baar retry karo, phir bhi
# socket reachable nahi hua TABHI old process ko clean up karo.
# (naya code deploy hua hai to restart zaroori hai - safety check skip)
if [ "$RESTART_NEEDED" -eq 0 ]; then
  i=0
  while [ $i -lt 3 ]; do
    i=$((i + 1))
    sleep 1
    if [ -S "$SOCK" ] && sh "$CHK" "$SOCK" >/dev/null 2>&1; then
      exit 0
    fi
  done
fi

# ── stale socket / dead process -> clean up ─────────────────────────────────
# ⚠️ (12-Dec) SCOPE: sirf IS domain ke app ko maar do. Pehle pattern
#    `*python*serve.py*` tha - wo SAME server ke doosre domain ke app
#    (hr.scrapnox.in) ko bhi maar deta tha! Ab exact path match karo
#    ($APP/serve.py) - doosre domain ka process chhua hi nahi jata.
rm -f "$SOCK"
for p in $(ls /proc 2>/dev/null | grep -E '^[0-9]+$'); do
  [ "$p" = "$$" ] && continue
  # process beech me mar sakta hai - isliye stderr band (log me noise nahi)
  cl=$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null) || continue
  case "$cl" in
    *"$APP/serve.py"*) kill -9 "$p" 2>/dev/null ;;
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
# Relay priority (06-Dec): PRIMARY = Hostinger (is hi domain ka relay.php),
# FALLBACK = byethost. byethost hosting SUSPENDED hai + datacenter IP se
# unreachable - is liye wo sirf last-resort fallback hai.
export EKART_RELAY_URL="${EKART_RELAY_URL:-https://humanrightswing.in/api/relay.php}"
export EKART_RELAY_FALLBACKS="${EKART_RELAY_FALLBACKS:-https://ekart.byethost7.com/api/relay.php}"
export PYTHONUNBUFFERED=1

# ── glibc malloc arenas (CRITICAL on Hostinger) ───────────────────────────
# Hostinger machine par 64 cores hain. glibc default me 8 * NCORES = 512
# malloc arenas banata hai aur har arena 64 MB ka address space RESERVE
# karta hai -> 4 GB+ virtual memory. Process ka "Max address space" limit
# 4 GB hai, so VmSize cap tak pahunch gaya -> naya thread banna IMPOSSIBLE
# ("RuntimeError: can't start new thread") aur bulk bag job pause ho jata.
#
# MALLOC_ARENA_MAX=2 se arenas sirf 2 rehti hain -> VmSize ~200 MB.
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

# ── waitress threads (08-Dec) ───────────────────────────────────────────────
# Server par 64 cores hain lekin app sirf 8 threads pe chalti thi. Jab
# ek request slow query (9s) pe atak jaati thi to queue bhar jaati thi
# (depth 27-31) aur naye requests nginx ke 60s hard timeout se pehle
# 504 (HTML error page) de dete the -> browser me "Unexpected token '<'".
# 24 threads se queue depth kam rehta hai. Memory per thread chhoti hai
# (MALLOC_ARENA_MAX=2 rakha hai).
export EKART_THREADS="${EKART_THREADS:-24}"

# ── app.log trim (08-Dec) ───────────────────────────────────────────────────
# app.log 1.87 GB ho gaya tha (har 5 min me full state dumps) - I/O bhi
# slow karta tha. Ab 200 MB se bada ho to last 20 MB rakho.
if [ -f "$LOG" ]; then
  _lsz=$(wc -c < "$LOG" 2>/dev/null || echo 0)
  if [ "$_lsz" -gt 200000000 ]; then
    tail -c 20000000 "$LOG" > "$LOG.trim" 2>/dev/null && mv "$LOG.trim" "$LOG"
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') app.log trimmed (was $_lsz bytes)" >> "$LOG"
  fi
fi

setsid "$PY" "$APP/serve.py" >> "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDF"
date +%s > "$STARTED"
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
