#!/bin/sh
# Keeps the Ekart Smart app alive.
#
# WHAT THIS HOST DOES TO BACKGROUND PROCESSES
#   Hostinger kills every background process of the account roughly 60
#   minutes after it was started - no matter whether it was started from SSH,
#   from a cron job or from PHP. (The supervisor used to die exactly on the
#   hour, which took the whole site offline.) The only long-lived processes
#   are Hostinger's own daemons.
#
# THE FIX: never let a process reach that age
#   A process that is replaced before the 60-minute mark is never touched by
#   the host. So this supervisor hands over to a fresh one well before it
#   gets old, and the app is refreshed the same way. The chain of successors
#   keeps the site up forever.
#
# The handover is race free: the successor waits for this supervisor to
# release the lock, and only then takes it over.
#
# This loop is started by the PHP front controller (public_html/front.php),
# not by SSH, so it also survives an SSH session teardown.
DOM=${EKART_DOMAIN_DIR:-/home/u753709245/domains/humanrightswing.in}
LOG=$DOM/supervisor.log
LOCK=$DOM/.supervisor.lock

# Renew well before the host's 60-minute limit.
RENEW_SEC=${EKART_SUPERVISE_RENEW_SEC:-2400}      # 40 minutes
# The app is refreshed after this age (start_sock.sh reads it).
APP_MAX_AGE=${EKART_APP_MAX_AGE_SEC:-2700}         # 45 minutes

TAKEOVER=0
[ "$1" = "--takeover" ] && TAKEOVER=1

log() {
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"
}

# ── acquire the supervisor lock ──────────────────────────────────────────────
# Only one supervisor may run, otherwise every request would spawn another.
#   normal start  : if the lock is held by a live process -> leave
#                   if the lock is stale (holder crashed) -> clean it after 30s
#   takeover      : the predecessor is handing over on purpose - wait for it
waited=0
while ! mkdir "$LOCK" 2>/dev/null; do
  LP=$(cat "$LOCK/pid" 2>/dev/null)
  if [ "$TAKEOVER" = "1" ]; then
    if [ -z "$LP" ] || [ ! -d "/proc/$LP" ]; then
      # predecessor is gone - but the lock may be a fresh one that another
      # supervisor just created, so only clean it when it is stale.
      OLD=$(stat -c %Y "$LOCK" 2>/dev/null || echo 0)
      NOW=$(date +%s 2>/dev/null || echo 0)
      if [ "$OLD" -gt 0 ] && [ "$NOW" -gt 0 ] && [ $((NOW - OLD)) -gt 30 ]; then
        rm -rf "$LOCK" 2>/dev/null
      fi
      sleep 2
      continue
    fi
    waited=$((waited + 1))
    if [ "$waited" -gt 150 ]; then
      log "takeover gave up (lock still held by pid $LP)"
      exit 0
    fi
    sleep 2
    continue
  fi
  if [ -n "$LP" ] && [ -d "/proc/$LP" ]; then
    exit 0                       # holder alive - chhodo
  fi
  OLD=$(stat -c %Y "$LOCK" 2>/dev/null || echo 0)
  NOW=$(date +%s 2>/dev/null || echo 0)
  if [ "$OLD" -gt 0 ] && [ "$NOW" -gt 0 ] && [ $((NOW - OLD)) -gt 30 ]; then
    rm -rf "$LOCK" 2>/dev/null
    continue
  fi
  exit 0
done

echo $$ > "$LOCK/pid"

# Sirf apna hi lock hatao - successor ka lock kabhi mat chhedo.
cleanup() {
  if [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ]; then
    rm -rf "$LOCK" 2>/dev/null
  fi
}
trap cleanup EXIT INT TERM

echo $$ > "$DOM/supervisor.pid"
export EKART_SUPERVISE_RENEW_SEC="$RENEW_SEC"
export EKART_APP_MAX_AGE_SEC="$APP_MAX_AGE"
log "supervisor started (pid $$) renew=${RENEW_SEC}s app_max_age=${APP_MAX_AGE}s"

START=$(date +%s 2>/dev/null || echo 0)
n=0
while true; do
  sh "$DOM/start_sock.sh" >> "$LOG" 2>&1
  n=$((n + 1))

  NOW=$(date +%s 2>/dev/null || echo 0)
  AGE=0
  [ "$START" -gt 0 ] && [ "$NOW" -gt 0 ] && AGE=$((NOW - START))
  if [ "$AGE" -ge "$RENEW_SEC" ]; then
    # Is supervisor ko 60-minute limit se pehle replace kar do.
    log "renewing supervisor (age ${AGE}s) - handing over to a successor"
    setsid /bin/sh "$DOM/supervise.sh" --takeover >> "$LOG" 2>&1 < /dev/null &
    sleep 3
    exit 0
  fi

  # har 5 minute me ek heartbeat (log chhota rahega)
  if [ $((n % 15)) -eq 0 ]; then
    log "supervisor alive (pid $$)"
  fi
  sleep 20
done
