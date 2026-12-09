"""AUTO CUSTOMER CONTACT - single tracking ID kholte hi customer details.

Problem: shipment ka operational data (status / item / COD / hub) multi-track
se aata hai, lekin CUSTOMER CONTACT (naam / address / city / state / pincode)
sirf per-ID `track` endpoint se aata hai - jo 30-45 second leta hai. Isliye
user ko pehle manually single search karna padta tha, phir shipment kholna
padta tha.

Is module se:
  * GET /api/shipments/<id> turant return karta hai (jo data hai wo)
  * customer contact missing ho to ek BACKGROUND job start hota hai
    (nginx ka 60 s hard timeout kabhi nahi toota)
  * UI job poll karta hai - jaise hi PII aa jaaye, modal apne aap refresh
    ho jaata hai. User ko kuch karne ki zaroorat nahi.

PII PRIVATE file me rehta hai (`private/detail_pii.json`) - public repo me
customer ka naam / address kabhi commit nahi hota.
"""
import threading
import time

try:
    from core import ingest, jobs, store, tms
except ImportError:                     # direct module import
    from . import ingest, jobs, store, tms  # type: ignore

_lock = threading.Lock()

# sid -> job_id (ek shipment pe ek hi contact fetch chalega)
_inflight = {}
# sid -> timestamp (fail hone ke baad thoda cooldown - har baar open karne
# par TMS hit na ho)
_fail_until = {}

# fail hone ke baad kitni der baad retry kare
RETRY_COOLDOWN = int(180)

# Customer Contact block me dikhane wale fields
CONTACT_FIELDS = ("customer_name", "address1", "address2", "city", "state",
                  "pincode", "hub_display_name", "hub_name", "hub_city",
                  "hub_address", "zone", "coc_code", "merchant_id")


def has_contact(detail):
    """Detail me customer contact mojood hai ya nahi."""
    if not detail or not isinstance(detail, dict):
        return False
    if detail.get("customer_name"):
        return True
    if detail.get("address1") or detail.get("address2"):
        return True
    if detail.get("pincode"):
        return True
    return False


def need_contact(detail):
    """Customer contact chahiye ya nahi."""
    return not has_contact(detail)


def contact_of(detail):
    """Sirf contact fields (UI ke liye)."""
    detail = detail or {}
    return {k: detail.get(k) for k in CONTACT_FIELDS if detail.get(k)}


def _fetch(sid):
    """TMS se detail laao aur app data me merge karo.

    Sirf PII (customer contact) merge hota hai - shipment row ko dobara
    build nahi karte (warna bag_shipments_in_batch jaise fields reset ho
    jaate). Agar shipment app me hi nahi hai to nayi row bana dete hain.
    """
    rec = tms.track_one(sid, with_detail=True, owner="web-contact-fill") or {}
    if not rec or rec.get("_error"):
        return {"ok": False, "shipment_id": sid,
                "error": (rec or {}).get("_error") or "not found"}
    store.load()
    # ⚠️ `get` (not `get_full`) - agar shipments row hi nahi hai to nayi
    #    row banao (items-only pseudo row se PII merge nahi karna).
    known = (store.get(sid) or {})
    if not known:
        # shipment app data me nahi hai - nayi row bana do
        try:
            ingest.merge_shipments({sid: rec}, store.DATA_DIR)
        except Exception as e:
            # ⚠️ (09-Dec) storage error pe chup-chaap ignore mat karo -
            #    pehle ye "customer detail nahi mila" dikhta tha aur 180s
            #    cooldown lag jata tha (user ko galat message milta tha).
            return {"ok": False, "shipment_id": sid,
                    "error": "Could not store the shipment: %s" % e}
    # customer contact -> PRIVATE PII file (purana data kabhi mita nahi)
    try:
        ingest.merge_details({sid: rec})
    except Exception as e:
        # ⚠️ (09-Dec) storage error = alag reason (user ko batana hai)
        return {"ok": False, "shipment_id": sid,
                "error": "Could not store the customer detail: %s" % e}
    try:
        store.reload()
    except Exception:
        pass
    d = store.detail(sid) or {}
    return {"ok": True, "shipment_id": sid,
            "has_contact": has_contact(d),
            "contact": contact_of(d)}


def _run_job(sid, progress):
    """Job body - fetch + inflight cleanup + fail cooldown."""
    try:
        out = _fetch(sid)
    except Exception as e:
        out = {"ok": False, "shipment_id": sid,
               "error": "%s: %s" % (type(e).__name__, e)}
    with _lock:
        _inflight.pop(sid, None)
    if out.get("ok") and out.get("has_contact"):
        with _lock:
            _fail_until.pop(sid, None)
    elif out.get("error") and "Could not store" in str(out.get("error")):
        # ⚠️ (09-Dec) STORAGE failure par cooldown NAHI lagta - warna user
        #    ko 180 second "customer detail nahi mila" dikhta rehta hai
        #    jabki asli problem server ka storage hai (turant retry
        #    karne se theek ho sakta hai).
        with _lock:
            _fail_until.pop(sid, None)
    else:
        with _lock:
            _fail_until[sid] = time.time() + RETRY_COOLDOWN
    return out


def start(sid):
    """Background me customer contact fetch karo.

    Returns {"ok":True,"job_id":"...","pending":True} jab job chalu hua.
    """
    sid = str(sid or "").strip()
    if not sid:
        return {"ok": False, "error": "Shipment ID is required"}
    with _lock:
        jid = _inflight.get(sid)
        if jid:
            return {"ok": True, "job_id": jid, "pending": True, "already": True}
        wait = (_fail_until.get(sid) or 0) - time.time()
        if wait > 0:
            return {"ok": False, "pending": False, "retry_after": int(wait),
                    "error": "Customer detail abhi nahi mila - %d second baad "
                             "dobara try karo" % int(wait)}
    job_id = jobs.start(lambda p: _run_job(sid, p), kind="contact",
                        meta={"shipment_id": sid})
    with _lock:
        _inflight[sid] = job_id
    return {"ok": True, "job_id": job_id, "pending": True}


def status(sid):
    """Contact ka current state (UI polling ke liye)."""
    sid = str(sid or "").strip()
    store.load()
    d = store.detail(sid) or {}
    with _lock:
        jid = _inflight.get(sid)
        retry = int(max(0, (_fail_until.get(sid) or 0) - time.time()))
    job = jobs.get(jid) if jid else None
    return {"ok": True, "shipment_id": sid,
            "has_contact": has_contact(d),
            "pending": bool(jid),
            "job": job,
            "retry_after": retry,
            "contact": contact_of(d)}
