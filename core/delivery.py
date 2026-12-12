"""DELIVERY BOY APP DATA - proof of delivery, COD collection, failed delivery.

Delivery boy app me ye 3 cheezein:
  1. PROOF OF DELIVERY  - photo (base64 upload) + signature
  2. COD COLLECTION    - kitna paisa customer ne diya
  3. FAILED DELIVERY   - reason (standard list) + re-attempt date

State:
  private/delivery.json     - delivery records (PII nahi, par customer
                              name/amount hai to bhi PRIVATE)
  private/pod/              - proof photos (web root ke BAHAR)
"""
import base64
import json
import os
import re
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "delivery.json")
POD_DIR = os.path.join(PRIVATE_DIR, "pod")

_lock = threading.Lock()

# Failed-delivery reasons (standard list - app me dropdown)
FAILED_REASONS = (
    "customer not available",
    "customer refused the parcel",
    "address not reachable",
    "address incomplete",
    "phone not reachable",
    "premises closed",
    "parcel damaged",
    "wrong address",
    "customer rescheduled",
    "payment not ready",
    "other",
)

STATUS_DELIVERED = "delivered"
STATUS_FAILED = "failed"
# "reopened" = delivery record galti se 'delivered' mark ho gaya tha aur
# lead ko wapas FRESH khol diya gaya. Ye record ab terminal NAHI hai -
# lead dobara calling / delivery queue me aa sakta hai.
STATUS_REOPENED = "reopened"


def _stamp():
    # ⚠️ (09-Dec) IST - delivered_at / failed_at ab IST me stamp hote
    #    hain (pehle UTC - settlement ka "aaj" galat din pakadta tha).
    return isttime.stamp()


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


def _all():
    d = _read()
    rec = d.get("deliveries") or {}
    return rec if isinstance(rec, dict) else {}


def get(tracking_id):
    return _all().get(str(tracking_id or "").strip()) or {}


def _safe_name(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s or ""))[:80]


def save_photo(tracking_id, data_b64, kind="pod", by=""):
    """Base64 image ko private folder me save karo -> file name."""
    sid = _safe_name(tracking_id)
    raw = str(data_b64 or "")
    if "," in raw and raw.strip().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:
        return ""
    if not blob or len(blob) > 4 * 1024 * 1024:
        return ""
    try:
        os.makedirs(POD_DIR, exist_ok=True)
        name = "%s_%s_%d_%s.jpg" % (sid, _safe_name(kind),
                                    int(time.time()),
                                    _safe_name(by) or "dp")
        with open(os.path.join(POD_DIR, name), "wb") as f:
            f.write(blob)
        return name
    except Exception:
        return ""


def photo_path(name):
    """Sirf private folder ke andar ki file (path traversal block)."""
    n = _safe_name(name)
    p = os.path.join(POD_DIR, n)
    if os.path.abspath(p).startswith(os.path.abspath(POD_DIR) + os.sep) \
            and os.path.exists(p):
        return p
    return ""


def photos(tracking_id):
    rec = get(tracking_id)
    return list(rec.get("photos") or [])


def record_delivery(tracking_id, by="", cod_amount=None, photos_list=None,
                    signature="", note="", customer_name="", at=None):
    """Delivery successful - proof + COD record."""
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking_id is required"}
    saved = []
    for i, b64 in enumerate(photos_list or []):
        nm = save_photo(sid, b64, kind="pod", by=by)
        if nm:
            saved.append(nm)
    with _lock:
        d = _read()
        rec = d.get("deliveries") or {}
        old = rec.get(sid) or {}
        amt = None
        if cod_amount is not None and str(cod_amount).strip() != "":
            try:
                amt = float(cod_amount)
            except Exception:
                amt = None
        entry = {
            "tracking_id": sid,
            "status": STATUS_DELIVERED,
            "by": str(by or "").strip(),
            "name": str(customer_name or old.get("name") or "").strip(),
            "cod_amount": amt if amt is not None else old.get("cod_amount"),
            "cod_expected": old.get("cod_expected"),
            "photos": (old.get("photos") or []) + saved,
            "signature": str(signature or "").strip() or old.get("signature") or "",
            "note": str(note or "").strip(),
            "delivered_at": at or _stamp(),
            "updated": _stamp(),
            "history": (old.get("history") or []) + [
                {"at": at or _stamp(), "status": STATUS_DELIVERED,
                 "by": str(by or "").strip(), "cod_amount": amt,
                 "photos": len(saved), "note": str(note or "").strip()}],
        }
        rec[sid] = entry
        d["deliveries"] = rec
        d["count"] = len(rec)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) BUG FIX: `_write` ka result ignore hota tha ->
        #    disk full / folder unwritable par bhi API "ok" bolta tha
        #    par POD + COD record gayab ho jata tha (COD settlement
        #    galat, audit trail khaali). Ab fail loudly.
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the delivery record "
                             "(storage error). Please try again.",
                    "delivery": entry, "photos_saved": len(saved)}
    return {"ok": True, "delivery": entry, "photos_saved": len(saved)}


def record_failure(tracking_id, by="", reason="", reattempt_at="", note="",
                   customer_name="", at=None):
    """Delivery fail - reason + re-attempt date."""
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking_id is required"}
    rs = str(reason or "").strip().lower()
    if rs and rs not in FAILED_REASONS:
        rs = "other"
    with _lock:
        d = _read()
        rec = d.get("deliveries") or {}
        old = rec.get(sid) or {}
        entry = {
            "tracking_id": sid,
            "status": STATUS_FAILED,
            "by": str(by or "").strip(),
            "name": str(customer_name or old.get("name") or "").strip(),
            "reason": rs,
            "reattempt_at": str(reattempt_at or "").strip(),
            "note": str(note or "").strip(),
            "photos": old.get("photos") or [],
            "cod_amount": old.get("cod_amount"),
            "failed_at": at or _stamp(),
            "updated": _stamp(),
            "history": (old.get("history") or []) + [
                {"at": at or _stamp(), "status": STATUS_FAILED,
                 "by": str(by or "").strip(), "reason": rs,
                 "reattempt_at": str(reattempt_at or "").strip(),
                 "note": str(note or "").strip()}],
        }
        rec[sid] = entry
        d["deliveries"] = rec
        d["count"] = len(rec)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) same fix - failed delivery ka record save hona
        #    zaroori hai (re-attempt tracking).
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the failed-delivery record "
                             "(storage error). Please try again.",
                    "delivery": entry}
    return {"ok": True, "delivery": entry}


def reopen(tracking_id, by="", note="", customer_name="", at=None):
    """Delivery record ko 'reopened' mark karo (CHANGE TO FRESH).

    ⚠️ USER RULE (12-Dec): "agar humara status [delivered] toh isko change to
       fresh ka option daalo".  Jab DP ne galti se 'delivered' mark kar diya
       ho, to wo order wapas FRESH (dobara calling / delivery) queue me
       chahiye.

    Kya hota hai:
      * `status` = 'reopened'  -> lead ab terminal NAHI hai (app me lock
        nahi, dobara mark kiya ja sakta hai),
      * COD amount settlement se HAT jata hai (cash actually collect nahi
        hua) - amount `cod_amount_before_reopen` + history me bacha rehta
        hai (audit),
      * photos / signature / history BACHE rehte hain - kuch delete nahi
        hota.
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    with _lock:
        d = _read()
        rec = d.get("deliveries") or {}
        old = rec.get(sid) or {}
        if not old:
            return {"ok": True, "reopened": False, "message": "no delivery record"}
        if old.get("status") == STATUS_REOPENED:
            return {"ok": True, "reopened": False, "already": True,
                    "delivery": old}
        stamp = at or _stamp()
        who = str(by or "").strip()
        entry = dict(old)
        entry.update({
            "tracking_id": sid,
            "status": STATUS_REOPENED,
            "by": who or str(old.get("by") or "").strip(),
            "name": str(customer_name or old.get("name") or "").strip(),
            "note": str(note or "").strip(),
            "updated": stamp,
            "reopened_at": stamp,
            "reopened_by": who,
            "reopened_note": str(note or "").strip(),
            "history": (old.get("history") or []) + [
                {"at": stamp, "status": STATUS_REOPENED, "by": who,
                 "cod_amount": old.get("cod_amount"),
                 "photos": len(old.get("photos") or []),
                 "prev_status": old.get("status") or "",
                 "note": str(note or "").strip()}],
        })
        if old.get("cod_amount") is not None:
            entry["cod_amount_before_reopen"] = old.get("cod_amount")
            entry["cod_amount"] = None
        rec[sid] = entry
        d["deliveries"] = rec
        d["count"] = len(rec)
        d["updated"] = stamp
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the reopened delivery record "
                             "(storage error). Please try again.",
                    "delivery": entry}
    return {"ok": True, "reopened": True, "delivery": entry}


def set_expected_cod(tracking_id, amount):
    """Expected COD (assignment ke time shipment price se set hota hai)."""
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking_id is required"}
    try:
        amt = float(amount)
    except Exception:
        return {"ok": False, "error": "amount must be a number"}
    with _lock:
        d = _read()
        rec = d.get("deliveries") or {}
        old = rec.get(sid) or {}
        old["cod_expected"] = amt
        old["updated"] = _stamp()
        rec[sid] = old
        d["deliveries"] = rec
        d["count"] = len(rec)
        # ⚠️ (09-Dec) same fix - expected COD save nahi hua to
        #    settlement galat hoga.
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the expected COD "
                             "(storage error)."}
    return {"ok": True, "tracking_id": sid, "cod_expected": amt}


def settlement(dp=None, day=None):
    """Delivery boy ki COD settlement sheet."""
    day = day or isttime.today()
    rows = []
    tot_cod = 0.0
    tot_exp = 0.0
    for sid, rec in _all().items():
        if dp and str(rec.get("by") or "") != str(dp):
            continue
        if day and not str(rec.get("delivered_at") or
                           rec.get("failed_at") or "").startswith(day):
            continue
        amt = rec.get("cod_amount")
        exp = rec.get("cod_expected")
        try:
            tot_cod += float(amt or 0)
        except Exception:
            pass
        try:
            tot_exp += float(exp or 0)
        except Exception:
            pass
        rows.append({"tracking_id": sid,
                     "status": rec.get("status") or "",
                     "by": rec.get("by") or "",
                     "name": rec.get("name") or "",
                     "cod_expected": exp,
                     "cod_collected": amt,
                     "reason": rec.get("reason") or "",
                     "reattempt_at": rec.get("reattempt_at") or "",
                     "photos": len(rec.get("photos") or []),
                     "delivered_at": rec.get("delivered_at") or "",
                     "failed_at": rec.get("failed_at") or ""})
    rows.sort(key=lambda r: str(r.get("delivered_at") or r.get("failed_at") or ""),
              reverse=True)
    return {"ok": True, "day": day, "dp": dp or "", "total": len(rows),
            "cod_collected": round(tot_cod, 2),
            "cod_expected": round(tot_exp, 2),
            "short": round(max(0.0, tot_exp - tot_cod), 2),
            "rows": rows}


def summary():
    rec = _all()
    delivered = 0
    failed = 0
    cod = 0.0
    reattempt = []
    for sid, r in rec.items():
        if (r.get("status") or "") == STATUS_DELIVERED:
            delivered += 1
            try:
                cod += float(r.get("cod_amount") or 0)
            except Exception:
                pass
        elif (r.get("status") or "") == STATUS_FAILED:
            failed += 1
            if r.get("reattempt_at"):
                reattempt.append({"tracking_id": sid,
                                  "reattempt_at": r.get("reattempt_at"),
                                  "reason": r.get("reason") or "",
                                  "by": r.get("by") or ""})
    return {"ok": True, "total": len(rec), "delivered": delivered,
            "failed": failed, "cod_collected": round(cod, 2),
            "reattempt": reattempt[:100],
            "reasons": list(FAILED_REASONS)}
