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

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_DIR = os.environ.get("EKART_DATA_DIR", os.path.join(APP_ROOT, "data"))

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
