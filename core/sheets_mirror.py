"""NIGHTLY GOOGLE SHEETS SNAPSHOT - live data ki copy ek sheet tab me.

Isse admin/manager Excel (ya Google Sheet) se seedha data dekh sakta hai,
bina web app khole. Raat ko ek baar refresh hota hai.

Sheet tab: "Snapshot" (har run me poora overwrite hota hai).

⚠️ Google service-account key PRIVATE folder me honi chahiye
(`private/credentials.json` ya `EKART_SHEET_CREDENTIALS`). Key na ho to
module chup-chaap skip kar deta hai - app kabhi crash nahi hoga.
"""
import json
import os
import threading
import time

try:
    from core import paths, store
    from core import isttime
except ImportError:                     # direct module import
    from . import paths, store  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "sheets_mirror_state.json")
TAB = "Snapshot"

_lock = threading.Lock()

HEADERS = ["tracking_id", "status", "status_group", "is_delivered",
           "item_names", "total_price", "delivery_pincode", "delivery_hub",
           "current_hub", "bag_id", "dp", "tc", "lead_status", "calls",
           "last_call_at", "last_feedback", "customer_name", "address",
           "city", "pincode", "customer_mobile", "updated"]


def _stamp():
    return isttime.stamp()


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def available():
    """Credentials maujood hain? (sheet open ho sakti hai?)"""
    try:
        from core import leads
        return bool(leads.sheet_available())
    except Exception:
        return False


def _rows(limit=0):
    store.load()
    try:
        from core import leads, ops
        a = leads.assignments()
        sm = ops.status_map()
        cm = ops.calls_map()
        mem = {m["mobile"]: m for m in leads.team()}
    except Exception:
        a, sm, cm, mem = {}, {}, {}, {}
    det = store.load().get("detail") or {}
    out = []
    for s in store.all_shipments():
        sid = s.get("shipment_id")
        if not sid:
            continue
        d = det.get(sid) or {}
        rec = a.get(sid) or {}
        calls = cm.get(sid) or []
        last = calls[-1] if calls else {}
        st = (sm.get(sid) or {})
        addr = " ".join(x for x in [d.get("address1"), d.get("address2"),
                                    d.get("city")] if x)
        out.append([
            sid, s.get("status") or "", s.get("status_group") or "",
            s.get("is_delivered") or "", s.get("item_names") or "",
            s.get("total_price") or 0, s.get("delivery_pincode") or "",
            s.get("delivery_hub") or "", s.get("current_hub") or "",
            s.get("bag_id") or "", rec.get("dp") or "", rec.get("tc") or "",
            st.get("status") or "", len(calls), last.get("at") or "",
            last.get("feedback") or "", d.get("customer_name") or "",
            addr, d.get("city") or "", d.get("pincode") or "",
            last.get("customer_mobile") or "",
            s.get("latest_update_time") or "",
        ])
        if limit and len(out) >= limit:
            break
    return out


def snapshot(limit=0):
    """Sheet tab me data likho."""
    if not available():
        return {"ok": False, "skipped": True,
                "error": "Google Sheet credentials were not found"}
    with _lock:
        try:
            from core import leads
            sh = leads._sheet()
            try:
                ws = sh.worksheet(TAB)
            except Exception:
                ws = sh.add_worksheet(title=TAB, rows=1, cols=len(HEADERS))
            rows = _rows(limit=limit)
            ws.clear()
            ws.append_row(HEADERS)
            if rows:
                ws.append_rows(rows, value_input_option="USER_ENTERED",
                               insert_data_option="INSERT_ROWS")
            st = _read(STATE_FILE, {})
            st["last_at"] = _stamp()
            st["last_rows"] = len(rows)
            st["tab"] = TAB
            st["ok"] = True
            _write(STATE_FILE, st)
            return {"ok": True, "rows": len(rows), "tab": TAB}
        except Exception as e:
            st = _read(STATE_FILE, {})
            st["last_at"] = _stamp()
            st["ok"] = False
            st["last_error"] = "%s: %s" % (type(e).__name__, e)
            _write(STATE_FILE, st)
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def status():
    st = _read(STATE_FILE, {})
    st["ok"] = True
    st["available"] = available()
    st["tab"] = TAB
    st.setdefault("last_at", "")
    st.setdefault("last_rows", 0)
    return st


def scheduler_thread():
    """Raat 4:00 baje sheet mirror refresh."""
    import datetime
    while True:
        try:
            now = datetime.datetime.now()
            nxt = now.replace(hour=4, minute=0, second=0, microsecond=0)
            if nxt <= now:
                nxt += datetime.timedelta(days=1)
            wait = max(60, (nxt - now).total_seconds())
            time.sleep(wait)
            snapshot()
        except Exception:
            time.sleep(600)
