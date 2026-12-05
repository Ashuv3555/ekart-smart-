"""PATH RESOLUTION - data aur private folders ka single source of truth.

⚠️ SECURITY: private folder (admin password, relay secret, Google service
account key, staff details, customer PII) web root ke ANDAR nahi hona
chahiye - warna static file se public download ho jata hai.

Resolution order for PRIVATE_DIR:
  1. env EKART_PRIVATE_DIR          (explicit override)
  2. <app-root>/../private          (hosting: web root ke BAHAR)
  3. <app-root>/data/private        (local dev fallback)

App root = jaha app.py hai. Hosting par app root = public_html, isliye
`../private` = <domain>/private - jo web se serve nahi hota.
"""
import os
import time as _time

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_DIR = os.environ.get("EKART_DATA_DIR", os.path.join(APP_ROOT, "data"))


# ── safe os.replace (Windows file-lock retry) ────────────────────────────
# Windows par antivirus / search-indexer kabhi kabhi file ko 1-2 second ke
# liye lock kar deta hai - os.replace PermissionError (WinError 5) deta hai
# aur app 500 error de deta hai. Ye wrapper sirf PermissionError par retry
# karta hai (6 baar, chhoti sleep) - baaki sab same rehta hai.
def _safe_replace(src, dst):
    last = None
    for i in range(6):
        try:
            return _os_replace(src, dst)
        except PermissionError as e:          # WinError 5 - file locked
            last = e
            _time.sleep(0.25 * (i + 1))
        except OSError as e:
            last = e
            if i >= 5:
                raise
            _time.sleep(0.25 * (i + 1))
    if last:
        raise last


_os_replace = os.replace
os.replace = _safe_replace      # core ke sabhi modules yahi use karte hain


def trim_memory():
    """Free khaali heap ko OS ko wapas de do (Linux malloc_trim).

    19k+ shipment rows load karne ke baad Python freed memory ko RAM me
    hold karta hai - server par app 300MB+ RSS pe atak jati thi. Ye helper
    big merge/reload ke baad call karke RSS wapas normal level pe laata hai.
    """
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        return True
    except Exception:
        return False

# private folder ki pehchaan (marker files)
_MARKERS = ("admin.json", "relay_secret.txt", "team.json",
            "credentials.json", "settings.json", "assignments.json")


def _has_marker(d):
    try:
        return os.path.isdir(d) and any(
            os.path.exists(os.path.join(d, m)) for m in _MARKERS)
    except Exception:
        return False


def private_dir():
    """Private folder ka full path (env > web-root ke bahar > data/private)."""
    env = (os.environ.get("EKART_PRIVATE_DIR") or "").strip()
    if env:
        return os.path.abspath(env)
    sibling = os.path.join(os.path.dirname(APP_ROOT), "private")
    if _has_marker(sibling):
        return sibling
    return os.path.join(DATA_DIR, "private")


PRIVATE_DIR = private_dir()


def private_file(name):
    return os.path.join(PRIVATE_DIR, name)
