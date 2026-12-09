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
import threading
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


# ── LOGIN THROTTLE (brute-force protection) ─────────────────────────────
# ⚠️ (09-Dec) BUG: pehle koi rate-limit nahi tha - `/login` aur
#    `/api/login` par UNLIMITED attempts. Admin panel public internet
#    par hai (public repo + Hostinger), password 8+ chars hai, TOTP
#    optional hai -> brute force possible.
#
#    Ab: per-key failure counter (IP + account) + global counter.
#    N fail -> N minute block. Successful login par counter reset.
_FAIL_LOCK = threading.Lock()
_FAILS = {}                     # key -> [timestamp, ...]
_MAX_FAILS = 8                  # per key (default)
_FAIL_WINDOW = 15 * 60         # 15 min me kitne fail count honge
_BLOCK_SECS = 15 * 60          # block kitni der
_GLOBAL_MAX_FAILS = 60          # total admin-key fails (kai IPs se bhi)
_GLOBAL_BLOCK_SECS = 5 * 60


def client_ip():
    """Best-effort real client IP.

    App nginx ke peeche unix socket par hai -> `remote_addr` har
    request ke liye 127.0.0.1 hota hai. nginx `X-Forwarded-For` me
    client IP + apna appended value bhejta hai, isliye LAST element
    lete hain (spoofed header me client khud ka IP pehle rakhta hai).
    """
    try:
        xff = request.headers.get("X-Forwarded-For") or ""
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-1][:64]
    except Exception:
        pass
    try:
        return str(request.remote_addr or "?")[:64]
    except Exception:
        return "?"


def _prune(now):
    dead = []
    for k, arr in _FAILS.items():
        a = [t for t in arr if now - t < _FAIL_WINDOW]
        if a:
            _FAILS[k] = a
        else:
            dead.append(k)
    for k in dead:
        _FAILS.pop(k, None)


def _global_admin_fails():
    """Sirf ADMIN keys ka total (app-login fails count nahi hote -
    warna koi app-login spam karke admin login block kar sakta tha)."""
    return sum(len(v) for k, v in _FAILS.items() if k.startswith("admin:"))


def throttle_check(key, max_fails=None):
    """(blocked, seconds_left) - key block hai ya nahi."""
    mf = _MAX_FAILS if max_fails is None else int(max_fails)
    now = time.time()
    with _FAIL_LOCK:
        _prune(now)
        arr = _FAILS.get(key) or []
        if len(arr) >= mf:
            left = int(_BLOCK_SECS - (now - arr[0]))
            if left > 0:
                return True, left
        if key.startswith("admin:") and _global_admin_fails() >= _GLOBAL_MAX_FAILS:
            return True, _GLOBAL_BLOCK_SECS
    return False, 0


def throttle_fail(key, max_fails=None):
    """Failure record karo. (blocked, seconds_left) return karta hai."""
    mf = _MAX_FAILS if max_fails is None else int(max_fails)
    now = time.time()
    with _FAIL_LOCK:
        _prune(now)
        arr = _FAILS.setdefault(key, [])
        arr.append(now)
        if len(arr) >= mf:
            left = int(_BLOCK_SECS - (now - arr[0]))
            if left > 0:
                return True, left
        if key.startswith("admin:") and _global_admin_fails() >= _GLOBAL_MAX_FAILS:
            return True, _GLOBAL_BLOCK_SECS
    return False, 0


def throttle_reset(key):
    with _FAIL_LOCK:
        _FAILS.pop(key, None)


def throttle_forget_all():
    with _FAIL_LOCK:
        _FAILS.clear()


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
