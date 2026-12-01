#!/bin/sh
# Keeps the Ekart Smart app alive: checks every 20s and restarts it if the
# UNIX socket is gone. start_sock.sh is a no-op when the app already runs.
DOM=/home/u753709245/domains/humanrightswing.in
LOG=$DOM/supervisor.log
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
