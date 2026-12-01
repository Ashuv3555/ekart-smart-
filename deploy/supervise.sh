#!/bin/sh
# Keeps the Ekart Smart app alive: checks every 20s and restarts it if the
# UNIX socket is gone. start_sock.sh is a no-op when the app already runs.
#
# NOTE: this loop is started by the PHP front controller (public_html/front.php),
# not by SSH. Processes launched from an SSH session on this host are reaped
# after ~60 minutes (the SSH context is cleaned up), which used to take the
# whole site offline. The web-server context has no such limit.
DOM=/home/u753709245/domains/humanrightswing.in
LOG=$DOM/supervisor.log
LOCK=$DOM/.supervisor.lock

# ── only one supervisor at a time ───────────────────────────────────────────
# Concurrent HTTP requests may all notice a missing supervisor at once, so the
# lock is mandatory. A stale lock (holder crashed) is removed after 30s.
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

echo $$ > "$DOM/supervisor.pid"
echo "$(date -u '+%Y-%m-%d %H:%M:%S') supervisor started (pid $$)" >> "$LOG"
n=0
while true; do
  sh "$DOM/start_sock.sh" >> "$LOG" 2>&1
  n=$((n + 1))
  # har 5 minute me ek heartbeat (log chhota rahega)
  if [ $((n % 15)) -eq 0 ]; then
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') supervisor alive (pid $$)" >> "$LOG"
  fi
  sleep 20
done
