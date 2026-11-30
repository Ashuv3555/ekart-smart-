"""Hostinger / Passenger WSGI entry point.

Hostinger hPanel → Python App → Application startup file:
    passenger_wsgi.py
Application root:
    <domain>/public_html (ya app ka folder)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import app  # noqa: E402

# Passenger ko application object chahiye
application = app
