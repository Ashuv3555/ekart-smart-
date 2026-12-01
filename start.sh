#!/bin/sh
# Hostinger Python App start script (agar hPanel "startup file" me
# passenger_wsgi.py set na ho, ye use karo).
#
# Hostinger: Advanced -> PHP & Python -> Python App -> Startup file:
#   passenger_wsgi.py
# ya phir ye file:
#   start.sh
#
# Port: 5000 (Hostinger ka default)
export PORT="${PORT:-5000}"
export EKART_DATA_DIR="${EKART_DATA_DIR:-./data}"
exec python3 passenger_wsgi.py
