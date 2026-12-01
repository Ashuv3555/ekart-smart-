#!/bin/sh
# UNIX socket reachable hai? (exit 0 = app alive, exit 1 = dead)
# Usage: sh check_sock.sh /path/to/app.sock
/usr/bin/python3 - "$1" <<'PYEOF'
import socket, sys
try:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    s.connect(sys.argv[1])
    s.close()
except Exception:
    sys.exit(1)
sys.exit(0)
PYEOF
