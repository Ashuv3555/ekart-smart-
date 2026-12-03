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
except ImportError:                     # direct module import
    from . import paths  # type: ignore

DATA_DIR = paths.DATA_DIR
PRIVATE_DIR = paths.PRIVATE_DIR
TEAM_FILE = os.path.join(PRIVATE_DIR, "team.json")
ASSIGN_FILE = os.path.join(PRIVATE_DIR, "assignments.json")

DEFAULT_SHEET_ID = "1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg"

_lock = threading.Lock()
_sheet_cache = {"sh": None, "at": 0}
_pin_cache = {"map": None, "at": 0}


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
    os.replace(tmp, path)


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
        _write(TEAM_FILE, {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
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
def assignments():
    d = _read(ASSIGN_FILE, {})
    a = d.get("assignments") or {}
    return a if isinstance(a, dict) else {}


def save_assignments(a):
    with _lock:
        _write(ASSIGN_FILE, {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "count": len(a), "assignments": a})
    return a


def assign(ids, dp=None, tc=None, by="admin", note=""):
    """Assign delivery boy / telecaller for tracking ids."""
    a = assignments()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    n = 0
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
        n += 1
    save_assignments(a)
    return n


def unassign(ids):
    a = assignments()
    n = 0
    for sid in ids:
        sid = str(sid or "").strip()
        if sid in a:
            del a[sid]
            n += 1
    save_assignments(a)
    return n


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


def _sheet():
    now = time.time()
    if _sheet_cache["sh"] and now - _sheet_cache["at"] < 300:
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
    sid = os.environ.get("EKART_SHEET_ID", DEFAULT_SHEET_ID)
    sh = gc.open_by_key(sid)
    _sheet_cache["sh"] = sh
    _sheet_cache["at"] = now
    return sh


def sheet_team():
    """Login tab se team read (dp + tc)."""
    sh = _sheet()
    ws = sh.worksheet("Login")
    rows = ws.get_all_values()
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


def pincode_map():
    """hubs tab: pincode -> {user, mobile} (auto-assign ke liye)."""
    now = time.time()
    if _pin_cache["map"] and now - _pin_cache["at"] < 600:
        return _pin_cache["map"]
    out = {}
    try:
        sh = _sheet()
        ws = sh.worksheet("hubs")
        for r in ws.get_all_values()[1:]:
            if not r or len(r) < 4:
                continue
            pin = r[0].strip()
            mob = _norm_mobile(r[3])
            if pin and mob and mob.isdigit() and len(mob) == 10:
                out[pin] = {"user": r[2].strip(), "mobile": mob}
    except Exception:
        out = {}
    _pin_cache["map"] = out
    _pin_cache["at"] = now
    return out


def auto_assign(shipment_rows, by="admin", use_pincode=True):
    """DP = pincode map se, fallback round-robin. TC = round-robin."""
    mem = team_stats()
    dps = mem["dps"]
    tcs = mem["tcs"]
    if not dps:
        return {"ok": False, "error": "the team list is empty - import the team first "
                                      "(from the sheet or manually)"}
    pinmap = pincode_map() if use_pincode else {}
    dp_i = 0
    tc_i = 0
    n = 0
    for s in shipment_rows:
        sid = s.get("shipment_id")
        pin = str(s.get("delivery_pincode") or "").strip()
        dp = ""
        if pin and pin in pinmap:
            dp = pinmap[pin]["mobile"]
        if not dp:
            dp = dps[dp_i % len(dps)]["mobile"]
            dp_i += 1
        tc = ""
        if tcs:
            tc = tcs[tc_i % len(tcs)]["mobile"]
            tc_i += 1
        assign([sid], dp=dp, tc=tc, by=by)
        n += 1
    return {"ok": True, "assigned": n, "dp_used": len(dps),
            "tc_used": len(tcs), "pincode_hits": len(pinmap)}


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
