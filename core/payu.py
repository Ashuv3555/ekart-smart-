"""PAYU PAYMENT GATEWAY - COD orders ka ONLINE payment (DP app se).

⚠️ (15-Dec round-39) USER RULE: "PayU payment gateway connect karo -
   online payment jo bhi delivery boy lega wo direct app se" +
   "payment gateway ON/OFF karne ka option web app par settings + dashboard".

FLOW (classic hosted checkout - koi native SDK nahi chahiye):
  1) App  -> POST /api/payu/create  {tracking_id}
             <- {payu_base_url, fields:{key, txnid, amount, productinfo,
                firstname, email, phone, surl, furl, hash...}}
  2) App  -> WebView me form POST (PayU page khulta hai - UPI/Card/NetBanking)
  3) PayU -> POST /api/payu/callback  (surl/furl)
             - hash VERIFY (salt|status|...|txnid|key - reverse)
             - payment record save + shipment par 'online_paid' mark
             - HTML response (app WebView padhta hai)
  4) App  -> GET /api/payu/status?txnid=  (2s poll)
             paid -> order "Delivered (Online Paid)" submit

SETTINGS (web app):
  * Settings page + Dashboard toggle: payu_enabled (ON/OFF)
  * payu_key / payu_salt / payu_mode (test|live) - settings.json
  * App ko sirf `enabled` + `mode` dikhta hai (salt app me NAHI jata).

HASH (PayU docs - https://docs.payu.in):
  request : sha512(key|txnid|amount|productinfo|firstname|email|
                   udf1|udf2|udf3|udf4|udf5||||||salt)
  response: sha512(salt|status|||||||email|firstname|productinfo|amount|
                   txnid|key)
"""
import hashlib
import json
import os
import threading
import time

try:
    from core import paths, settings as settings_mod, store
    from core import isttime
except ImportError:                     # direct module import
    from . import paths, settings_mod, store  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
PAYMENTS_FILE = os.path.join(PRIVATE_DIR, "payu_payments.json")

PAYU_BASE_TEST = "https://test.payu.in/_payment"
PAYU_BASE_LIVE = "https://secure.payu.in/_payment"

_lock = threading.Lock()


def _stamp():
    try:
        return isttime.stamp()
    except Exception:
        return time.strftime("%Y-%m-%d %H:%M:%S")


# ── CONFIG (settings.json se - web ON/OFF) ───────────────────────────────
def config():
    """App ko dikhne wala config (salt KABHI nahi jata)."""
    enabled = str(settings_mod.get("payu_enabled", "") or "").strip().lower()
    mode = str(settings_mod.get("payu_mode", "") or "test").strip().lower()
    key = str(settings_mod.get("payu_key", "") or "").strip()
    return {
        "enabled": enabled in ("1", "true", "yes", "on"),
        "mode": mode if mode in ("test", "live") else "test",
        "key": key,
        "base_url": PAYU_BASE_LIVE if mode == "live" else PAYU_BASE_TEST,
    }


def _salt():
    return str(settings_mod.get("payu_salt", "") or "").strip()


def set_config(enabled=None, key=None, salt=None, mode=None):
    """Web settings/dashboard ON-OFF toggle (admin only)."""
    if enabled is not None:
        settings_mod.set_value("payu_enabled",
                               "1" if str(enabled).lower() in ("1", "true",
                                                               "yes", "on")
                               else "0")
    if key is not None:
        settings_mod.set_value("payu_key", str(key).strip())
    if salt is not None and str(salt).strip():
        settings_mod.set_value("payu_salt", str(salt).strip())
    if mode is not None and str(mode).strip().lower() in ("test", "live"):
        settings_mod.set_value("payu_mode", str(mode).strip().lower())
    return config()


# ── HASH ─────────────────────────────────────────────────────────────────
def _sha512(s):
    return hashlib.sha512(str(s).encode("utf-8")).hexdigest()


def request_hash(key, txnid, amount, productinfo, firstname, email,
                 udf1="", udf2="", udf3="", udf4="", udf5="", salt=None):
    """PayU request hash: key|txnid|amount|productinfo|firstname|email|
    udf1|udf2|udf3|udf4|udf5||||||salt"""
    salt = salt or _salt()
    seq = "|".join([key, txnid, amount, productinfo, firstname, email,
                    udf1, udf2, udf3, udf4, udf5, "", "", "", "", "", ""])
    return _sha512(seq + "|" + salt)


def response_hash(key, txnid, amount, productinfo, firstname, email,
                  status, salt=None):
    """PayU response hash: salt|status|||||||email|firstname|productinfo|
    amount|txnid|key"""
    salt = salt or _salt()
    seq = "|".join([salt, status, "", "", "", "", "", email or "",
                    firstname or "", productinfo or "", amount or "",
                    txnid or "", key or ""])
    return _sha512(seq)


# ── PAYMENTS STORE ───────────────────────────────────────────────────────
def _read_payments():
    try:
        with open(PAYMENTS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_payments(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = PAYMENTS_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PAYMENTS_FILE)
    except Exception:
        pass


def payment(txnid):
    return _read_payments().get(str(txnid or "")) or {}


def payments_for_shipment(sid):
    sid = str(sid or "").strip()
    out = []
    for t, rec in (_read_payments() or {}).items():
        if str((rec or {}).get("tracking_id") or "") == sid:
            rec = dict(rec or {})
            rec["txnid"] = t
            out.append(rec)
    out.sort(key=lambda r: str(r.get("at") or ""))
    return out


def shipment_paid_amount(sid):
    """Is shipment ke SUCCESSFUL PayU payments ka total (COD adjust)."""
    tot = 0.0
    for rec in payments_for_shipment(sid):
        if str(rec.get("status") or "").lower() == "success":
            try:
                tot += float(rec.get("amount") or 0)
            except Exception:
                pass
    return round(tot, 2)


# ── CREATE PAYMENT ───────────────────────────────────────────────────────
def create_payment(tracking_id, dp="", amount=None):
    """Ek shipment ka PayU payment session banao (form fields + hash)."""
    cfg = config()
    if not cfg["enabled"]:
        return {"ok": False, "error": "online payment is disabled"}
    key = cfg["key"]
    salt = _salt()
    if not key or not salt:
        return {"ok": False, "error": "PayU key/salt configured nahi hai"}

    sid = str(tracking_id or "").strip()
    s = store.get_full(sid) or {}
    if not s:
        return {"ok": False, "error": "shipment not found"}

    # amount = COD (na ho to 0 -> reject)
    amt = amount
    if amt in (None, ""):
        amt = s.get("total_price") or 0
    try:
        amt_f = round(float(amt), 2)
    except Exception:
        amt_f = 0.0
    if amt_f <= 0:
        return {"ok": False, "error": "COD amount 0 hai - online payment "
                                      "ki zaroorat nahi"}

    # pehle se paid? (double payment guard)
    already = shipment_paid_amount(sid)
    if already >= amt_f:
        return {"ok": False, "error": "ye order online paid ho chuka hai "
                                      "(%s)" % already}

    txnid = "ES%s%s" % (time.strftime("%y%m%d%H%M%S"),
                        os.urandom(3).hex().upper())
    productinfo = "Ekart Order " + sid
    firstname = str(s.get("customer_name") or "Customer").strip()[:60] or "Customer"
    email = "noreply@humanrightswing.in"
    phone = str(s.get("customer_mobile") or "").strip()[:15]
    udf1 = sid                      # tracking id
    udf2 = str(dp or "").strip()    # delivery boy
    amount_s = "%.2f" % amt_f

    h = request_hash(key, txnid, amount_s, productinfo, firstname, email,
                     udf1=udf1, udf2=udf2, salt=salt)
    fields = {
        "key": key, "txnid": txnid, "amount": amount_s,
        "productinfo": productinfo, "firstname": firstname, "email": email,
        "phone": phone, "udf1": udf1, "udf2": udf2, "udf3": "", "udf4": "",
        "udf5": "", "hash": h,
        "surl": "https://humanrightswing.in/api/payu/callback",
        "furl": "https://humanrightswing.in/api/payu/callback",
        "service_provider": "payu_paisa",
    }
    rec = {
        "tracking_id": sid, "dp": str(dp or ""), "amount": amt_f,
        "txnid": txnid, "status": "created", "mode": cfg["mode"],
        "at": _stamp(), "ts": time.time(),
    }
    with _lock:
        d = _read_payments()
        d[txnid] = rec
        _write_payments(d)
    return {"ok": True, "txnid": txnid, "base_url": cfg["base_url"],
            "fields": fields, "amount": amt_f}


# ── CALLBACK VERIFY ──────────────────────────────────────────────────────
def verify_and_record(post):
    """PayU callback (surl/furl POST) - hash verify + payment record."""
    key = str(settings_mod.get("payu_key", "") or "").strip()
    salt = _salt()
    txnid = str(post.get("txnid") or "").strip()
    status = str(post.get("status") or "").strip().lower()
    amount = str(post.get("amount") or "").strip()
    productinfo = str(post.get("productinfo") or "").strip()
    firstname = str(post.get("firstname") or "").strip()
    email = str(post.get("email") or "").strip()
    got_hash = str(post.get("hash") or "").strip()

    exp = response_hash(key, txnid, amount, productinfo, firstname, email,
                        status, salt=salt)
    ok = bool(got_hash) and got_hash.lower() == exp.lower()
    if not ok:
        # alternate hash layout (kuch variations me udf order alag hota hai)
        exp2 = _sha512("|".join([salt, status, "", "", "", "", "", email,
                                 firstname, productinfo, amount, txnid,
                                 key]) )
        ok = got_hash.lower() == exp2.lower()

    with _lock:
        d = _read_payments()
        rec = d.get(txnid) or {}
        rec.update({
            "status": ("success" if (ok and status == "success") else
                       ("failed" if ok else "unverified")),
            "payu_status": status, "amount": amount or rec.get("amount"),
            "mihpayid": post.get("mihpayid") or "",
            "mode": post.get("mode") or "",
            "bank_ref_num": post.get("bank_ref_num") or "",
            "verified": ok, "callback_at": _stamp(),
        })
        d[txnid] = rec
        _write_payments(d)
    return ok, rec
