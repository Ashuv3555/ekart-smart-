"""ADMIN SECURITY - password change + TOTP 2FA (authenticator app).

Default admin password public repo me dikhta hai - isliye:
  * password HASH karke private file me rakha jaata hai
  * 2FA (Google Authenticator / any TOTP app) optional but recommended

State: `private/admin_sec.json` (gitignored - kabhi commit nahi hota)

TOTP implement kiya hai khud (RFC 6238, HMAC-SHA1, 6 digit, 30s step) -
koi extra library install nahi karni.
"""
import threading
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "admin_sec.json")

MIN_PASSWORD = 8


def _read():
    try:
        with open(FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FILE)
        return True
    except Exception:
        return False


def _hash(password, salt):
    return hashlib.sha256(("%s|%s" % (salt, password)).encode("utf-8")).hexdigest()


# ── PASSWORD ─────────────────────────────────────────────────────────────
def password_changed():
    return bool(_read().get("pw_hash"))


def verify_password(password):
    """Current admin password sahi hai? (hash ya plain dono check)"""
    pw = str(password or "")
    d = _read()
    if d.get("pw_hash"):
        salt = d.get("salt") or ""
        return hmac.compare_digest(_hash(pw, salt), d.get("pw_hash") or "")
    # abhi plain fallback (env / admin.json)
    try:
        from core import auth
        _cid, cpass = auth.credentials()
        return hmac.compare_digest(hashlib.sha256(pw.encode("utf-8")).hexdigest(),
                                   hashlib.sha256(str(cpass).encode("utf-8")).hexdigest())
    except Exception:
        return False


def change_password(old_password, new_password):
    """Admin password change (purana password verify karke)."""
    old = str(old_password or "")
    new = str(new_password or "")
    if len(new) < MIN_PASSWORD:
        return {"ok": False,
                "error": "The new password must be at least %d characters"
                         % MIN_PASSWORD}
    if old == new:
        return {"ok": False, "error": "The new password must be different"}
    if not verify_password(old):
        return {"ok": False, "error": "The current password is not correct"}
    salt = secrets.token_hex(8)
    d = _read()
    d["pw_hash"] = _hash(new, salt)
    d["salt"] = salt
    d["password_changed_at"] = isttime.stamp()
    d["updated"] = isttime.stamp()
    # ⚠️ (09-Dec) BUG FIX: `_write` ka result ignore hota tha -> disk
    #    full / folder unwritable hone par bhi "password changed" bol
    #    deta tha par PURANA password hi chalta raha. Ab fail loudly.
    if not _write(d):
        return {"ok": False,
                "error": "Could not save the new password (storage error). "
                         "The old password is still active."}
    return {"ok": True, "message": "The admin password was changed"}


def reset_to_new(new_password):
    """Admin.json ka plain password replace (server-side emergency use)."""
    new = str(new_password or "")
    if len(new) < MIN_PASSWORD:
        return {"ok": False, "error": "password too short"}
    salt = secrets.token_hex(8)
    d = _read()
    d["pw_hash"] = _hash(new, salt)
    d["salt"] = salt
    d["updated"] = isttime.stamp()
    # ⚠️ (09-Dec) same fix - storage error par success mat batao.
    if not _write(d):
        return {"ok": False, "error": "could not save the new password"}
    try:
        from core import auth
        cid, _ = auth.credentials()
        auth.set_credentials(cid, new)
    except Exception:
        pass
    return {"ok": True}


# ── TOTP 2FA ─────────────────────────────────────────────────────────────
def _b32decode(secret):
    s = str(secret or "").strip().replace(" ", "").upper()
    s += "=" * ((8 - len(s) % 8) % 8)
    return base64.b32decode(s, casefold=True)


def totp_code(secret, when=None):
    """Current 6-digit TOTP code (RFC 6238)."""
    key = _b32decode(secret)
    counter = int((when if when is not None else time.time()) // 30)
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000
    return "%06d" % code


def verify_totp(secret, code, window=1):
    code = str(code or "").strip()
    if not code or not secret:
        return False
    now = time.time()
    for w in range(-window, window + 1):
        if hmac.compare_digest(totp_code(secret, now + w * 30), code):
            return True
    return False


def totp_enabled():
    d = _read()
    return bool(d.get("totp_secret") and d.get("totp_on"))


def totp_setup():
    """Naya secret banao (QR me dikhane ke liye) - abhi enable nahi hua."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    d = _read()
    d["pending_secret"] = secret
    d["updated"] = isttime.stamp()
    # ⚠️ (09-Dec) agar save nahi hua to secret dikhane ka koi fayda
    #    nahi - user set up phir se karega. Pehle "ok" bol deta tha
    #    par secret store hi nahi hota tha (2FA setup hi fail ho jata).
    if not _write(d):
        return {"ok": False,
                "error": "Could not start the 2FA setup (storage error). "
                         "Please try again."}
    return {"ok": True, "secret": secret,
            "otpauth": "otpauth://totp/Ekart%%20Smart%%20Admin:"
                       "ekart-smart?secret=%s&issuer=Ekart%%20Smart" % secret,
            "message": "Add this secret to your authenticator app, then enter "
                       "the 6-digit code to enable it"}


def totp_enable(code):
    d = _read()
    sec = d.get("pending_secret") or d.get("totp_secret")
    if not sec:
        return {"ok": False, "error": "Start the setup first"}
    if not verify_totp(sec, code):
        return {"ok": False, "error": "The code is not correct"}
    d["totp_secret"] = sec
    d["totp_on"] = True
    d.pop("pending_secret", None)
    d["totp_enabled_at"] = isttime.stamp()
    d["updated"] = isttime.stamp()
    # ⚠️ (09-Dec) SECURITY: pehle `_write` fail hone par bhi "2FA on"
    #    bol diya jata tha -> admin ko lagta tha 2FA lag gaya hai, par
    #    login me TOTP maanga hi nahi jata tha (silent no-security).
    if not _write(d):
        d["totp_on"] = False
        return {"ok": False,
                "error": "Could not enable two-factor authentication "
                         "(storage error). It is still OFF."}
    return {"ok": True, "message": "Two-factor authentication is on"}


def totp_disable(code):
    d = _read()
    if not d.get("totp_secret"):
        return {"ok": True, "message": "Two-factor was already off"}
    if not verify_totp(d["totp_secret"], code):
        return {"ok": False, "error": "The code is not correct"}
    d["totp_on"] = False
    d.pop("totp_secret", None)
    d.pop("pending_secret", None)
    d["updated"] = isttime.stamp()
    # ⚠️ (09-Dec) same fix - disable fail hua to 2FA ON hi hai.
    if not _write(d):
        return {"ok": False,
                "error": "Could not disable two-factor authentication "
                         "(storage error). It is still ON."}
    return {"ok": True, "message": "Two-factor authentication is off"}


def check_totp(code):
    """Login ke time verify (agar on hai)."""
    if not totp_enabled():
        return True
    d = _read()
    return verify_totp(d.get("totp_secret"), code)


def status():
    d = _read()
    return {"ok": True,
            "password_changed": bool(d.get("pw_hash")),
            "password_changed_at": d.get("password_changed_at") or "",
            "totp_enabled": bool(d.get("totp_on") and d.get("totp_secret")),
            "totp_enabled_at": d.get("totp_enabled_at") or "",
            "totp_pending": bool(d.get("pending_secret"))}
