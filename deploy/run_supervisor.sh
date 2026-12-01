#!/bin/sh
# Start the self-healing supervisor (only one instance).
DOM=/home/u753709245/domains/humanrightswing.in
cd "$DOM" || exit 1

# already running?
if [ -f "$DOM/supervisor.pid" ]; then
  P=$(cat "$DOM/supervisor.pid" 2>/dev/null)
  if [ -n "$P" ] && [ -d "/proc/$P" ]; then
    exit 0
  fi
fi

setsid nohup sh "$DOM/supervise.sh" >> "$DOM/supervisor.log" 2>&1 < /dev/null &
sleep 2
exit 0
