"""PRIVATE SETTINGS - runtime config jo gitignored folder me rehti hai.

Repo PUBLIC hai, isliye koi secret / staff number code me nahi hai.
Settings ka storage: data/private/settings.json (gitignored).

Keys:
  bridge_phone : telecaller ka registered mobile (bridge-number API ke liye)
"""
import json
import os
import time

try:
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE_DIR = paths.PRIVATE_DIR
SETTINGS_FILE = os.path.join(PRIVATE_DIR, "settings.json")


def _read():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SETTINGS_FILE)
        return True
    except Exception:
        return False


def get(key, default=""):
    env = os.environ.get("EKART_" + key.upper())
    if env:
        return env.strip()
    v = _read().get(key)
    return str(v).strip() if v is not None else default


def set_value(key, value):
    d = _read()
    d[key] = value
    d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return _write(d)


def all_settings():
    d = _read()
    out = {"bridge_phone": get("bridge_phone")}
    for k in d:
        if k != "updated":
            out[k] = d[k]
    return out
