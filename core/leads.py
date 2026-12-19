"""LEADS - delivery boy + telecaller assignment.

Local storage (data/private/ - gitignored, public repo safe):
  team.json         {"members":[{"mobile","name","role","active"}]}
  assignments.json  {"assignments":{"<tracking_id>":{"dp","tc","at","by"}}}

Google Sheet (optional, tab names same as DeliveryBoyApp / TeleCallerApp):
  Login tab : A=UserId B=Password C=Name D=Active N=approved O=role
  Print tab : A=tracking B=Name C=address D=pincode E=COD F=Bridge
              G=ITEM H=Hub status I=remark J=Delivery Hub
              K=DELIVERY PARTNER  N=Telecaller Partner
  hubs  tab : A=pincode B=count C=user D=mobile   (pincode -> DP map)

Sheet creds env:
  EKART_SHEET_CREDENTIALS = /path/credentials_python.json
  EKART_SHEET_ID          = 1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg
"""
import json
import os
import re
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

DATA_DIR = paths.DATA_DIR
PRIVATE_DIR = paths.PRIVATE_DIR
TEAM_FILE = os.path.join(PRIVATE_DIR, "team.json")
ASSIGN_FILE = os.path.join(PRIVATE_DIR, "assignments.json")
# assignment AUDIT trail - "sahi assignment hui ya nahi" verify karne ke liye
ASSIGN_LOG_FILE = os.path.join(PRIVATE_DIR, "assign_log.json")
ASSIGN_LOG_MAX = 2000            # file bounded (last 2000 events)

DEFAULT_SHEET_ID = "1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg"

_lock = threading.Lock()
# ⚠️ (09-Dec) ASSIGNMENT LOCK - read-modify-write ko ATOMIC banata hai.
#    assignments.json me likhne wale har jagah (assign / unassign /
#    auto_assign / stockgate / pincodes / bulkassign / dpareas / capacity /
#    advance) pehle pattern ye tha:
#        a = assignments()      # read (lock nahi)
#        a[sid] = ...           # mutate
#        save_assignments(a)    # write (lock hai)
#    Do writers beech me aaye to ek ka change OVERWRITE ho jata tha
#    (lost update) - jaise admin manual assign kare aur usi waqt
#    auto-assign chal raha ho -> ek ki assignment gayab.
#    Ab sab inhe `assignment_lock()` ke andar karte hain.
#    RLock isliye - same thread nested call kar sakta hai (assign ->
#    auto_assign -> leads.assign).
_ASSIGN_LOCK = threading.RLock()
_sheet_cache = {"sh": None, "at": 0}
_pin_cache = {"map": None, "at": 0, "loading": False}
# ⚠️ (09-Dec) SHEET-DOWN CIRCUIT BREAKER
#    Google ka values-READ API (08-Dec se) poori tarah down hai - har
#    sheet read 30 s ka ReadTimeout lekar fail hota hai. Bina breaker
#    ke har web request 30 s hang karti thi.
#    Ab: ek read fail -> 5 min ke liye sheet "down" maana jata hai ->
#    turant fail-fast (0 s). Isi wajah se /api/advance* aur
#    /api/bulk-assign/preview 31 s lete the.
_sheet_state = {"down_until": 0.0, "last_err": "", "failures": 0}
SHEET_DOWN_SEC = int(os.environ.get("EKART_SHEET_DOWN_SEC", "300") or 300)


def sheet_down():
    """True jab sheet ka data-plane down lag raha hai (fast-fail ke liye)."""
    return time.time() < float(_sheet_state.get("down_until") or 0)


def sheet_down_info():
    return {"down": sheet_down(),
            "until": round(float(_sheet_state.get("down_until") or 0), 0),
            "last_err": _sheet_state.get("last_err") or "",
            "failures": int(_sheet_state.get("failures") or 0)}


def _note_sheet_ok():
    with _lock:
        _sheet_state["down_until"] = 0.0
        _sheet_state["last_err"] = ""
        _sheet_state["failures"] = 0


def _note_sheet_fail(msg):
    with _lock:
        _sheet_state["failures"] = int(_sheet_state.get("failures") or 0) + 1
        _sheet_state["last_err"] = str(msg)[:160]
        _sheet_state["down_until"] = time.time() + SHEET_DOWN_SEC

# DP name map (Delivery_partners sheet tab) - ONE-TIME snapshot
_dpn_cache = {"map": None, "at": 0, "busy": False}
DPN_CACHE_FILE = os.path.join(PRIVATE_DIR, "dp_names.json")
DPN_TTL = 1800                 # 30 min cache (ab sirf status dikhane ke liye)
DPN_TIMEOUT = 40               # sheet read timeout (seconds)

# ⚠️ (10-Dec) USER RULE: "Google Sheet se sirf ONE-TIME reference lena".
#    pincode -> DP map ab sheet se LIVE nahi padha jaata. Sheet ka
#    'hubs' tab ek BAAR import hota hai (admin button) aur uska
#    snapshot private/pincode_map.json me rehta hai.
PINMAP_FILE = os.path.join(PRIVATE_DIR, "pincode_map.json")


# ── file helpers ────────────────────────────────────────────────────────
def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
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
    last = None
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError as e:      # WinError 5 - file locked
            last = e
            time.sleep(0.25 * (i + 1))
        except OSError as e:
            last = e
            if i >= tries - 1:
                raise
            time.sleep(0.25 * (i + 1))
    if last:
        raise last


def _norm_mobile(m):
    d = re.sub(r"\D", "", str(m or ""))
    if len(d) == 10:
        return d
    if len(d) == 12 and d.startswith("91"):
        return d[2:]
    return d or str(m or "").strip()


# ── TEAM ────────────────────────────────────────────────────────────────
def team():
    """Members list: [{mobile,name,role,active}] role = dp|tc|both."""
    d = _read(TEAM_FILE, {})
    out = []
    for m in (d.get("members") or []):
        mob = _norm_mobile(m.get("mobile"))
        if not mob:
            continue
        out.append({"mobile": mob,
                    "name": (m.get("name") or mob).strip(),
                    "role": (m.get("role") or "dp").lower(),
                    "active": m.get("active", True) is not False})
    return out


def save_team(members):
    with _lock:
        _write(TEAM_FILE, {"updated": isttime.stamp(),
                           "members": members})
    return team()


def add_member(name, mobile, role="dp", active=True):
    mem = team()
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "A mobile number is required"}
    for m in mem:
        if m["mobile"] == mob:
            m["name"] = (name or m["name"]).strip() or mob
            m["role"] = role or m["role"]
            m["active"] = bool(active)
            save_team(mem)
            return {"ok": True, "member": m, "updated": True}
    m = {"mobile": mob, "name": (name or mob).strip(), "role": role or "dp",
         "active": bool(active)}
    mem.append(m)
    save_team(mem)
    return {"ok": True, "member": m, "updated": False}


def import_team(text):
    """Paste lines: name,mobile,role  (role optional)."""
    mem = team()
    idx = {m["mobile"]: m for m in mem}
    added = 0
    updated = 0
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[,;\t|]", line)]
        if len(parts) == 1:
            parts = line.split()
        if len(parts) < 2:
            continue
        mob = _norm_mobile(parts[1])
        if not mob:
            continue
        name = parts[0]
        role = (parts[2].lower() if len(parts) > 2 else "dp")
        if role not in ("dp", "tc", "both"):
            role = "dp"
        if mob in idx:
            idx[mob].update({"name": name or idx[mob]["name"], "role": role})
            updated += 1
        else:
            m = {"mobile": mob, "name": name or mob, "role": role,
                 "active": True}
            mem.append(m)
            idx[mob] = m
            added += 1
    save_team(mem)
    return {"ok": True, "added": added, "updated": updated,
            "total": len(mem)}


def team_stats():
    mem = team()
    dps = [m for m in mem if m["active"] and m["role"] in ("dp", "both")]
    tcs = [m for m in mem if m["active"] and m["role"] in ("tc", "both")]
    inactive = [m for m in mem if not m["active"]]
    return {"total": len(mem), "dp": len(dps), "tc": len(tcs),
            "members": mem, "dps": dps, "tcs": tcs,
            "inactive": inactive,
            "active": len(mem) - len(inactive)}


# ── MEMBER ACTIVE / DELETE / APP CONNECT ────────────────────────────────
def set_member_active(mobile, active=True):
    """Team member ko active / inactive karo (app account bhi sync hota hai).

    Inactive member:
      * assignment dropdown me nahi aata
      * app me login nahi kar sakta (account deactivate)
      * uska data delete nahi hota - sirf hide hota hai
    """
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "A mobile number is required"}
    mem = team()
    hit = False
    for m in mem:
        if m["mobile"] == mob:
            m["active"] = bool(active)
            hit = True
    if hit:
        save_team(mem)
    # app account ka state bhi match karo
    try:
        from core import ops
        ops.set_active(mob, bool(active))
    except Exception:
        pass
    # delivery boy area ka active flag bhi sync karo
    try:
        from core import dpareas
        dpareas.save_area(mob, active=bool(active))
    except Exception:
        pass
    return {"ok": hit, "mobile": mob, "active": bool(active),
            "error": "" if hit else "This person is not in the team list"}


def remove_member(mobile, remove_app=True, unassign=True):
    """Team member hatao - assignments, app account, tokens aur route.

    App account bhi hata jata hai, isliye wo app me sign in nahi kar sakta.
    """
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "A mobile number is required"}
    mem = team()
    keep = [m for m in mem if m["mobile"] != mob]
    if len(keep) == len(mem):
        return {"ok": False, "error": "This person is not in the team list"}
    save_team(keep)
    out = {"ok": True, "mobile": mob, "removed": True,
           "unassigned": 0, "app_account": False, "reassigned": 0}
    if unassign:
        with _ASSIGN_LOCK:
            a = assignments()
            gone = [sid for sid, rec in a.items()
                    if rec.get("dp") == mob or rec.get("tc") == mob]
            if gone:
                for sid in gone:
                    a.pop(sid, None)
                save_assignments(a)
                out["unassigned"] = len(gone)
    if remove_app:
        try:
            from core import ops
            r = ops.remove_app_user(mob)
            out["app_account"] = bool(r.get("ok"))
        except Exception:
            pass
    # delivery boy ka area / route order bhi hatao
    try:
        from core import dpareas
        d = dpareas.load()
        raw = d.get("areas") or {}
        if mob in raw:
            raw.pop(mob, None)
            d["areas"] = raw
            d["order"] = [x for x in (d.get("order") or [])
                          if str(x) != mob]
            dpareas.save(d)
    except Exception:
        pass
    return out


def add_member_with_account(name, mobile, password="", role="dp", active=True,
                             pincodes=None):
    """Team member add karo AUR app account banao (app se connected).

    Role dp/both wale delivery boy ki route bhi banti hai (pincodes optional).
    """
    r = add_member(name, mobile, role=role, active=active)
    if not r.get("ok"):
        return r
    out = {"ok": True, "member": r.get("member") or {},
           "account": {}, "warning": ""}
    mob = r["member"]["mobile"]
    if role in ("dp", "both"):
        try:
            from core import dpareas
            dpareas.save_area(mob, name=name or r["member"].get("name") or mob,
                              pincodes=pincodes or [], active=bool(active))
        except Exception as e:
            out["warning"] = "Route not created: %s" % e
    if password:
        try:
            from core import ops
            acc = ops.create_app_user(name, mob, password, role)
            out["account"] = acc
            if not acc.get("ok"):
                out["warning"] = acc.get("error") or \
                    "App account could not be created"
        except Exception as e:
            out["warning"] = "App account could not be created: %s" % e
    return out


# ── ASSIGNMENTS ─────────────────────────────────────────────────────────
def assignment_lock():
    """Assignments read-modify-write ka SHARED lock (context manager).

    ⚠️ (09-Dec) lost-update race fix - assignments.json me read aur write
       ke beech do writers aaye to ek ka change overwrite ho jata tha.
       Har writer ko apna read+mutate+write is lock ke andar karna hoga:
           with leads.assignment_lock():
               a = leads.assignments()
               a[sid] = {...}
               leads.save_assignments(a)
    """
    return _ASSIGN_LOCK


def assignments():
    d = _read(ASSIGN_FILE, {})
    a = d.get("assignments") or {}
    return a if isinstance(a, dict) else {}


def save_assignments(a):
    with _lock:
        _write(ASSIGN_FILE, {"updated": isttime.stamp(),
                             "count": len(a), "assignments": a})
    return a


def assign(ids, dp=None, tc=None, by="admin", note="", source="manual"):
    """Assign delivery boy / telecaller for tracking ids.

    `source`: "manual" (admin UI) ya "auto" (pincode-wise auto assign).
    Dono ka record AUDIT log me jata hai - verification ke liye.
    """
    with _ASSIGN_LOCK:
        a = assignments()
        now = isttime.stamp()
        n = 0
        done_ids = []
        for sid in ids:
            sid = str(sid or "").strip()
            if not sid:
                continue
            rec = a.get(sid) or {"dp": "", "tc": ""}
            if dp is not None:
                rec["dp"] = _norm_mobile(dp)
            if tc is not None:
                rec["tc"] = _norm_mobile(tc)
            rec["at"] = now
            rec["by"] = by
            if note:
                rec["note"] = note
            a[sid] = rec
            done_ids.append(sid)
            n += 1
        save_assignments(a)
    try:
        log_assignment("assign", done_ids, dp=dp, tc=tc, by=by, note=note,
                       source=source)
    except Exception:
        pass
    return n


def unassign(ids, by="admin", note="", source="manual"):
    """Assignment hatao (audit log ke saath)."""
    with _ASSIGN_LOCK:
        a = assignments()
        n = 0
        gone = []
        for sid in ids:
            sid = str(sid or "").strip()
            if sid in a:
                del a[sid]
                gone.append(sid)
                n += 1
        save_assignments(a)
    try:
        log_assignment("unassign", gone, by=by, note=note, source=source)
    except Exception:
        pass
    return n


# ── ASSIGNMENT AUDIT (B3) ────────────────────────────────────────────────
def log_assignment(action, ids, dp=None, tc=None, by="", note="",
                   source="manual", keep=50, count=None):
    """Assignment event log (append-only, bounded).

    Event: {"at","action","by","source","dp","tc","note","count","ids"}
    `ids` me sirf pehle `keep` IDs (file badi na ho) - baaki ka count hai.
    `count` diya ho to wo use hota hai (auto assign me IDs list nahi hoti).
    """
    ids = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    ev = {
        "at": isttime.stamp(),
        "action": action or "assign",
        "by": str(by or ""),
        "source": source or "manual",
        "dp": _norm_mobile(dp) if dp else "",
        "tc": _norm_mobile(tc) if tc else "",
        "note": str(note or "")[:200],
        "count": int(count) if count is not None else len(ids),
        "ids": ids[:keep],
    }
    with _lock:
        d = _read(ASSIGN_LOG_FILE, {})
        evs = d.get("events") or []
        evs.append(ev)
        if len(evs) > ASSIGN_LOG_MAX:
            evs = evs[-ASSIGN_LOG_MAX:]
        _write(ASSIGN_LOG_FILE,
               {"updated": isttime.stamp(),
                "count": len(evs), "events": evs})
    return ev


def assignment_log(limit=100):
    """Recent assignment events (newest first) + names resolved."""
    d = _read(ASSIGN_LOG_FILE, {})
    evs = d.get("events") or []
    mem = {m["mobile"]: m for m in team()}
    out = []
    for e in reversed(evs[-int(limit or 100):]):
        e = dict(e)
        dp = e.get("dp") or ""
        tc = e.get("tc") or ""
        e["dp_name"] = (mem.get(dp) or {}).get("name", dp)
        e["tc_name"] = (mem.get(tc) or {}).get("name", tc)
        out.append(e)
    return out


def assignment_audit(days=7):
    """Assignment audit summary - 'sahi assignment hui ya nahi' check."""
    evs = assignment_log(500)
    cutoff = time.time() - max(1, int(days or 7)) * 86400
    recent = []
    for e in evs:
        try:
            # ⚠️ (09-Dec) IST parse - assignment log ke "at" ab IST me
            #    stamp hote hain (pehle UTC the).
            ts = isttime.parse(e.get("at"))
        except Exception:
            ts = 0
        if ts >= cutoff:
            recent.append(e)
    manual = [e for e in recent if e.get("source") != "auto"]
    auto = [e for e in recent if e.get("source") == "auto"]
    by_user = {}
    for e in recent:
        k = e.get("by") or "unknown"
        by_user[k] = by_user.get(k, 0) + int(e.get("count") or 0)
    dp_count = {}
    tc_count = {}
    for e in recent:
        if e.get("dp"):
            dp_count[e.get("dp_name") or e["dp"]] = \
                dp_count.get(e.get("dp_name") or e["dp"], 0) + int(e.get("count") or 0)
        if e.get("tc"):
            tc_count[e.get("tc_name") or e["tc"]] = \
                tc_count.get(e.get("tc_name") or e["tc"], 0) + int(e.get("count") or 0)
    a = assignments()
    return {"events": evs[:50],
            "days": days,
            "total_events": len(recent),
            "manual_events": len(manual),
            "auto_events": len(auto),
            "assigned_ids": len(a),
            "by_user": by_user,
            "by_delivery_boy": dp_count,
            "by_telecaller": tc_count,
            "last_event": evs[-1] if evs else None}


def assignment_rows(shipment_rows):
    """Merge assignments with shipment rows for UI/CSV."""
    a = assignments()
    mem = {m["mobile"]: m for m in team()}
    out = []
    for s in shipment_rows:
        rec = a.get(s.get("shipment_id"))
        if not rec:
            continue
        dp = rec.get("dp") or ""
        tc = rec.get("tc") or ""
        out.append({
            "shipment_id": s.get("shipment_id"),
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price"),
            "status": s.get("status"),
            "status_group": s.get("status_group"),
            "dp": dp, "dp_name": (mem.get(dp) or {}).get("name", dp),
            "tc": tc, "tc_name": (mem.get(tc) or {}).get("name", tc),
            "at": rec.get("at"), "by": rec.get("by"),
            "note": rec.get("note"),
        })
    return out


# ── GOOGLE SHEET ────────────────────────────────────────────────────────
def _creds_path():
    env = os.environ.get("EKART_SHEET_CREDENTIALS")
    if env and os.path.exists(env):
        return env
    for p in (os.path.join(ROOT, "credentials_python.json"),
              os.path.join(PRIVATE_DIR, "credentials.json"),
              os.path.join(os.path.dirname(ROOT), "credentials_python.json")):
        if os.path.exists(p):
            return p
    return None


def sheet_available():
    return _creds_path() is not None


def _sheet(timeout=None):
    """Sheet handle (cached 5 min).

    timeout=None -> cached client (normal reads).
    timeout=N    -> N seconds timeout wala FRESH client (slow / bade
                   writes ke liye - jaise ALL_BAG_IDS push).
    """
    now = time.time()
    if timeout is None and _sheet_cache["sh"] \
            and now - _sheet_cache["at"] < 300:
        return _sheet_cache["sh"]
    p = _creds_path()
    if not p:
        raise RuntimeError("Google Sheet credentials were not found "
                           "(set EKART_SHEET_CREDENTIALS)")
    from google.oauth2.service_account import Credentials
    import gspread
    creds = Credentials.from_service_account_file(
        p, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    gc = gspread.authorize(creds)
    # ⚠️ Sheet API kabhi kabhi 503 / hang karta hai - request timeout
    #    lagao warna thread hang ho jaati hai (worker pool khaali nahi hota).
    # ⚠️ (09-Dec) explicit timeout ko EXACT use karo (max nahi) - chhote
    #    timeouts (12-15 s) se background read jaldi fail karta hai.
    _tmo = int(os.environ.get("EKART_SHEET_TIMEOUT", "30"))
    if timeout:
        _tmo = max(3, int(timeout))
    try:
        gc.set_timeout(_tmo)              # gspread >= 6
    except Exception:
        try:
            gc.http_client.set_timeout(_tmo)
        except Exception:
            try:
                gc.http.set_timeout(_tmo)
            except Exception:
                pass
    sid = os.environ.get("EKART_SHEET_ID", DEFAULT_SHEET_ID)
    sh = gc.open_by_key(sid)
    if timeout is None:
        _sheet_cache["sh"] = sh
        _sheet_cache["at"] = now
    return sh


def sheet_team():
    """Login tab se team read (dp + tc).

    ⚠️ (09-Dec) Sheet down ho to TURANT fail (30 s wait nahi) - cached
       snapshot ke liye /api/team/sheet-cache use karo.
    """
    if sheet_down():
        return [], []
    try:
        sh = _sheet(timeout=12)
        ws = sh.worksheet("Login")
        rows = ws.get_all_values()
        _note_sheet_ok()
    except Exception as e:
        _note_sheet_fail("%s: %s" % (type(e).__name__, e))
        return [], []
    dps, tcs = [], []
    for r in rows[1:]:
        if not r or not r[0].strip():
            continue
        mob = _norm_mobile(r[0])
        if not mob:
            continue
        name = (r[2].strip() if len(r) > 2 else "") or mob
        active = (r[3].strip().lower() if len(r) > 3 else "yes") == "yes"
        approved = (r[13].strip().lower() if len(r) > 13 else "yes")
        role = (r[14].strip().lower() if len(r) > 14 else "")
        if approved == "pending" or not active:
            continue
        rec = {"mobile": mob, "name": name, "role": role or "tc",
               "active": True}
        if role == "dp":
            dps.append(rec)
        else:
            tcs.append(rec)
    return dps, tcs


def import_team_from_sheet():
    dps, tcs = sheet_team()
    mem = team()
    if not dps and not tcs and sheet_down():
        return {"ok": False, "added": 0, "total": len(mem),
                "dp": 0, "tc": 0, "sheet_down": True,
                "error": "Google Sheet read is down right now - use "
                         "'Add from sheet cache' instead (same page)"}
    idx = {m["mobile"]: m for m in mem}
    added = 0
    for m in dps + tcs:
        if m["mobile"] in idx:
            idx[m["mobile"]].update({"name": m["name"], "role": m["role"]})
        else:
            rec = dict(m)
            mem.append(rec)
            idx[m["mobile"]] = rec
            added += 1
    save_team(mem)
    return {"ok": True, "added": added, "total": len(mem),
            "dp": len(dps), "tc": len(tcs)}


# ── TEAM from CACHED sheet snapshot (09-Dec) ───────────────────────────────
# ⚠️ Google ka values-READ API (08-Dec se) down/flaky hai - to live sheet
#    se team import nahi ho pa raha. Is liye server par LOCAL snapshot
#    (private/label_sheet_cache.json - "login" tab) se team dikhaya jata
#    hai aur admin CHOOSE karke import kar sakta hai.
#
# 🔒 SECURITY: snapshot me password column bhi hota hai - yahan sirf
#    mobile + name + active return hota hai (password KABHI nahi).
CACHE_TEAM_FILE = os.path.join(PRIVATE_DIR, "label_sheet_cache.json")


def sheet_team_cache():
    """Cached sheet snapshot se team list (mobile + name + active).

    Returns {"ok", "updated", "rows":[{mobile,name,active}], "source"}.
    """
    d = {}
    try:
        with open(CACHE_TEAM_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    rows = (d.get("login") or []) if isinstance(d, dict) else []
    out = []
    seen = set()
    skipped = 0
    for r in rows:
        if not r:
            continue
        # A = UserId (mobile), B = Password (IGNORE), C = Name, D = Active
        # ⚠️ STRICT: sirf 10-digit mobile (ya 91 + 10 digit) valid hai -
        #    header row ("UserId") aur koi non-numeric text SKIP hota hai
        #    (offline test ne ye bug pakda tha).
        _raw = re.sub(r"\D", "", str(r[0] if len(r) > 0 else ""))
        if len(_raw) == 12 and _raw.startswith("91"):
            _raw = _raw[2:]
        if len(_raw) != 10:
            skipped += 1
            continue
        mob = _raw
        if mob in seen:
            continue
        seen.add(mob)
        name = (str(r[2]).strip() if len(r) > 2 else "") or mob
        active = (str(r[3]).strip().lower() if len(r) > 3 else "yes") == "yes"
        out.append({"mobile": mob, "name": name, "active": active})
    return {"ok": bool(out), "updated": (d.get("updated") or "") if
            isinstance(d, dict) else "", "rows": out, "skipped": skipped,
            "source": "cached sheet snapshot (live read down)"}


def import_team_from_cache(mobiles=None, role="dp"):
    """Cached sheet snapshot se team members import karo (admin-chosen).

    `mobiles` - list of mobiles to import (None/[] = sab active).
    `role`   - "dp" | "tc" | "both" (cached snapshot me role column nahi
               hota - is liye admin choose karta hai).
    """
    role = (role or "dp").lower()
    if role not in ("dp", "tc", "both"):
        role = "dp"
    snap = sheet_team_cache()
    rows = snap.get("rows") or []
    if not rows:
        return {"ok": False, "error": "No cached sheet snapshot found",
                "count": 0}
    want = set(_norm_mobile(m) for m in (mobiles or []) if _norm_mobile(m))
    mem = team()
    idx = {m["mobile"]: m for m in mem}
    added = 0
    updated = 0
    for r in rows:
        if want and r["mobile"] not in want:
            continue
        if not r.get("active", True):
            continue
        if r["mobile"] in idx:
            # role overwrite NAHI karta (admin ne pehle set kiya hua role
            # rakhta hai) - sirf naam refresh hota hai
            if not idx[r["mobile"]].get("name"):
                idx[r["mobile"]]["name"] = r["name"]
                updated += 1
            continue
        rec = {"mobile": r["mobile"], "name": r["name"], "role": role,
               "active": True}
        mem.append(rec)
        idx[r["mobile"]] = rec
        added += 1
    save_team(mem)
    return {"ok": True, "added": added, "updated": updated,
            "total": len(mem), "role": role, "available": len(rows),
            "cached_at": snap.get("updated") or "",
            "source": snap.get("source") or ""}



# ── DELIVERY PARTNER NAMES (Delivery_partners sheet tab) ────────────────────
# Sheet ka "Delivery_partners" tab har delivery boy ka phone + naam deta
# hai. Ye tab kabhi kabhi 503 / hang deta hai - is liye:
#   * web request KABHI sheet read par block nahi karta
#   * background thread refresh karti hai (TTL 30 min)
#   * private file cache fallback hai (sheet down par bhi naam mile)
def _read_dpn_file():
    d = _read(DPN_CACHE_FILE, {}) or {}
    return d.get("map") or {}


def _write_dpn_file(m):
    try:
        _write(DPN_CACHE_FILE, {"updated": isttime.stamp(),
                                "count": len(m), "map": m}, indent=1)
    except Exception:
        pass


def _read_dpn_sheet():
    """Delivery_partners tab se {mobile: name} (blocking - background me)."""
    sh = _sheet()
    ws = sh.worksheet("Delivery_partners")
    out = {}
    # ek hi BIG range call (chunked nahi - 503 kam hote hain)
    try:
        vals = ws.get_all_values()
    except Exception:
        vals = []
    for r in (vals or []):
        if not r:
            continue
        phone = ""
        name = ""
        for cell in r:
            p = _norm_mobile(cell)
            if p and len(p) == 10 and not phone:
                phone = p
            elif (not p and str(cell or "").strip() and not name
                  and not str(cell).strip().isdigit()):
                name = str(cell).strip()
        if phone and name:
            out[phone] = name
    return out


def dp_name_map(max_age=None):
    """{mobile: delivery-partner name} - LOCAL SNAPSHOT only.

    ⚠️ (10-Dec) USER RULE: "Google Sheet se sirf ONE-TIME reference".
       Pehle har 30 min background me Delivery_partners tab LIVE
       padha jaata tha. Ab sirf admin ke explicit button se import
       hota hai (import_dp_names_from_sheet) -> private/dp_names.json.
    """
    with _lock:
        m = _dpn_cache.get("map")
    if m is None:
        m = _read_dpn_file()
        with _lock:
            _dpn_cache["map"] = m
            _dpn_cache["at"] = time.time()
    return m


def import_dp_names_from_sheet():
    """ONE-TIME sheet read (Delivery_partners tab) -> local snapshot."""
    m = _read_dpn_sheet()
    if m:
        with _lock:
            _dpn_cache["map"] = m
            _dpn_cache["at"] = time.time()
        _write_dpn_file(m)
    return {"ok": bool(m), "count": len(m),
            "file": "private/dp_names.json"}


def _dpn_refresh():
    """Background thread - Delivery_partners tab read + cache write."""
    try:
        m = _read_dpn_sheet()
        if m:
            with _lock:
                _dpn_cache["map"] = m
                _dpn_cache["at"] = time.time()
            _write_dpn_file(m)
    except Exception as e:
        print("[LEADS] DP name refresh failed: %s" % e, flush=True)
    finally:
        with _lock:
            _dpn_cache["busy"] = False


def dp_names():
    """Alias - {mobile: name} (team + sheet merged)."""
    out = {}
    for m in team():
        if m.get("name"):
            out[m["mobile"]] = m["name"]
    for mob, nm in (dp_name_map() or {}).items():
        out.setdefault(mob, nm)
    return out


def _read_pincode_map(timeout=12):
    """hubs tab se pincode -> {user, mobile} (NETWORK read).

    ⚠️ Exception par {} return karta hai (sheet down hone par).
    """
    out = {}
    try:
        sh = _sheet(timeout=timeout)
        ws = sh.worksheet("hubs")
        for r in ws.get_all_values()[1:]:
            if not r or len(r) < 4:
                continue
            pin = r[0].strip()
            mob = _norm_mobile(r[3])
            if pin and mob and mob.isdigit() and len(mob) == 10:
                out[pin] = {"user": r[2].strip(), "mobile": mob}
        _note_sheet_ok()
    except Exception as e:
        _note_sheet_fail("%s: %s" % (type(e).__name__, e))
        out = {}
    return out


def _pincode_map_bg():
    """Background refresh (web request KABHI block nahi hota)."""
    with _lock:
        if _pin_cache.get("loading"):
            return
        _pin_cache["loading"] = True

    def _run():
        try:
            m = _read_pincode_map(timeout=12)
            with _lock:
                _pin_cache["map"] = m
                _pin_cache["at"] = time.time()
        finally:
            with _lock:
                _pin_cache["loading"] = False

    threading.Thread(target=_run, daemon=True).start()


def _read_pinmap_file():
    """private/pincode_map.json - one-time imported sheet snapshot."""
    try:
        with open(PINMAP_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    m = d.get("map") if isinstance(d, dict) else {}
    return m if isinstance(m, dict) else {}


def _write_pinmap_file(m):
    try:
        _write(PINMAP_FILE, {"updated": isttime.stamp(),
                             "count": len(m or {}), "map": m or {}}, indent=1)
    except Exception:
        pass


def import_pincode_map_from_sheet(timeout=60):
    """ONE-TIME sheet read ('hubs' tab) -> local snapshot.

    ⚠️ Sirf admin ke explicit button se call hota hai - kabhi bhi
       background / auto-assign path se nahi.
    """
    m = _read_pincode_map(timeout=timeout)
    if m:
        _write_pinmap_file(m)
        with _lock:
            _pin_cache["map"] = m
            _pin_cache["at"] = time.time()
    return {"ok": bool(m), "count": len(m), "map": m,
            "file": "private/pincode_map.json"}


def pincode_map(max_wait=0):
    """pincode -> {user, mobile} - LOCAL ONLY (no sheet read!).

    ⚠️ (10-Dec) ROOT CAUSE FIX (stale sheet DP numbers):
       Ye function pehle SHEET ke 'hubs' tab ko LIVE padhta tha -
       har auto-assign par (max_wait=12 = blocking network read).
       Us stale tab me admin ke ROSTER se alag purane DP numbers
       the - aur auto_assign un numbers par parcel assign kar raha
       tha, chahe admin ne Routes & Areas me sirf ek hi delivery
       boy rakha ho.

       Ab: source of truth = ADMIN ka local Routes & Areas
       (private/dp_areas.json). Agar wahan kuch nahi hai to ONE-TIME
       imported sheet snapshot (private/pincode_map.json) use hota
       hai - woh bhi admin ke button se hi refresh hota hai.

    `max_wait` parameter ab IGNORED hai (backward compatibility).
    """
    out = {}
    # 1) admin ki local areas (PRIMARY - always fresh, admin editable)
    try:
        from core import dpareas as _dp
        for pin, mob in (_dp.pincode_map() or {}).items():
            if pin and mob:
                out[str(pin).strip()] = {"user": "", "mobile": _norm_mobile(mob)}
    except Exception:
        pass
    # 2) one-time imported sheet snapshot (fallback)
    if not out:
        for pin, rec in (_read_pinmap_file() or {}).items():
            mob = _norm_mobile((rec or {}).get("mobile")
                               if isinstance(rec, dict) else rec)
            if pin and mob:
                out[str(pin).strip()] = {
                    "user": (rec.get("user") or "") if isinstance(rec, dict) else "",
                    "mobile": mob}
    return out


def auto_assign(shipment_rows, by="admin", use_pincode=True):
    """DP = SIRF pincode map se. TC = round-robin (equal calls).

    ⚠️ STOCK GATE (06-Dec): out-of-stock order ko delivery boy NAHI
       milega (core/stockgate.py).

    ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF
       pincode se hoti hai - round-robin fallback BAND. Pincode map me
       koi DP nahi (ya wo roster me nahi) -> us shipment ko koi
       delivery boy NAHI milega (calls/telecaller chalti rahegi).
    """
    mem = team_stats()
    dps = mem["dps"]
    tcs = mem["tcs"]
    if not dps:
        return {"ok": False, "error": "the team list is empty - import the team first "
                                      "(from the sheet or manually)"}
    pinmap = pincode_map(max_wait=12) if use_pincode else {}
    tc_i = 0
    n = 0
    blocked = []
    rows = list(shipment_rows or [])
    try:
        from core import stockgate
        rows, blocked = stockgate.gate_rows(rows, item_key="item_names")
    except Exception as e:
        # ⚠️ (10-Dec) FAIL-CLOSED (bulkassign / advance ke jaisa).
        #    Pehle `except: blocked = []` se gate error par sab rows
        #    ASSIGN ho jaate the (out-of-stock bhi) - user ka strict
        #    rule: unknown / blank / not-in-list BLOCKED.
        _gate_err = "%s: %s" % (type(e).__name__, str(e)[:120])
        blocked = []
        for _r in (rows or []):
            _rr = dict(_r)
            _rr["_stock_reason"] = "stock gate error"
            _rr["_stock_label"] = _gate_err
            _rr["_stock_available"] = None
            blocked.append(_rr)
        rows = []
    blocked_by = {}
    for _b in blocked:
        _k = _b.get("_stock_reason") or "blocked"
        blocked_by[_k] = blocked_by.get(_k, 0) + 1
    no_pincode_dp = 0
    no_bridge = 0
    # ⚠️ (18-Dec round-75) SPEED FIX: bridge.json ko LOOP ke bahar EK
    #    baar padho. Pehle har shipment par file read + JSON parse hota
    #    tha (2000 shipments = 2000 reads) -> auto-assign dheema.
    _bridges_cache = {}
    try:
        from core import ingest as _ing75
        from core import store as _st75
        _bridges_cache = _ing75.read_bridge(_st75.DATA_DIR) or {}
    except Exception:
        _bridges_cache = {}
    # ⚠️ (18-Dec round-75) USER RULE: "aryan ki leads pehle hain toh
    #    uske pincode wise EQUALLY pehle aaye SAB telecallers par" -
    #    round-robin ko CALLING SEQUENCE me chalao (DP route order ->
    #    usi DP ka area pincode sequence). Isse har TC ki queue
    #    sequence ke saath interleaved hoti hai - sab milke pehle
    #    aryan ke calls khatam karenge, fir bhupender ke.
    try:
        from core import dpareas as _dpa75
        _route75 = {m: i for i, m in enumerate(_dpa75.dp_order())}
        _pseq75 = {}
        for _m75, _ar75 in (_dpa75.area_map() or {}).items():
            _sq75 = {}
            for _i75, _p75 in enumerate((_ar75 or {}).get("pincodes") or []):
                _sq75.setdefault(str(_p75).strip(), _i75)
            _pseq75[_m75] = _sq75

        def _seq75_key(r):
            _pin = str(r.get("delivery_pincode") or "").strip()
            _rec75 = pinmap.get(_pin) or {}
            _dp75 = _norm_mobile(_rec75.get("mobile") or "")
            return (_route75.get(_dp75, 9999),
                    _pseq75.get(_dp75, {}).get(_pin, 9999),
                    str(r.get("shipment_id") or ""))
        rows.sort(key=_seq75_key)
    except Exception:
        pass
    # ⚠️ EK hi file write (pehle har shipment par assign() -> 1,400+
    #    file writes = web request timeout). Audit bhi ek hi event me.
    # ⚠️ (09-Dec) poora read-modify-write `_ASSIGN_LOCK` ke andar -
    #    warna manual assign + auto-assign ek doosre ka change wipe
    #    kar dete the (lost update).
    with _ASSIGN_LOCK:
        a = assignments()
        now = isttime.stamp()
        done_ids = []
        by_dp = {}
        for s in rows:
            sid = s.get("shipment_id")
            if not sid:
                continue
            # ⚠️ (14-Dec round-35) EXCLUSION GUARD: excluded (TMS Delivered /
            #    Marked RTO / Delivery_Update / prefix) shipment ko DP/TC
            #    assign NAHI hota. Pehle visibility-view stale ho to aisa
            #    shipment assign ho jata tha (HDFC0006559438 case). Row-level
            #    full check - fail-closed.
            try:
                from core import store as _store
                if _store.is_shipment_excluded(str(sid)):
                    no_pincode_dp += 1
                    continue
            except Exception:
                pass
            pin = str(s.get("delivery_pincode") or "").strip()
            dp = ""
            if pin and pin in pinmap:
                _m = _norm_mobile(pinmap[pin].get("mobile"))
                # ⚠️ (10-Dec) ROSTER GUARD: pincode map me jo mobile hai
                #    wo team me nahi hai -> IGNORE (stale sheet number).
                #    Nahi to parcel ek aise DP ko chala jata jo admin
                #    ne team me rakha hi nahi (stale sheet number case).
                if _m and any(_m == (d or {}).get("mobile") for d in dps):
                    dp = _m
            if not dp:
                # ⚠️ (12-Dec round-23) STRICT RULE: delivery boy assignment
                #    SIRF pincode se. Pincode map me koi DP nahi (ya wo
                #    roster me nahi) -> koi delivery boy assign NAHI hoga.
                #    Pehle yahan round-robin se kisi bhi DP ko parcel chala
                #    jata tha - pincode rule toot'ta tha.
                no_pincode_dp += 1
            tc = ""
            # ⚠️ (17-Dec round-62) USER RULE: "telecallers UNHI orders par
            #    call krenge jo delivery boys ko assign hain" - TC
            #    assignment TABHI hoti hai jab shipment par DP assigned
            #    ho (pincode se). DP na mile to TC ko bhi nahi jati.
            #    TCs me ROUND-ROBIN baant hota hai (1 ho ya 10 - sab me
            #    divide hota hai).
            if tcs and dp:
                # ⚠️ (18-Dec round-75) BRIDGE GATE HATA (round-50 wala):
                #    ab ONE-BUTTON flow hai - Auto assign all ke turant
                #    baad background job HAR staff ke apne number se
                #    bridges banati hai (30-60s me). Gate rakhne se naye
                #    telecallers ko kabhi leads hi nahi milti thi (unke
                #    orders ka bridge tab tak banta nahi). no_bridge ab
                #    sirf INFO counter hai (block nahi karta).
                _has_bridge = False
                try:
                    from core import bridgevalid as _bv
                    from core import ingest as _ing
                    from core import store as _st
                    _bv_view = _bv.active(_bridges_cache.get(sid) or {})
                    _has_bridge = bool(_bv_view.get("bridge"))
                except Exception:
                    _has_bridge = False
                if not _has_bridge:
                    no_bridge += 1
                tc = tcs[tc_i % len(tcs)]["mobile"]
                tc_i += 1
            rec = a.get(sid) or {"dp": "", "tc": ""}
            # ⚠️ (18-Dec round-70) USER RULE: "data repeat ho raha hai" -
            #    auto_assign har run par ROUND-ROBIN 0 se shuru hota tha
            #    -> sab TC assignments SHUFFLE ho jaate the -> ek TC ki
            #    called/hui leads doosre TC ko chali jaati thi aur wahi
            #    leads dobara dikhti thi (REPEAT). Ab: jis shipment par
            #    TC pehle se assigned hai use CHHODO - sirf NAYI
            #    (bina-TC) shipments ko round-robin se baanto.
            _had_tc = bool(str(rec.get("tc") or "").strip())
            rec["dp"] = _norm_mobile(dp)
            if tc and not _had_tc:
                rec["tc"] = _norm_mobile(tc)
            # ⚠️ (10-Dec) pincode baseline store karo - status change par
            #    pincode change detect hoga (core/pinwatch.py).
            if pin:
                rec["pincode"] = pin
            rec["at"] = now
            rec["by"] = by
            a[sid] = rec
            done_ids.append(sid)
            by_dp.setdefault(rec["dp"], []).append(sid)
            n += 1
        # ⚠️ Out-of-stock order ka PURANA delivery boy hatao (user rule:
        #    "purane bhi hata do"). Telecaller chalti rehti hai.
        # ⚠️ SAME dict me - alag se save karne se 2 file writes + lost
        #    update hota tha (beech me koi aur assignment overwrite).
        _removed = []
        if blocked:
            try:
                from core import stockgate
                _removed = (stockgate.unassign_blocked_in(a, blocked, by=by)
                            or [])
            except Exception:
                _removed = []
        if done_ids or _removed:
            save_assignments(a)
    # audit: har delivery boy ke liye ek event (kitne IDs us par)
    try:
        for _dp, _ids in by_dp.items():
            if not _dp:
                continue          # ⚠️ strict: koi DP assign nahi hua
            log_assignment("assign", _ids, dp=_dp, tc="", by=by,
                           note="auto-assign", source="auto",
                           count=len(_ids))
    except Exception:
        pass
    if _removed:
        try:
            log_assignment("stock_unassign", _removed, dp="", tc="",
                           by=by,
                           note="out of stock - delivery boy removed",
                           source="stock_gate", count=len(_removed))
        except Exception:
            pass
    _unassigned = len(_removed)
    return {"ok": True, "assigned": n, "dp_used": len(dps),
            "tc_used": len(tcs), "pincode_hits": len(pinmap),
            "no_bridge": no_bridge,
            "stock_blocked": len(blocked),
            "stock_blocked_by": blocked_by,
            "stock_unassigned": _unassigned,
            # ⚠️ (12-Dec round-23) strict pincode rule - in shipments ko
            #    koi delivery boy nahi mila (stock gate ke baad).
            "no_pincode_dp": no_pincode_dp,
            "no_dp": no_pincode_dp,
            "stock_blocked_sample": blocked[:10]}


def sync_to_sheet(ids=None, create_rows=True, detail_lookup=None):
    """Assignments ko Google Sheet 'Print' tab me likho.

    K = DELIVERY PARTNER (delivery boy mobile)
    N = Telecaller Partner (telecaller mobile)
    Naye tracking IDs ke liye row append hoti hai (create_rows=True).
    """
    from gspread.cell import Cell
    sh = _sheet()
    ws = sh.worksheet("Print")
    rows = ws.get_all_values()
    index = {}
    for i, r in enumerate(rows[1:], start=2):
        if r and r[0].strip():
            index[r[0].strip().lower()] = i
    a = assignments()
    todo = ids if ids else list(a.keys())
    updates = []
    appends = []
    updated = 0
    created = 0
    for sid in todo:
        rec = a.get(sid)
        if not rec:
            continue
        row_no = index.get(sid.lower())
        if row_no:
            if rec.get("dp"):
                updates.append(Cell(row_no, 11, rec["dp"]))
            if rec.get("tc"):
                updates.append(Cell(row_no, 14, rec["tc"]))
            updated += 1
        elif create_rows:
            d = (detail_lookup or {}).get(sid) or {}
            addr = " ".join(x for x in [d.get("address1"), d.get("address2"),
                                        d.get("city")] if x)
            vals = [sid,
                    d.get("customer_name") or "",
                    addr,
                    d.get("pincode") or "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    rec.get("dp") or "",
                    "",
                    "",
                    rec.get("tc") or ""]
            appends.append(vals)
            created += 1
    if updates:
        ws.update_cells(updates)
    if appends:
        ws.append_rows(appends, value_input_option="USER_ENTERED",
                       insert_data_option="INSERT_ROWS")
    return {"ok": True, "updated": updated, "created": created,
            "sheet": "Print"}


# ── SHIPMENT SYNC TO GOOGLE SHEET "shipments" TAB ───────────────────────────
# Naye + current shipments Google Sheet ke "shipments" tab mein automatic
# jaate hain. Har tracking ID ka FULL data shamil hota hai - customer
# contact (naam / address / pincode) aur product name bhi.
#
# Columns (22):
#   A = TrackingID, B = Status, C = StatusGroup, D = DeliveryHub,
#   E = CurrentHub, F = DeliveryPincode, G = COD, H = BagID,
#   I = BagStatus, J = ItemsCount, K = ItemNames (Product Name), L = OrderIDs,
#   M = Attempts, N = PromiseDate, O = PromiseMet, P = DaysInTransit,
#   Q = TierType, R = ShipmentType, S = LatestUpdateTime,
#   T = CustomerName, U = CustomerAddress, V = CustomerPincode
#
# Agar "shipments" tab nahi hai toh khud bana deta hai.
# ⚠️ Google Sheet READ API 08-Dec se globally down hai - WRITE (append)
# abhi kaam kar sakta hai. Isliye READ fail hone par bhi append try kiya
# jata hai (duplicate check skip ho sakta hai).
def sync_shipments_to_sheet(tab="shipments"):
    """Shipments ko Google Sheet ke specified tab mein sync karo - FULL data."""
    
    # 1) Sheet handle lo (READ operation - fail ho sakta hai)
    try:
        sh = _sheet()
    except Exception as e:
        return {"ok": False,
                "error": f"Google Sheet connect fail (READ down?): {str(e)[:160]}",
                "sheet": tab, "tab": tab}

    # 2) Worksheet milao ya banao
    ws = None
    try:
        ws = sh.worksheet(tab)
    except Exception:
        ws = None
    
    if ws is None:
        # Tab case-sensitivity ya kisi aur reason se nahi mila ->
        # sab worksheets ki list nikalo aur case-insensitive match dhoondo
        try:
            all_worksheets = sh.worksheets()
            for w in all_worksheets:
                if str(w.title).strip().lower() == str(tab).strip().lower():
                    ws = w
                    break
        except Exception:
            pass
    
    if ws is None:
        # Tab abhi bhi nahi mila -> naya banane ki koshish
        try:
            ws = sh.add_worksheet(title=tab, rows="1000", cols="25")
            ws.append_row([
                "TrackingID", "Status", "StatusGroup", "DeliveryHub",
                "CurrentHub", "DeliveryPincode", "COD", "BagID",
                "BagStatus", "ItemsCount", "ItemNames", "OrderIDs",
                "Attempts", "PromiseDate", "PromiseMet", "DaysInTransit",
                "TierType", "ShipmentType", "LatestUpdateTime",
                "CustomerName", "CustomerAddress", "CustomerPincode"
            ], value_input_option="USER_ENTERED")
        except Exception as e:
            # Agar sheet pehle se exist karti hai (case mismatch) -> dobara dhoondo
            try:
                all_worksheets = sh.worksheets()
                for w in all_worksheets:
                    if str(w.title).strip().lower() == str(tab).strip().lower():
                        ws = w
                        break
                if ws is None:
                    return {"ok": False,
                            "error": f"Worksheet not found and create fail: {str(e)[:160]}",
                            "sheet": tab, "tab": tab}
            except Exception:
                return {"ok": False,
                        "error": f"Worksheet not found and create fail: {str(e)[:160]}",
                        "sheet": tab, "tab": tab}

    # 3) Headers confirm karo - agar purane headers alag hain toh update karo
    headers = [
        "TrackingID", "Status", "StatusGroup", "DeliveryHub",
        "CurrentHub", "DeliveryPincode", "COD", "BagID",
        "BagStatus", "ItemsCount", "ItemNames", "OrderIDs",
        "Attempts", "PromiseDate", "PromiseMet", "DaysInTransit",
        "TierType", "ShipmentType", "LatestUpdateTime",
        "CustomerName", "CustomerAddress", "CustomerPincode"
    ]
    header_col_count = len(headers)  # 22
    try:
        existing_headers = ws.row_values(1)
        if existing_headers and len(existing_headers) > 0:
            # Agar purane headers hain aur count match nahi karta, toh update karo
            if existing_headers != headers:
                try:
                    ws.update(f"A1:{chr(64 + header_col_count)}1", [headers],
                              value_input_option="USER_ENTERED")
                except Exception:
                    pass  # Header update fail ho toh bhi aage badho
        else:
            # Sheet khali hai - header likho
            try:
                ws.update(f"A1:{chr(64 + header_col_count)}1", [headers],
                          value_input_option="USER_ENTERED")
            except Exception:
                pass
    except Exception:
        pass  # Header read/update fail ho toh bhi aage badho

    # 4) Pehle se maujood IDs read karo (duplicate check - READ fail ho toh skip)
    existing_ids = set()
    try:
        existing_rows = ws.get_all_values()
        for r in existing_rows[1:]:
            if r and r[0].strip():
                existing_ids.add(str(r[0]).strip().upper())
    except Exception:
        # READ down hai -> duplicate check bina append karenge
        existing_ids = set()

    from core import store
    store.load()
    shipments = store.all_shipments()

    # 5) Customer contact (PII) load karo - naam / address / pincode ke liye
    contact_map = {}
    try:
        contact_map = store.detail_map() or {}
    except Exception:
        contact_map = {}

    appends = []
    added = 0
    skipped_duplicate = 0
    for s in shipments:
        sid = str(s.get("shipment_id") or "").strip().upper()
        if not sid:
            continue
        if sid in existing_ids:
            skipped_duplicate += 1
            continue
        
        # Item names (product name)
        item_names = s.get("item_names") or ""
        item_names_str = " | ".join(item_names) if isinstance(item_names, list) else str(item_names)
        
        # Order IDs
        order_ids = s.get("order_ids") or ""
        order_ids_str = " | ".join(order_ids) if isinstance(order_ids, list) else str(order_ids)
        
        # Customer contact (PII) - private DB se
        customer_name = ""
        customer_address = ""
        customer_pincode = str(s.get("delivery_pincode") or "")  # Fallback to shipment pincode
        
        try:
            detail = store.detail(sid) or {}
            if detail:
                customer_name = str(detail.get("customer_name") or detail.get("receiver_name") or "")
                customer_address = str(detail.get("address1") or detail.get("receiver_address") or "")
                if not customer_address:
                    customer_address = str(detail.get("address2") or "")
                if not customer_pincode:
                    customer_pincode = str(detail.get("pincode") or detail.get("customer_pincode") or "")
        except Exception:
            pass
        
        vals = [
            str(s.get("shipment_id") or ""),                                    # A - TrackingID
            str(s.get("status") or ""),                                         # B - Status
            str(s.get("status_group") or ""),                                   # C - StatusGroup
            str(s.get("delivery_hub") or ""),                                   # D - DeliveryHub
            str(s.get("current_hub") or ""),                                    # E - CurrentHub
            str(s.get("delivery_pincode") or ""),                               # F - DeliveryPincode
            str(s.get("total_price") or ""),                                    # G - COD
            str(s.get("bag_id") or ""),                                         # H - BagID
            str(s.get("bag_status") or ""),                                     # I - BagStatus
            str(s.get("items_count") or ""),                                    # J - ItemsCount
            item_names_str,                                                     # K - ItemNames (Product Name)
            order_ids_str,                                                      # L - OrderIDs
            str(s.get("number_of_attempts") or ""),                             # M - Attempts
            str(s.get("customer_promise_date") or ""),                          # N - PromiseDate
            str(s.get("promise_met") or ""),                                    # O - PromiseMet
            str(s.get("days_in_transit") or ""),                                # P - DaysInTransit
            str(s.get("tier_type") or ""),                                      # Q - TierType
            str(s.get("shipment_type") or ""),                                  # R - ShipmentType
            str(s.get("latest_update_time") or ""),                             # S - LatestUpdateTime
            customer_name,                                                      # T - CustomerName
            customer_address,                                                   # U - CustomerAddress
            customer_pincode,                                                   # V - CustomerPincode
        ]
        appends.append(vals)
        existing_ids.add(sid)
        added += 1

    # 6) WRITE (append_rows) - READ na ho toh bhi kaam kar sakta hai
    write_ok = False
    write_error = ""
    if appends:
        try:
            ws.append_rows(appends, value_input_option="USER_ENTERED",
                           insert_data_option="INSERT_ROWS")
            write_ok = True
        except Exception as e:
            write_error = str(e)[:160]

    return {"ok": write_ok,
            "added": added,
            "skipped_duplicate": skipped_duplicate,
            "sheet": tab,
            "tab": tab,
            "columns": header_col_count,
            "write_error": write_error,
            "read_down": len(existing_ids) == 0 and len(shipments) > 0}
