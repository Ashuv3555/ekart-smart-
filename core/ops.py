"""OPS - call log, lead status, hub assignment aur app (DP/TC) accounts.

Ye module poore "calling + delivery" flow ka data layer hai. Saara data
PRIVATE folder me rehta hai (gitignored) - public repo me koi customer PII,
staff mobile ya password nahi jaata.

Files (data/private/ ya hosting par ../private/):
  calls.json        {"calls": {"<tracking_id>": [call, ...]}}
  lead_status.json  {"status": {"<tracking_id>": {status, outcome, at, by}}}
  hubs.json         {"hubs": {"<hub name>": {dp, dp_name, bridge, pin, at}}}
  app_users.json    {"users": [{mobile, name, role, pass_hash, salt, ...}]}
  app_tokens.json   {"tokens": {"<token>": {mobile, role, created, expires}}}

Flow:
  telecaller  ->  submit (mobile / landmark / other address / feedback)
               ->  lead status change  ->  next lead auto-load
  delivery boy ->  hub-wise parcels  ->  delivered / cancelled mark
  admin       ->  call log, call count per lead, delivered + cancelled list
  HR          ->  who is working / idle / live / offline and what they do
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

try:
    from core import bridgevalid, paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import bridgevalid  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
CALLS_FILE = os.path.join(PRIVATE_DIR, "calls.json")
STATUS_FILE = os.path.join(PRIVATE_DIR, "lead_status.json")
HUBS_FILE = os.path.join(PRIVATE_DIR, "hubs.json")
USERS_FILE = os.path.join(PRIVATE_DIR, "app_users.json")
TOKENS_FILE = os.path.join(PRIVATE_DIR, "app_tokens.json")

_lock = threading.RLock()

# ── lead / delivery statuses ─────────────────────────────────────────────
STATUS_PENDING = "pending"
# "lead" = lead ko wapas open/retry kiya gaya. Lead open hone par DP + TC
# assignment rules dobara chalti hain aur wahi lead retry queue me rehta hai.
STATUS_LEAD = "lead"
STATUS_CALLED = "called"
STATUS_CONFIRMED = "confirmed"
STATUS_DELIVERED = "delivered"
STATUS_NOT_DELIVERED = "not_delivered"
# "busy" = delivery boy ne customer par busy mark kiya. Order close nahi hota;
# wahi DP aur wahi TC lead par retry kar sakte hain.
STATUS_BUSY = "busy"
STATUS_CANCELLED = "cancelled"
STATUS_RTO = "rto"

ALL_STATUSES = (STATUS_PENDING, STATUS_LEAD, STATUS_CALLED, STATUS_CONFIRMED,
                 STATUS_DELIVERED, STATUS_NOT_DELIVERED, STATUS_BUSY,
                 STATUS_CANCELLED, STATUS_RTO)

# Terminal status ke baad lead retry queue se permanent hat jata hai.
# RTO bhi terminal hai (cancelled ke barabar).
TERMINAL_STATUSES = (STATUS_DELIVERED, STATUS_CANCELLED, STATUS_RTO)

# ⚠️ (15-Dec round-43) USER RULE: "failed / cancelled / already received
#    karne par calls DUBARA nahi aayengi dial ke liye jab tak admin status
#    change na kare". In statuses wale leads app ki dial/retry queue me
#    wapas NAHI aate - sirf "Blocked" section me dikhte hain (details +
#    kisne change kiya). Admin web se status change kare to wapas aate hain.
DIAL_BLOCKED_STATUSES = (STATUS_DELIVERED, STATUS_CANCELLED, STATUS_RTO,
                         STATUS_NOT_DELIVERED)


def is_dial_blocked(status):
    """True = ye lead dial/retry queue me wapas nahi aayegi (admin reopen)."""
    return str(status or "").strip().lower() in DIAL_BLOCKED_STATUSES


def is_terminal(status):
    """True agar status lead retry queue ko permanently band kar deta hai."""
    return str(status or "").strip().lower() in TERMINAL_STATUSES


def terminal_conflict(current_status, next_status):
    """Terminal lead ko non-terminal status se badalne se rokta hai.

    Admin ke explicit audited edit ko is core helper se nahi rokte; woh
    ``admin`` path par alag se handle hota hai.  App updates ke liye
    conflict message/flag yahan se consistently milta hai.
    """
    cur = str(current_status or "").strip().lower()
    nxt = str(next_status or "").strip().lower()
    return bool(cur in TERMINAL_STATUSES and nxt and nxt != cur)

# Non-terminal lead statuses. In par wahi tracking ID delivery / calling
# retry me eligible rehta hai; sirf exclusion ya terminal status use hata
# deti hai.
# ⚠️ (16-Dec round-51) USER RULE: "status change karte hi agla lead
#    aani chahiye" - CONFIRMED is list se HATA (confirm karte hi lead
#    TC queue se nikal jati hai aur agla lead auto aata hai).
RETRY_STATUSES = (STATUS_PENDING, STATUS_LEAD, STATUS_CALLED,
                   STATUS_BUSY)

# telecaller feedback ke options (app + web dono)
# "confirmed" = customer ne call confirm kar liya -> order delivery boy ko
# jaata hai (hub-wise).
# "called" bhi supported outcome hai: generic contact record / legacy clients
# isko bhejte hain. Isko allowed rakhna zaroori hai, warna valid legacy
# request ko unsupported samajh kar 400 ho jayega.
OUTCOMES = ("called", "delivered", "confirmed", "not_delivered", "busy",
             "cancelled", "rto", "callback", "wrong_number",
             "not_interested", "lead")

ROLES = ("tc", "dp", "both")


# ── file helpers ─────────────────────────────────────────────────────────
def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except Exception:
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    _replace(tmp, path)


def _replace(tmp, path, tries=6):
    """os.replace with retry (Windows me antivirus/indexer file lock karta hai)."""
    import time as _t
    last = None
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError as e:      # WinError 5 - file locked
            last = e
            _t.sleep(0.25 * (i + 1))
        except OSError as e:
            last = e
            if i >= tries - 1:
                raise
            _t.sleep(0.25 * (i + 1))
    if last:
        raise last


def _stamp():
    # ⚠️ (09-Dec) IST - server UTC hai, team IST me kaam karti hai.
    #    Pehle `time.strftime` UTC de raha tha (call log / lead status
    #    / hub "at" 5:30 peeche dikhta tha).
    return isttime.stamp()


def _s(v):
    """Koi bhi value -> safe string (dict/list/int par crash nahi).

    ⚠️ (09-Dec) JSON body me int/dict aa sakta hai -> `.strip()`
    AttributeError -> 500 crash. Ye helper har user-input string
    field par laga hai.
    """
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v).strip()
    return ""


def norm_mobile(m):
    d = re.sub(r"\D", "", str(m or ""))
    if len(d) == 10:
        return d
    if len(d) == 12 and d.startswith("91"):
        return d[2:]
    return d or str(m or "").strip()


# ── CALL LOG ─────────────────────────────────────────────────────────────
def calls_map():
    return _read(CALLS_FILE, {}).get("calls") or {}


def calls_for(tracking_id):
    return list(calls_map().get(str(tracking_id).strip()) or [])


def call_count(tracking_id):
    return len(calls_for(tracking_id))


def last_call(tracking_id):
    c = calls_for(tracking_id)
    return c[-1] if c else None


def log_call(tracking_id, by="", name="", feedback="", customer_mobile="",
             landmark="", alt_address="", outcome="", extra=None):
    """Ek call record add karo. Return: {"ok":True,"count":n,"call":rec}"""
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    rec = {
        "at": _stamp(),
        "by": norm_mobile(by),
        "name": _s(name),
        "feedback": _s(feedback),
        "customer_mobile": norm_mobile(customer_mobile),
        "landmark": _s(landmark),
        "alt_address": _s(alt_address),
        "outcome": _s(outcome),
    }
    if extra:
        rec["extra"] = extra
    with _lock:
        data = _read(CALLS_FILE, {})
        m = data.get("calls") or {}
        m.setdefault(sid, []).append(rec)
        data["calls"] = m
        data["count"] = sum(len(v) for v in m.values())
        data["updated"] = _stamp()
        _write(CALLS_FILE, data)
    return {"ok": True, "count": len(m.get(sid) or []), "call": rec}


def remove_calls(tracking_ids):
    """Call log entries hatao (per tracking ID). Returns kitne call hataye.

    ⚠️ (10-Dec) "Remove call" button - admin web par order ka call history
    delete karta hai (assignment ke saath). Ye DESTRUCTIVE hai - isliye
    sirf explicit admin action se call hota hai (audit log me likha jata
    hai).
    """
    ids = [str(x).strip() for x in (tracking_ids or [])
           if str(x or "").strip()]
    if not ids:
        return 0
    n = 0
    with _lock:
        data = _read(CALLS_FILE, {})
        m = data.get("calls") or {}
        for sid in ids:
            lst = m.get(sid) or []
            if lst:
                n += len(lst)
                del m[sid]
        data["calls"] = m
        data["count"] = sum(len(v) for v in m.values())
        data["updated"] = _stamp()
        _write(CALLS_FILE, data)
    return n


def call_report(limit=0):
    """Poora call log - admin reporting ke liye."""
    m = calls_map()
    rows = []
    for sid, lst in m.items():
        for i, c in enumerate(lst):
            rows.append(dict(c, tracking_id=sid,
                             call_no=i + 1,
                             calls_for_lead=len(lst)))
    rows.sort(key=lambda r: (r.get("at") or ""), reverse=True)
    if limit and limit > 0:
        rows = rows[:limit]
    return rows


def call_stats():
    """Per telecaller summary - 'kaun kitne calls kiya'."""
    m = calls_map()
    per_user = {}
    per_lead = {}
    for sid, lst in m.items():
        per_lead[sid] = len(lst)
        for c in lst:
            k = c.get("by") or "unknown"
            u = per_user.setdefault(k, {"mobile": k, "name": "",
                                        "calls": 0, "leads": set(),
                                        "last_at": ""})
            u["calls"] += 1
            u["leads"].add(sid)
            if c.get("name"):
                u["name"] = c["name"]
            if (c.get("at") or "") > u["last_at"]:
                u["last_at"] = c["at"]
    out = []
    for u in per_user.values():
        u["leads"] = len(u["leads"])
        out.append(u)
    out.sort(key=lambda u: -u["calls"])
    return {"total_calls": sum(per_lead.values()),
            "leads_called": len(per_lead),
            "per_user": out}


# ── TEAM CHANGES (audit trail) ───────────────────────────────────────────
# USER RULE (10-Dec): "DELIVERY BOY YA TELECALLER KOI BHI CHANGES KREGA
# USKI LIST CHAIYE MUJHE" + admin ke khud ke status changes bhi.
#
# ⚠️ YE "HUMARA" update hai - TMS ka delivery / cancellation status alag
#    hai (wo TMS se aata hai, refresh-all-statuses se update hota hai).
#    Ye list sirf hamari team (TC + DP) ke updates + admin ke edits dikhati
#    hai - TMS status ko kabhi touch nahi karti.
AUDIT_FILE = os.path.join(PRIVATE_DIR, "team_changes.json")
AUDIT_MAX = 3000


def _audit_append(entry):
    """Team change ka audit record (chhota, rotate hota hai)."""
    try:
        with _lock:
            data = _read(AUDIT_FILE, {})
            lst = data.get("changes") or []
            lst.append(entry)
            lst = lst[-AUDIT_MAX:]
            data["changes"] = lst
            data["count"] = len(lst)
            data["updated"] = _stamp()
            _write(AUDIT_FILE, data)
        return True
    except Exception:
        return False


def _audit_append_many(entries):
    """Ek saath kai audit records (bulk status change - file 1 baar write)."""
    try:
        entries = [e for e in (entries or []) if isinstance(e, dict)]
        if not entries:
            return False
        with _lock:
            data = _read(AUDIT_FILE, {})
            lst = data.get("changes") or []
            lst.extend(entries)
            lst = lst[-AUDIT_MAX:]
            data["changes"] = lst
            data["count"] = len(lst)
            data["updated"] = _stamp()
            _write(AUDIT_FILE, data)
        return True
    except Exception:
        return False


def _team_roles():
    """mobile -> {name, role} (leads.team se)."""
    out = {}
    try:
        from core import leads
        for m in (leads.team() or []):
            mob = str(m.get("mobile") or "")
            if mob:
                out[mob] = {"name": str(m.get("name") or ""),
                            "role": str(m.get("role") or "")}
    except Exception:
        pass
    return out


def team_changes(limit=100, kind="", role=""):
    """Team ke saare changes - kaun, kab, kis lead par, kya change kiya.

    Sources (sirf "humare" updates):
      * calls.json     -> telecaller ka call / status update
      * delivery.json  -> delivery boy ka delivered / failed update
      * lead_status.json -> lead ka current status (last change)
      * team_changes.json -> admin ke khud ke status edits (audit)
    """
    roles = _team_roles()
    rows = []

    def _who(mob, name="", default_role=""):
        t = roles.get(str(mob or "")) or {}
        return (name or t.get("name") or mob or "unknown",
                t.get("role") or default_role)

    # 1) telecaller calls
    try:
        for sid, lst in (calls_map() or {}).items():
            for c in (lst or []):
                nm, rl = _who(c.get("by"), c.get("name"))
                rows.append({
                    "at": c.get("at") or "", "kind": "call",
                    "tracking_id": sid,
                    "who": nm, "by": c.get("by") or "",
                    "role": rl or "tc",
                    "change": c.get("outcome") or c.get("feedback") or "call",
                    "detail": c.get("feedback") or "",
                    "landmark": c.get("landmark") or "",
                })
    except Exception:
        pass

    # 2) delivery boy updates
    try:
        from core import delivery
        for sid, rec in (delivery._all() or {}).items():
            if not isinstance(rec, dict):
                continue
            at = (rec.get("delivered_at") or rec.get("failed_at")
                  or rec.get("updated") or "")
            # ⚠️ delivery record ka "name" CUSTOMER ka naam hai - DP ka
            #    naam roster se lena hai ( warna "who" me customer dikhta).
            nm, rl = _who(rec.get("by"), "")
            st = rec.get("status") or ""
            rows.append({
                "at": at, "kind": "delivery",
                "tracking_id": sid,
                "who": nm, "by": rec.get("by") or "",
                "role": rl or "dp",
                "change": st,
                "detail": (rec.get("reason") or rec.get("note") or ""),
                "cod": rec.get("cod_amount"),
                "photos": len(rec.get("photos") or []),
            })
    except Exception:
        pass

    # 3) lead status (last change per lead)
    try:
        for sid, rec in (status_map() or {}).items():
            if not isinstance(rec, dict):
                continue
            # admin ne edit kiya hai -> role "admin" (TC wala nahi)
            _is_admin = bool(rec.get("edited_by"))
            nm, rl = _who(rec.get("by"), rec.get("name"),
                          "admin" if _is_admin else "tc")
            prev = rec.get("prev_status") or ""
            rows.append({
                "at": rec.get("at") or "", "kind": "status",
                "tracking_id": sid,
                "who": nm, "by": rec.get("by") or "",
                "role": rl,
                "change": rec.get("status") or "",
                "detail": rec.get("note") or "",
                "from_status": prev,
                "to_status": rec.get("status") or "",
            })
    except Exception:
        pass

    # 4) admin ke khud ke edits (audit)
    try:
        data = _read(AUDIT_FILE, {})
        for e in (data.get("changes") or []):
            if not isinstance(e, dict):
                continue
            nm = e.get("name") or e.get("by") or "admin"
            _kind = e.get("kind") or "status_edit"
            # ⚠️ (12-Dec round-25) 'status_reopen' = change to fresh -
            #    UI me "fresh" dikhana hai (blank status).
            _chg = (e.get("to_status") or "")
            if _kind == "status_clear":
                _chg = "blank"
            elif _kind == "status_reopen":
                _chg = "fresh"
            rows.append({
                "at": e.get("at") or "", "kind": _kind,
                "tracking_id": e.get("tracking_id") or "",
                "who": nm, "by": e.get("by") or "",
                # ⚠️ (12-Dec round-25) role ab audit entry se aata hai -
                #    "change to fresh" jaise DP actions 'admin' nahi hain.
                "role": e.get("role") or "admin",
                "change": _chg,
                "detail": e.get("note") or "",
                "from_status": e.get("from_status") or "",
                "to_status": e.get("to_status") or "",
                "from_outcome": e.get("from_outcome") or "",
                "to_outcome": e.get("to_outcome") or "",
            })
    except Exception:
        pass

    k = str(kind or "").strip().lower()
    if k:
        rows = [r for r in rows if (r.get("kind") or "") == k]
    rl = str(role or "").strip().lower()
    if rl:
        rows = [r for r in rows if (r.get("role") or "") == rl]
    rows.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    try:
        lim = int(limit or 100)
    except Exception:
        lim = 100
    lim = max(1, min(lim, 1000))
    return rows[:lim]


def status_map():
    return _read(STATUS_FILE, {}).get("status") or {}


# ── DURABLE STATUS HISTORY (per shipment) ────────────────────────────────
# The current status map is intentionally small, but an admin must be able
# to undo the last TC/DP/Ashu correction without losing the audit trail.
# History lives beside the current map in lead_status.json and is kept per
# shipment (bounded, so a very busy lead cannot grow the file forever).
HISTORY_MAX_PER_SHIPMENT = 200
HISTORY_MAX_SHIPMENTS = 20000


def _history_map(data):
    hist = data.get("history")
    if not isinstance(hist, dict):
        hist = {}
        data["history"] = hist
    return hist


def _history_append(data, sid, event):
    """Append one immutable status-change event to the durable history."""
    hist = _history_map(data)
    lst = hist.get(sid)
    if not isinstance(lst, list):
        lst = []
    e = dict(event or {})
    e.setdefault("at", _stamp())
    e.setdefault("tracking_id", sid)
    e["seq"] = len(lst) + 1
    lst.append(e)
    if len(lst) > HISTORY_MAX_PER_SHIPMENT:
        del lst[:-HISTORY_MAX_PER_SHIPMENT]
    hist[sid] = lst
    # Bound the number of shipment histories as a second line of defence.
    if len(hist) > HISTORY_MAX_SHIPMENTS:
        ranked = sorted(hist.items(),
                        key=lambda kv: str((kv[1] or [{}])[-1].get("at") or ""))
        for _sid, _events in ranked[:len(hist) - HISTORY_MAX_SHIPMENTS]:
            hist.pop(_sid, None)


def status_history(tracking_id, limit=100):
    """Durable status events for one shipment (newest first)."""
    sid = str(tracking_id or "").strip()
    if not sid:
        return []
    data = _read(STATUS_FILE, {})
    hist = data.get("history") or {}
    rows = list(hist.get(sid) or [])
    try:
        n = max(1, min(int(limit or 100), 500))
    except Exception:
        n = 100
    return list(reversed(rows[-n:]))


def _actor_role(mobile, admin=False, name=""):
    """Actor role for the durable audit trail."""
    if admin:
        return "admin"
    mob = str(mobile or "").strip()
    try:
        from core import leads
        for member in (leads.team() or []):
            if str(member.get("mobile") or "") == mob:
                return str(member.get("role") or "team")
    except Exception:
        pass
    return "team"


def _status_event(action, sid, old, new_status, outcome, by, name, note,
                  role="", at=""):
    """Normalized status history event."""
    return {
        "at": at or _stamp(),
        "action": str(action or "set"),
        "tracking_id": sid,
        "from_status": str((old or {}).get("status") or ""),
        "to_status": str(new_status or ""),
        "from_outcome": str((old or {}).get("outcome") or ""),
        "to_outcome": str(outcome or ""),
        "by": str(by or ""),
        "actor": str(by or ""),
        "name": str(name or ""),
        "actor_name": str(name or ""),
        "actor_role": str(role or "team"),
        "note": str(note or ""),
    }


def get_status(tracking_id):
    return status_map().get(str(tracking_id or "").strip()) or {}


def set_status(tracking_id, status=STATUS_CALLED, outcome="", by="",
               name="", note="", admin=False, prev=None):
    """Lead ka status set karo.

    ⚠️ `admin=True` -> admin ne apna haath se status change kiya
       (fake / mistaken change theek karna). Ye AUDIT me likha jata hai
       taaki "Team changes" list me dikhe (kaun, kab, kya change kiya).
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    st = _s(status).lower() or STATUS_CALLED
    if st not in ALL_STATUSES:
        st = STATUS_CALLED
    # TC / DP ka "by" = mobile (norm_mobile) - admin ka = raw admin id
    # ("admin1" ko norm_mobile "1" bana deta tha - isliye admin ke liye
    #  raw value rakhte hain).
    who = _s(by) if admin else norm_mobile(by)
    out_val = _s(outcome)
    actor_role = _actor_role(who, admin=admin, name=name)
    rec = {"status": st, "outcome": out_val,
           "by": who, "name": _s(name),
           "actor_role": actor_role,
           "note": _s(note), "at": _stamp()}
    old = {}
    with _lock:
        data = _read(STATUS_FILE, {})
        m = data.get("status") or {}
        old = m.get(sid) or {}
        # admin ne outcome nahi diya -> naye status ke saath consistent
        # rakhte hain (purana outcome record me + audit me bachega).
        if admin and not out_val:
            out_val = st
            rec["outcome"] = out_val
        if admin:
            rec["prev_status"] = old.get("status") or ""
            rec["prev_outcome"] = old.get("outcome") or ""
            rec["edited_at"] = rec["at"]
            rec["edited_by"] = who
        m[sid] = rec
        data["status"] = m
        _history_append(data, sid, _status_event(
            "status_edit" if admin else "status_change", sid, old, st,
            out_val, who, name, note, role=actor_role, at=rec["at"]))
        data["count"] = len(m)
        data["updated"] = _stamp()
        _write(STATUS_FILE, data)
    if admin:
        _audit_append({
            "at": rec["at"], "kind": "status_edit",
            "tracking_id": sid,
            "by": rec["by"], "name": rec["name"],
            "from_status": old.get("status") or "",
            "to_status": st,
            "from_outcome": old.get("outcome") or "",
            "to_outcome": rec["outcome"],
            "outcome": rec["outcome"], "note": rec["note"],
        })
    return {"ok": True, "status": rec, "previous": old.get("status") or ""}


def set_status_bulk(ids, status=STATUS_CALLED, outcome="", by="", name="",
                    note="", admin=True):
    """Ek saath kai leads ka status change (BULK) - file ek hi baar write.

    Single `set_status` ki same semantics, bas performance ke liye ek hi
    read/write (1000+ leads bhi seconds me).
    """
    sid_list = []
    for x in (ids or []):
        s = str(x or "").strip()
        if s and s not in sid_list:
            sid_list.append(s)
    if not sid_list:
        return {"ok": False, "error": "no tracking ids", "rows": []}
    st = _s(status).lower() or STATUS_CALLED
    if st not in ALL_STATUSES:
        st = STATUS_CALLED
    who = _s(by) if admin else norm_mobile(by)
    out_val = _s(outcome)
    if admin and not out_val:
        out_val = st
    actor_role = _actor_role(who, admin=admin, name=name)
    now = _stamp()
    rows = []
    audits = []
    with _lock:
        data = _read(STATUS_FILE, {})
        m = data.get("status") or {}
        for sid in sid_list:
            old = m.get(sid) or {}
            rec = {"status": st, "outcome": out_val, "by": who,
                   "name": _s(name), "actor_role": actor_role,
                   "note": _s(note), "at": now}
            if admin:
                rec["prev_status"] = old.get("status") or ""
                rec["prev_outcome"] = old.get("outcome") or ""
                rec["edited_at"] = now
                rec["edited_by"] = who
            m[sid] = rec
            _history_append(data, sid, _status_event(
                "status_edit" if admin else "status_change", sid, old, st,
                out_val, who, name, note, role=actor_role, at=now))
            rows.append({"tracking_id": sid, "status": st,
                         "previous": old.get("status") or "",
                         "outcome": out_val})
            if admin:
                audits.append({
                    "at": now, "kind": "status_edit",
                    "tracking_id": sid, "by": who, "name": _s(name),
                    "from_status": old.get("status") or "",
                    "to_status": st,
                    "from_outcome": old.get("outcome") or "",
                    "to_outcome": out_val,
                    "outcome": out_val, "note": _s(note),
                })
        data["status"] = m
        data["count"] = len(m)
        data["updated"] = now
        _write(STATUS_FILE, data)
    if admin and audits:
        _audit_append_many(audits)
    return {"ok": True, "updated": len(rows), "status": st, "rows": rows}


def clear_status_bulk(ids, by="", note="", admin=True, force=False,
                     action="status_clear", actor_role=""):
    """BULK blank (dobara calling) - delivered lead block (force se override).

    ⚠️ (12-Dec round-25) `force=True` + delivery record (POD) ho to wo
       record bhi 'reopened' mark ho jata hai (delivery.reopen) - warna
       lead blank hone ke baad bhi terminal lock chala rehta aur COD
       settlement me galat paisa count hota.
    """
    sid_list = []
    for x in (ids or []):
        s = str(x or "").strip()
        if s and s not in sid_list:
            sid_list.append(s)
    if not sid_list:
        return {"ok": False, "error": "no tracking ids", "rows": []}
    delivered = {}
    delivered_st = "delivered"
    try:
        from core import delivery
        delivered = delivery._all() or {}
        delivered_st = delivery.STATUS_DELIVERED
    except Exception:
        delivered = {}
    act = str(action or "status_clear").strip() or "status_clear"
    now = _stamp()
    rows = []
    audits = []
    skipped = []
    with _lock:
        data = _read(STATUS_FILE, {})
        m = data.get("status") or {}
        for sid in sid_list:
            old = m.get(sid) or {}
            d = delivered.get(sid) or {}
            app_terminal = str(old.get("status") or "").lower() in TERMINAL_STATUSES
            delivered_done = (d.get("status") or "") == delivered_st
            if not force and (app_terminal or delivered_done):
                skipped.append(sid)
                msg = ("ye lead terminal status me hai - status blank nahi "
                       "kar sakte (force se kar sakte ho)")
                if delivered_done:
                    msg = ("ye lead DELIVER ho chuki hai - status blank nahi "
                           "kar sakte (force se kar sakte ho)")
                rows.append({"tracking_id": sid, "status": "error",
                             "previous": old.get("status") or "",
                             "cleared": False,
                             "error": msg})
                continue
            # ── POD record bhi kholo (force) - COD settlement se hat jayega
            pod_reopened = False
            if delivered_done:
                try:
                    from core import delivery as _dl
                    _r = _dl.reopen(sid, by=by,
                                    note=note or "Change to fresh - delivery "
                                                 "mark galti se laga tha")
                    pod_reopened = bool(_r.get("reopened"))
                except Exception:
                    pod_reopened = False
            existed = m.pop(sid, None) is not None
            # ⚠️ (19-Dec round-87) status clear करने के साथ calls भी हटाएं
            # ताकि reopen के बाद lead fresh queue में वापस आ सके
            try:
                from core import store as _store_mod
                cm_path = _store_mod.PRIVATE_DIR + "/calls.json"
                cm_data = _read(cm_path, {}) if __import__("os").path.exists(cm_path) else {}
                if sid in cm_data:
                    del cm_data[sid]
                    _write(cm_path, cm_data)
            except Exception:
                pass
            _history_append(data, sid, _status_event(
                act, sid, old, "", "", by, "", note,
                role=actor_role or ("admin" if admin else
                                    _actor_role(by, admin=False)),
                at=now))
            rows.append({"tracking_id": sid, "status": "",
                         "previous": old.get("status") or "",
                         "cleared": existed, "pod_reopened": pod_reopened,
                         "error": ""})
            audits.append({
                "at": now, "kind": act, "tracking_id": sid,
                "by": _s(by), "name": "",
                "role": actor_role or ("admin" if admin else
                                       _actor_role(by, admin=False)),
                "from_status": old.get("status") or "", "to_status": "",
                "from_outcome": old.get("outcome") or "", "to_outcome": "",
                "pod_reopened": pod_reopened, "note": _s(note),
            })
        data["status"] = m
        data["count"] = len(m)
        data["updated"] = now
        _write(STATUS_FILE, data)
    if audits:
        _audit_append_many(audits)
    return {"ok": not skipped, "updated": len(rows) - len(skipped),
            "skipped": len(skipped), "skipped_ids": skipped, "rows": rows}


def reopen_fresh(tracking_id, by="", name="", note="", admin=False,
                 force=False):
    """CHANGE TO FRESH - galti se 'delivered' mark ki hui lead ko wapas
    fresh (dobara calling / delivery) queue me kholo.

    ⚠️ USER RULE (12-Dec): "ye delivered status kiska dia hua hai tms ka ya
       fir humare delivery boy ka - agar humara status toh isko change to
       fresh ka option daalo".

    Sirf HAMARA status (lead_status.json) khola jaata hai. TMS ka delivered
    status kabhi nahi khulta - wo exclusion rule se handle hota hai
    (TMS delivered -> shipment EXCLUDE).

    Kya hota hai:
      * lead_status.json se status entry hat jati hai -> lead fresh queue me,
      * delivery.json ka POD record 'reopened' ho jata hai (COD settlement
        se hat jata hai; photos / history audit me bache rehte hain),
      * durable history + team_changes audit me entry (kaun, kab, kyun).
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    old = get_status(sid)
    cur = str((old or {}).get("status") or "").strip().lower()
    pod_status = ""
    try:
        from core import delivery
        pod_status = str((delivery.get(sid) or {}).get("status")
                         or "").strip().lower()
    except Exception:
        pod_status = ""
    if cur not in TERMINAL_STATUSES and pod_status != "delivered":
        return {"ok": False,
                "error": "ye lead terminal status me nahi hai (status: %s) - "
                         "change to fresh ki zaroorat nahi" % (cur or "blank")}
    who = _s(by) if admin else norm_mobile(by)
    actor_role = "admin" if admin else _actor_role(who, admin=False)
    r = clear_status_bulk(
        [sid], by=who,
        note=note or "Change to fresh - delivery mark galti se laga tha",
        admin=True, force=True, action="status_reopen",
        actor_role=actor_role)
    rows = r.get("rows") or []
    row = rows[0] if rows else {}
    if row.get("error"):
        return {"ok": False, "error": row.get("error")}
    return {"ok": True, "cleared": True, "previous": cur,
            "pod_reopened": bool(row.get("pod_reopened")),
            "message": "Lead ka status blank ho gaya - dobara calling / "
                       "delivery ho sakti hai."}


def clear_status(tracking_id, by="", note="", admin=False, force=False):
    """Lead ka status BLANK kar do (dobara calling ke liye).

    ⚠️ USER RULE (11-Dec): "STATUS VAPIS BLANK KARNA HO TOH USKA BHI DEKH
       LENA - LEAD KO VAPIS BLANK KARNA HO TOH TAAKI DUBARA CALLING HO
       SAKE SAME LEAD PR JO DELIVER NAHI HUI HAI".

    Status entry hatane se lead TC ke "fresh leads" queue me wapas aa
    jaati hai (app me: `_tc_lead_is_fresh` -> no status = fresh), to
    telecaller usi lead par dobara call kar sakta hai.

    SAFETY: agar lead DELIVER ho chuki hai (hamara delivery record) to
    blank nahi hota - warna deliver ki hui order dobara call ho jaati.
    Admin "force" se override kar sakta hai.
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    old = get_status(sid)
    pod_reopened = False
    if not force:
        if is_terminal((old or {}).get("status") or ""):
            return {"ok": False,
                    "error": "ye lead terminal status me hai - status blank "
                             "nahi kar sakte (force se kar sakte ho)"}
        try:
            from core import delivery
            d = delivery.get(sid) or {}
            if (d.get("status") or "") == delivery.STATUS_DELIVERED:
                return {"ok": False,
                        "error": "ye lead DELIVER ho chuki hai - status blank "
                                 "nahi kar sakte (force se kar sakte ho)"}
        except Exception:
            pass
    else:
        # ⚠️ (12-Dec round-25) force blank par POD record bhi 'reopened'
        #    hona chahiye - warna lead terminal lock me hi rahega aur COD
        #    settlement me galat paisa count hota.
        try:
            from core import delivery
            d = delivery.get(sid) or {}
            if (d.get("status") or "") == delivery.STATUS_DELIVERED:
                _r = delivery.reopen(sid, by=by,
                                     note=note or "Change to fresh - delivery "
                                                  "mark galti se laga tha")
                pod_reopened = bool(_r.get("reopened"))
        except Exception:
            pod_reopened = False
    with _lock:
        data = _read(STATUS_FILE, {})
        m = data.get("status") or {}
        existed = m.pop(sid, None) is not None
        _history_append(data, sid, _status_event(
            "status_clear", sid, old, "", "", by, "", note,
            role="admin" if admin else _actor_role(by, admin=False)))
        data["status"] = m
        data["count"] = len(m)
        data["updated"] = _stamp()
        _write(STATUS_FILE, data)
    if admin:
        _audit_append({
            "at": _stamp(), "kind": "status_clear",
            "tracking_id": sid,
            "by": _s(by), "name": "",
            "from_status": (old or {}).get("status") or "",
            "to_status": "",
            "from_outcome": (old or {}).get("outcome") or "",
            "to_outcome": "",
            "note": _s(note),
        })
    return {"ok": True, "cleared": existed,
            "previous": (old or {}).get("status") or "",
            "pod_reopened": pod_reopened,
            "message": "Lead ka status blank ho gaya - dobara calling ho "
                       "sakti hai."}


def revert_status(tracking_id, by="", note="", admin=True, force=False,
                  name=""):
    """ADMIN UNDO - last status change ko wapas revert karo.

    Source of truth = durable per-shipment history (``lead_status.json``).
    Last state-changing event ka ``from_status`` / ``from_outcome`` naya
    current status ban jata hai.  Isse:

      * TC / DP / Ashu ke change undo ho sakte hain,
      * undo khud bhi history me record hota hai (audit retain hota hai),
      * repeated undo = toggle (undo <-> redo).

    SAFEGUARDS:
      * excluded shipment -> revert nahi (hidden shipment hai),
      * delivered (POD) shipment -> revert nahi (force se override),
      * terminal lead status -> sirf ``force`` se (admin jaan-boojh kar).
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking id is required"}
    who = _s(by) if admin else norm_mobile(by)
    actor_role = "admin" if admin else _actor_role(who, admin=admin)
    # ── exclusion guard (fail closed) ────────────────────────────────────
    try:
        from core import store as _store
        if _store.is_shipment_excluded(sid):
            return {"ok": False,
                    "error": "ye shipment exclusion list me hai - iska status "
                             "revert nahi hota"}
    except Exception:
        pass
    # ── delivered (POD) guard ────────────────────────────────────────────
    if not force:
        try:
            from core import delivery as _delivery
            if str((_delivery.get(sid) or {}).get("status") or "") == \
                    _delivery.STATUS_DELIVERED:
                return {"ok": False,
                        "error": "ye lead DELIVER ho chuki hai - revert nahi "
                                 "hota (force se kar sakte ho)"}
        except Exception:
            pass
    with _lock:
        data = _read(STATUS_FILE, {})
        m = data.get("status") or {}
        cur = m.get(sid) or {}
        cur_status = str(cur.get("status") or "")
        cur_outcome = str(cur.get("outcome") or "")
        hist = list((data.get("history") or {}).get(sid) or [])
        # last state-changing event (undo / redo dono isi rule se chale)
        last = None
        for e in reversed(hist):
            if not isinstance(e, dict):
                continue
            if str(e.get("action") or "") in ("status_change", "status_edit",
                                              "status_clear", "status_revert"):
                last = e
                break
        if not last:
            return {"ok": False,
                    "error": "is lead par koi undo-able change nahi mila"}
        target = str(last.get("from_status") or "")
        target_outcome = str(last.get("from_outcome") or "")
        # ── terminal guard ──────────────────────────────────────────────
        if (not force and cur_status in TERMINAL_STATUSES
                and target not in TERMINAL_STATUSES):
            return {"ok": False,
                    "error": "ye lead terminal status me hai - revert nahi hota "
                             "(force se kar sakte ho)"}
        now = _stamp()
        rec = {}
        if target:
            rec = {"status": target, "outcome": target_outcome,
                   "by": who, "name": _s(name), "actor_role": actor_role,
                   "note": _s(note), "at": now,
                   "prev_status": cur_status, "prev_outcome": cur_outcome,
                   "edited_at": now, "edited_by": who}
            m[sid] = rec
        else:
            # restore = "no status" (lead dobara fresh queue me)
            m.pop(sid, None)
            rec = {"status": "", "outcome": ""}
        ev = _status_event("status_revert", sid, cur, target, target_outcome,
                           who, name, note, role=actor_role, at=now)
        ev["reverted_seq"] = last.get("seq")
        ev["reverted_action"] = last.get("action") or ""
        ev["reverted_by"] = last.get("actor") or last.get("by") or ""
        ev["reverted_at"] = last.get("at") or ""
        _history_append(data, sid, ev)
        data["status"] = m
        data["count"] = len(m)
        data["updated"] = now
        _write(STATUS_FILE, data)
    if admin:
        _audit_append({
            "at": now, "kind": "status_revert", "tracking_id": sid,
            "by": who, "name": _s(name),
            "from_status": cur_status, "to_status": target,
            "from_outcome": cur_outcome, "to_outcome": target_outcome,
            "outcome": target_outcome, "note": _s(note),
            "reverted_at": last.get("at") or "",
            "reverted_by": last.get("actor") or last.get("by") or "",
        })
    return {"ok": True, "reverted": True, "previous": cur_status,
            "restored": target, "status": rec,
            "message": ("lead ka status wapas %s par set ho gaya"
                        % (target or "blank"))}


def status_counts():
    out = {s: 0 for s in ALL_STATUSES}
    for rec in status_map().values():
        s = rec.get("status") or STATUS_PENDING
        out[s] = out.get(s, 0) + 1
    return out


def status_rows():
    """Tracking ID + status + call count (admin lists ke liye)."""
    st = status_map()
    calls = calls_map()
    rows = []
    for sid, rec in st.items():
        lst = calls.get(sid) or []
        rows.append(dict(rec, tracking_id=sid,
                         calls=len(lst),
                         last_feedback=(lst[-1].get("feedback") if lst else ""),
                         customer_mobile=(lst[-1].get("customer_mobile")
                                          if lst else "")))
    rows.sort(key=lambda r: (r.get("at") or ""), reverse=True)
    return rows


# ── HUB WISE DELIVERY BOY ASSIGNMENT ─────────────────────────────────────
def hubs_map():
    return _read(HUBS_FILE, {}).get("hubs") or {}


def get_hub(hub):
    return hubs_map().get(str(hub or "").strip()) or {}


def set_hub(hub, dp="", dp_name="", bridge="", pin="", by="", active=True):
    """Ek hub ka delivery partner + bridge number set karo.

    Bridge number yahan se INSTANT apply hota hai - us hub ke har tracking
    ID par, bina kisi TMS call ke (requirement: 'no delay').
    """
    h = str(hub or "").strip()
    if not h:
        return {"ok": False, "error": "hub is required"}
    with _lock:
        data = _read(HUBS_FILE, {})
        m = data.get("hubs") or {}
        rec = m.get(h) or {}
        rec["hub"] = h
        rec["dp"] = norm_mobile(dp) if dp else rec.get("dp", "")
        rec["dp_name"] = (dp_name or rec.get("dp_name") or "").strip()
        rec["bridge"] = (bridge or "").strip()
        rec["pin"] = (pin or "").strip()
        # Hub bridges follow the same strict current-IST-day rule as
        # shipment and side bridges.  Legacy undated rows fail closed.
        rec["bridge_date"] = bridgevalid.today()
        rec["date"] = rec["bridge_date"]
        rec["by"] = (by or "").strip()
        rec["active"] = bool(active)
        rec["at"] = _stamp()
        m[h] = rec
        data["hubs"] = m
        data["count"] = len(m)
        data["updated"] = _stamp()
        _write(HUBS_FILE, data)
    return {"ok": True, "hub": rec}


def remove_hub(hub):
    h = str(hub or "").strip()
    with _lock:
        data = _read(HUBS_FILE, {})
        m = data.get("hubs") or {}
        m.pop(h, None)
        data["hubs"] = m
        data["count"] = len(m)
        data["updated"] = _stamp()
        _write(HUBS_FILE, data)
    return {"ok": True}


def bridge_for_hub(hub):
    """Hub ka current-day bridge number (+pin) - koi TMS call nahi."""
    rec = get_hub(hub)
    if not rec.get("active", True):
        return {}
    view = bridgevalid.active(rec)
    if not view.get("valid"):
        return {}
    return {"bridge": view.get("bridge") or "", "pin": view.get("pin") or "",
            "display": view.get("display") or "", "source": "hub",
            "date": view.get("date") or "", "expired": False,
            "hub": rec.get("hub")}


def hub_partner_for_hub(hub):
    rec = get_hub(hub)
    return {"dp": rec.get("dp") or "", "dp_name": rec.get("dp_name") or "",
            "hub": rec.get("hub") or str(hub or "")}


# ── APP USERS (telecaller / delivery boy) ────────────────────────────────
def _hash(password, salt):
    return hashlib.pbkdf2_hmac(
        "sha256", str(password).encode("utf-8"),
        str(salt).encode("utf-8"), 120000).hex()


def app_users():
    return _read(USERS_FILE, {}).get("users") or []


def get_user(mobile):
    mob = norm_mobile(mobile)
    for u in app_users():
        if u.get("mobile") == mob:
            return u
    return {}


def signup(name, mobile, password, role="tc"):
    """Web app / mobile app dono ke liye signup."""
    mob = norm_mobile(mobile)
    if len(mob) != 10:
        return {"ok": False, "error": "Enter a valid 10-digit mobile number"}
    if len(str(password or "")) < 4:
        return {"ok": False, "error": "Password must be at least 4 characters"}
    r = str(role or "tc").strip().lower()
    if r not in ROLES:
        r = "tc"
    with _lock:
        users = app_users()
        for u in users:
            if u.get("mobile") == mob:
                return {"ok": False, "error": "This mobile number is already registered"}
        salt = secrets.token_hex(8)
        rec = {"mobile": mob, "name": (name or "").strip() or mob,
               "role": r, "salt": salt,
               "pass_hash": _hash(password, salt),
               "active": True, "created": _stamp(),
               "last_login": "", "state": "offline", "last_seen": "",
               "current_lead": ""}
        users.append(rec)
        _write(USERS_FILE, {"updated": _stamp(), "users": users})
    return {"ok": True, "user": _public_user(rec)}


def app_login(mobile, password):
    mob = norm_mobile(mobile)
    u = get_user(mob)
    if not u:
        return {"ok": False,
                "error": "This mobile number has no app account yet - "
                         "please sign up first (or ask the admin)"}
    if u.get("active", True) is False:
        return {"ok": False, "error": "This account is inactive"}
    if not hmac.compare_digest(_hash(password, u.get("salt") or ""),
                               u.get("pass_hash") or ""):
        return {"ok": False, "error": "Invalid mobile number or password"}
    token = issue_token(mob)
    touch(mob, state="live")
    return {"ok": True, "token": token, "user": _public_user(get_user(mob))}


def create_app_user(name, mobile, password, role="tc"):
    """Admin side: app account banao ya password reset karo.

    Pehle se account hai to sirf password/name/role update hota hai.
    """
    mob = norm_mobile(mobile)
    if len(mob) != 10:
        return {"ok": False, "error": "Enter a valid 10-digit mobile number"}
    if len(str(password or "")) < 4:
        return {"ok": False, "error": "Password must be at least 4 characters"}
    r = str(role or "tc").strip().lower()
    if r not in ROLES:
        r = "tc"
    with _lock:
        users = app_users()
        hit = None
        for u in users:
            if u.get("mobile") == mob:
                hit = u
                break
        if hit:
            hit["name"] = (name or hit.get("name") or mob).strip() or mob
            hit["role"] = r
            hit["active"] = True
            salt = secrets.token_hex(8)
            hit["salt"] = salt
            hit["pass_hash"] = _hash(password, salt)
            hit["updated"] = _stamp()
            out = {"ok": True, "created": False, "user": _public_user(hit)}
        else:
            salt = secrets.token_hex(8)
            rec = {"mobile": mob, "name": (name or "").strip() or mob,
                   "role": r, "salt": salt,
                   "pass_hash": _hash(password, salt),
                   "active": True, "created": _stamp(),
                   "last_login": "", "state": "offline", "last_seen": "",
                   "current_lead": ""}
            users.append(rec)
            out = {"ok": True, "created": True, "user": _public_user(rec)}
        _write(USERS_FILE, {"updated": _stamp(), "users": users})
    return out


def set_active(mobile, active=True):
    """Account activate / deactivate karo (admin side)."""
    mob = norm_mobile(mobile)
    with _lock:
        users = app_users()
        hit = False
        for u in users:
            if u.get("mobile") == mob:
                u["active"] = bool(active)
                hit = True
        if hit:
            _write(USERS_FILE, {"updated": _stamp(), "users": users})
    return {"ok": hit}


def remove_app_user(mobile):
    """App account hatao (user + uske tokens)."""
    mob = norm_mobile(mobile)
    with _lock:
        users = app_users()
        before = len(users)
        users = [u for u in users if u.get("mobile") != mob]
        if len(users) == before:
            return {"ok": False, "error": "no app account for this mobile"}
        _write(USERS_FILE, {"updated": _stamp(), "users": users})
        # tokens bhi hatao
        try:
            data = _read(TOKENS_FILE, {})
            m = data.get("tokens") or {}
            for tok in list(m.keys()):
                if str((m[tok] or {}).get("mobile")) == mob:
                    m.pop(tok, None)
            data["tokens"] = m
            data["updated"] = _stamp()
            _write(TOKENS_FILE, data)
        except Exception:
            pass
    return {"ok": True, "deleted": mob}


def set_password(mobile, old_password, new_password):
    mob = norm_mobile(mobile)
    u = get_user(mob)
    if not u:
        return {"ok": False, "error": "User not found"}
    if not hmac.compare_digest(_hash(old_password, u.get("salt") or ""),
                               u.get("pass_hash") or ""):
        return {"ok": False, "error": "Current password is wrong"}
    if len(str(new_password or "")) < 4:
        return {"ok": False, "error": "Password must be at least 4 characters"}
    salt = secrets.token_hex(8)
    with _lock:
        users = app_users()
        for u2 in users:
            if u2.get("mobile") == mob:
                u2["salt"] = salt
                u2["pass_hash"] = _hash(new_password, salt)
                u2["updated"] = _stamp()
                _write(USERS_FILE, {"updated": _stamp(), "users": users})
    return {"ok": True}


def _public_user(u):
    if not u:
        return {}
    return {"mobile": u.get("mobile"), "name": u.get("name"),
            "role": u.get("role"), "active": u.get("active", True),
            "created": u.get("created"), "last_login": u.get("last_login"),
            "state": u.get("state", "offline"),
            "last_seen": u.get("last_seen", ""),
            "current_lead": u.get("current_lead", "")}


def touch(mobile, state=None, current_lead=None):
    """Activity update - HR section isko use karta hai."""
    mob = norm_mobile(mobile)
    with _lock:
        users = app_users()
        hit = False
        for u in users:
            if u.get("mobile") == mob:
                hit = True
                if state:
                    u["state"] = state
                if current_lead is not None:
                    u["current_lead"] = current_lead
                u["last_seen"] = _stamp()
        if hit:
            _write(USERS_FILE, {"updated": _stamp(), "users": users})
    return hit


# ── APP TOKENS ───────────────────────────────────────────────────────────
TOKEN_TTL_SEC = 60 * 60 * 24 * 30          # 30 din


def _tokens():
    return _read(TOKENS_FILE, {}).get("tokens") or {}


def issue_token(mobile):
    tok = secrets.token_urlsafe(32)
    with _lock:
        data = _read(TOKENS_FILE, {})
        m = data.get("tokens") or {}
        m[tok] = {"mobile": norm_mobile(mobile),
                  "created": time.time(),
                  "expires": time.time() + TOKEN_TTL_SEC}
        data["tokens"] = m
        data["updated"] = _stamp()
        _write(TOKENS_FILE, data)
    return tok


def revoke_token(token):
    with _lock:
        data = _read(TOKENS_FILE, {})
        m = data.get("tokens") or {}
        m.pop(token, None)
        data["tokens"] = m
        data["updated"] = _stamp()
        _write(TOKENS_FILE, data)
    return {"ok": True}


def user_for_token(token):
    """Token -> user record (expired token = None)."""
    tok = str(token or "").strip()
    if not tok:
        return {}
    rec = _tokens().get(tok)
    if not rec:
        return {}
    if (rec.get("expires") or 0) < time.time():
        return {}
    return get_user(rec.get("mobile"))


def current_user():
    """Flask request se app user (Authorization: Bearer <token> ya ?token=)."""
    try:
        from flask import request
    except Exception:
        return {}
    hdr = request.headers.get("Authorization") or ""
    tok = ""
    if hdr.lower().startswith("bearer "):
        tok = hdr[7:].strip()
    if not tok:
        tok = (request.args.get("token") or "").strip()
    if not tok:
        tok = (request.headers.get("X-App-Token") or "").strip()
    return user_for_token(tok)
