"""Admin authentication - Flask session based.

Credentials (priority order):
  1. env  EKART_ADMIN_ID / EKART_ADMIN_PASS
  2. data/private/admin.json   ({"id": "...", "pass": "..."})  - gitignored
  3. first-run: random password generate + private file me persist
     (password server log me print hota hai)

Repo PUBLIC hai - isliye koi password code me hard-coded NAHI hai.

Session secret:
  env EKART_SESSION_SECRET, warna data/private/session.key me persist hota hai
  (gitignored - repo public hai).
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from functools import wraps

from flask import jsonify, redirect, request, session, url_for

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE_DIR = paths.PRIVATE_DIR
ADMIN_FILE = os.path.join(PRIVATE_DIR, "admin.json")
KEY_FILE = os.path.join(PRIVATE_DIR, "session.key")

PUBLIC_PATHS = ("/login", "/api/login", "/health", "/favicon.ico")


# ── helpers ─────────────────────────────────────────────────────────────
def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _ensure_private():
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        return True
    except Exception:
        return False


def _writable():
    """Private folder likhne layak hai ya nahi."""
    if not _ensure_private():
        return False
    probe = os.path.join(PRIVATE_DIR, ".w_test")
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        return True
    except Exception:
        return False


def set_credentials(user_id, password):
    """Admin id/pass private file me save karo (gitignored)."""
    if not _ensure_private():
        return False
    try:
        with open(ADMIN_FILE, "w", encoding="utf-8") as f:
            json.dump({"id": str(user_id).strip(),
                       "pass": str(password),
                       "updated": isttime.stamp()},
                      f, ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False


def _bootstrap():
    """Pehli baar: credentials bana kar private file me rakh do.

    ID:     env EKART_ADMIN_ID (warna 'admin')
    PASS:   env EKART_ADMIN_PASS (warna random) - log me print hota hai
    """
    eid = (os.environ.get("EKART_ADMIN_ID") or "admin").strip()
    epass = os.environ.get("EKART_ADMIN_PASS") or ""
    gen = epass or secrets.token_hex(5)
    if set_credentials(eid, gen):
        print("[AUTH] first-run admin bana: id=%s  pass=%s"
              "  (data/private/admin.json - change kar lo)" % (eid, gen),
              flush=True)
        return eid, gen
    gen2 = epass or secrets.token_hex(5)
    print("[AUTH] WARNING: private folder writable nahi hai. "
          "EKART_ADMIN_ID / EKART_ADMIN_PASS env set karo. "
          "temporary pass=%s" % gen2, flush=True)
    return eid, gen2


def credentials():
    """(id, password) - env > private file > first-run random."""
    eid = os.environ.get("EKART_ADMIN_ID")
    epass = os.environ.get("EKART_ADMIN_PASS")
    if eid and epass:
        return eid.strip(), epass
    d = _read_json(ADMIN_FILE) or {}
    did = (d.get("id") or "").strip()
    dpass = d.get("pass") or ""
    if did and dpass:
        return did, dpass
    return _bootstrap()


def configured():
    """Credentials set hain ya nahi (env ya private file)."""
    eid = os.environ.get("EKART_ADMIN_ID")
    epass = os.environ.get("EKART_ADMIN_PASS")
    if eid and epass:
        return True
    d = _read_json(ADMIN_FILE) or {}
    return bool((d.get("id") or "").strip() and d.get("pass"))


def setup(user_id, password):
    """First-run setup - sirf tab jab koi credential set nahi hai."""
    if configured():
        return False
    uid = str(user_id or "").strip()
    pwd = str(password or "")
    if not uid or len(pwd) < 4:
        return False
    if not set_credentials(uid, pwd):
        return False
    print("[AUTH] admin set via first-run setup: id=%s" % uid, flush=True)
    return True


def _hash(s):
    return hashlib.sha256(str(s).encode("utf-8")).hexdigest()


def authenticate(user_id, password, totp=None):
    """Admin login check.

    Password: private hashed password (core/adminsec.py) agar set hai,
    warna env / admin.json ka plain password.
    2FA: TOTP code (agar on hai).
    """
    cid, cpass = credentials()
    if not user_id or not password:
        return False
    ok_id = hmac.compare_digest(str(user_id).strip(), str(cid))
    if not ok_id:
        return False
    try:
        from core import adminsec
        ok_pw = adminsec.verify_password(password)
    except Exception:
        ok_pw = hmac.compare_digest(_hash(password), _hash(cpass))
    if not ok_pw:
        return False
    try:
        from core import adminsec
        if not adminsec.check_totp(totp):
            return False
    except Exception:
        if totp:
            return False
    return True


def totp_required():
    """2FA on hai? (login form me code field dikhane ke liye)"""
    try:
        from core import adminsec
        return bool(adminsec.totp_enabled())
    except Exception:
        return False


def secret_key():
    env = os.environ.get("EKART_SESSION_SECRET")
    if env:
        return env
    if _ensure_private():
        try:
            if os.path.exists(KEY_FILE):
                with open(KEY_FILE, encoding="utf-8") as f:
                    k = f.read().strip()
                if len(k) >= 32:
                    return k
            k = secrets.token_hex(32)
            with open(KEY_FILE, "w", encoding="utf-8") as f:
                f.write(k)
            return k
        except Exception:
            pass
    return secrets.token_hex(32)


def init_app(app, lifetime_minutes=720):
    app.secret_key = secret_key()
    app.permanent_session_lifetime = lifetime_minutes * 60
    app.config.update(SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=lifetime_minutes * 60)
    # Startup status:
    #  - credentials set hain -> bas id print karo
    #  - set nahi hain + private folder writable -> pehli baar login page
    #    par setup form aayega (user khud ID/password set karega)
    #  - private folder writable nahi -> random password bana kar print karo
    #    (warna admin login hi nahi kar paayega)
    try:
        if configured():
            cid, _ = credentials()
            print("[AUTH] admin id=%s (credentials set)" % cid, flush=True)
        elif _writable():
            print("[AUTH] admin credentials set nahi hain - pehli baar login "
                  "page par setup form aayega (ID + password khud set karo).",
                  flush=True)
        else:
            cid, _ = _bootstrap()
            print("[AUTH] admin id=%s (private folder writable nahi - "
                  "random pass upar)" % cid, flush=True)
    except Exception:
        pass


def is_admin():
    return bool(session.get("admin"))


def login(user_id, remember=False):
    session.clear()
    session["admin"] = True
    session["admin_id"] = str(user_id).strip()
    session["login_at"] = int(time.time())
    session.permanent = bool(remember)


def logout():
    session.clear()


def wants_json():
    p = request.path or ""
    return p.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if is_admin():
            return fn(*args, **kwargs)
        if wants_json():
            return jsonify({"error": "login required", "need_login": True}), 401
        return redirect(url_for("login_page", next=request.path))
    return wrapper
