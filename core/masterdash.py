"""MASTER DASHBOARD  (round-14, 10-Dec-2026)

USER RULE: "EK ALG DASHBOARD BANA DO JISME DELIVERY ACTIVITY PTA CHALE
ADVANCED AND TELECALLER ACTIVITY PTA CHALE ADVANCED ... TOTAL SALES KYA
COLLECTION HUA HAI ... HAR EK DELIVERY BOY FIX SALARY HOTI HAI PER ORDER
BASES PR TOH VO BHI DASHBOARD PR MANGE KARNA HAI"

Is module me 4 hisse hain:

1) DELIVERY ACTIVITY  - kaunsa delivery boy ne KAB kaunsa order deliver
                        kiya, total kitni deliveries.
   Source: private/delivery.json (actual actor = record["by"]).

2) TELECALLER ACTIVITY- kitni calls, kitni CONFIRMED calls, baaki status
                        ka breakdown.
   Source: private/calls.json (call["by"], call["outcome"]).

3) TOTAL SALES + COLLECTION
   * sales  = shipments total_price (order value)
   * collection = delivery.json cod_amount (ASLI paisa)
   Source: store.all_shipments() + delivery.json.

4) DELIVERY BOY SALARY - har DP ka FIXED per-order rate (user set karta
   hai) -> salary = delivered_orders * rate.
   Source: private/dp_salary.json

Date range: IST calendar days (today / 7d / 30d / all).
"""
import json
import os
import threading
import time

from core import isttime, paths

PRIVATE_DIR = paths.PRIVATE_DIR
SALARY_FILE = os.path.join(PRIVATE_DIR, "dp_salary.json")

_lock = threading.RLock()
_mem = {"salary": None, "at": 0.0}

RANGES = {
    "today": 1,
    "7d": 7,
    "30d": 30,
    "all": 0,
}


# ── helpers ────────────────────────────────────────────────────────────────
def _stamp():
    """IST timestamp (server UTC hai - isttime hi sahi source hai)."""
    return isttime.stamp()


def _today():
    return isttime.today()


def _replace(tmp, path):
    for _ in range(6):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(0.25)
        except Exception:
            return False
    return False


def _write(d):
    try:
        os.makedirs(os.path.dirname(SALARY_FILE), exist_ok=True)
        tmp = SALARY_FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        if _replace(tmp, SALARY_FILE):
            return True
        try:
            os.remove(tmp)
        except Exception:
            pass
    except Exception:
        return False
    return False


def _num(v, d=0.0):
    try:
        if v is None or v == "":
            return d
        return float(v)
    except Exception:
        return d


def range_days(rng):
    """'today' / '7d' / '30d' / 'all' -> number of days (0 = all)."""
    k = str(rng or "all").strip().lower()
    if k in RANGES:
        return RANGES[k]
    return 0


def _from_date(days):
    """Range start date (IST) ya '' (all)."""
    if not days:
        return ""
    try:
        from datetime import timedelta
        dt = isttime.now()
        return (dt - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _in_range(ts, start):
    if not start:
        return True
    return str(ts or "")[:10] >= start


# ── DP SALARY RATES ────────────────────────────────────────────────────────
def salary_rates():
    """{dp_mobile: per_order_rate}"""
    with _lock:
        if (_mem["salary"] is not None
                and (time.time() - _mem["at"]) < 30):
            return _mem["salary"]
    out = {}
    try:
        if os.path.exists(SALARY_FILE):
            with open(SALARY_FILE, encoding="utf-8") as f:
                raw = json.load(f) or {}
            for mob, rec in (raw.get("rates") or {}).items():
                if isinstance(rec, dict):
                    out[str(mob)] = _num(rec.get("per_order"), 0)
                else:
                    out[str(mob)] = _num(rec, 0)
    except Exception:
        out = {}
    with _lock:
        _mem.update({"salary": out, "at": time.time()})
    return out


def set_salary_rates(rates):
    """rates = {mobile: per_order_rate} (float)."""
    rates = rates or {}
    clean = {}
    for mob, val in rates.items():
        mob = str(mob or "").strip()
        if not mob:
            continue
        clean[mob] = _num(val, 0)
    ok = _write({"updated": _stamp(), "rates": clean})
    if ok:
        with _lock:
            _mem.update({"salary": clean, "at": time.time()})
    return {"ok": ok, "rates": clean}


# ── DELIVERY RECORDS ───────────────────────────────────────────────────────
def delivery_records():
    """private/delivery.json ka poora map (public wrapper)."""
    try:
        from core import delivery
        return delivery._all() or {}
    except Exception:
        return {}


def _delivery_rows(days=0):
    """Normalized delivery rows (newest first)."""
    start = _from_date(days)
    out = []
    for sid, rec in (delivery_records() or {}).items():
        if not isinstance(rec, dict):
            continue
        st = str(rec.get("status") or "")
        at = str(rec.get("delivered_at") or rec.get("failed_at")
                 or rec.get("updated") or "")
        if not _in_range(at, start):
            continue
        out.append({
            "tracking_id": sid,
            "status": st,
            "by": str(rec.get("by") or ""),
            "name": str(rec.get("name") or ""),
            "cod_collected": _num(rec.get("cod_amount"), 0),
            "cod_expected": _num(rec.get("cod_expected"), 0),
            "reason": str(rec.get("reason") or ""),
            "photos": len(rec.get("photos") or []),
            "at": at,
        })
    out.sort(key=lambda x: (x.get("at") or ""), reverse=True)
    return out


# ── CALL RECORDS ───────────────────────────────────────────────────────────
def call_rows(days=0):
    """Normalized call rows (newest first)."""
    start = _from_date(days)
    out = []
    try:
        from core import ops
        cm = ops.calls_map() or {}
    except Exception:
        cm = {}
    for sid, calls in cm.items():
        for c in (calls or []):
            at = str(c.get("at") or "")
            if not _in_range(at, start):
                continue
            out.append({
                "tracking_id": sid,
                "at": at,
                "by": str(c.get("by") or ""),
                "name": str(c.get("name") or ""),
                "outcome": str(c.get("outcome") or "called"),
                "feedback": str(c.get("feedback") or ""),
                "customer_mobile": str(c.get("customer_mobile") or ""),
                "landmark": str(c.get("landmark") or ""),
            })
    out.sort(key=lambda x: (x.get("at") or ""), reverse=True)
    return out


# ── NAME MAPS ──────────────────────────────────────────────────────────────
def _team_map():
    out = {}
    try:
        from core import leads
        for m in (leads.team() or []):
            out[str(m.get("mobile") or "")] = {
                "name": str(m.get("name") or ""),
                "role": str(m.get("role") or ""),
                "active": m.get("active", True) is not False,
            }
    except Exception:
        pass
    try:
        from core import leads
        for mob, nm in (leads.dp_names() or {}).items():
            if mob and (mob not in out or not out[mob].get("name")):
                out[mob] = {"name": nm, "role": "dp", "active": True}
    except Exception:
        pass
    return out


def _order_date(s):
    """Order ka date (IST, 'YYYY-MM-DD') - range filter ke liye.

    TMS me 'order created at' hota hi nahi - closest fields:
      first_receive_time  (order network me aaya)
      latest_update_time  (last status update / movement)
      promise_date        (delivery promise)
    Pehla available field use hota hai; koi nahi to '' (range me chhootega).
    """
    for k in ("first_receive_time", "latest_update_time", "promise_date"):
        v = str((s or {}).get(k) or "").strip()
        if len(v) >= 10:
            return v[:10]
    return ""

def _shipment_index():
    """shipment_id -> {name, price, pincode, hub, at}"""
    out = {}
    try:
        from core import store
        store.load()
        for s in store.all_shipments():
            sid = str(s.get("shipment_id") or "")
            if not sid:
                continue
            out[sid] = {
                "name": str(s.get("item_names") or ""),
                "price": _num(s.get("total_price"), 0),
                "pincode": str(s.get("delivery_pincode") or ""),
                "hub": str(s.get("delivery_hub") or ""),
                "status": str(s.get("status") or ""),
                "status_group": str(s.get("status_group") or ""),
                "at": _order_date(s),
                "updated_at": str(s.get("latest_update_time") or ""),
            }
    except Exception:
        pass
    return out


# ── MAIN DASHBOARD ─────────────────────────────────────────────────────────
def dashboard(rng="7d", dp_filter=""):
    """Poora master dashboard payload."""
    days = range_days(rng)
    start = _from_date(days)
    tm = _team_map()
    dp_filter = str(dp_filter or "").strip()

    # ── delivery activity ────────────────────────────────────────────────
    drows = _delivery_rows(days)
    rates = salary_rates()
    per_dp = {}
    for r in drows:
        mob = r.get("by") or "unknown"
        if dp_filter and mob != dp_filter:
            continue
        p = per_dp.setdefault(mob, {
            "mobile": mob,
            "name": (tm.get(mob) or {}).get("name") or mob,
            "delivered": 0, "failed": 0, "cod_collected": 0.0,
            "cod_expected": 0.0, "last_at": "",
        })
        if r.get("status") == "delivered":
            p["delivered"] += 1
        else:
            p["failed"] += 1
        p["cod_collected"] += r.get("cod_collected") or 0
        p["cod_expected"] += r.get("cod_expected") or 0
        if not p["last_at"] or (r.get("at") or "") > p["last_at"]:
            p["last_at"] = r.get("at") or ""

    total_salary = 0.0
    for mob, p in per_dp.items():
        rate = _num(rates.get(mob), 0)
        p["per_order_rate"] = rate
        p["salary"] = round(p["delivered"] * rate, 2)
        total_salary += p["salary"]
        p["cod_collected"] = round(p["cod_collected"], 2)
        p["cod_expected"] = round(p["cod_expected"], 2)
        p["short"] = round(max(0.0, p["cod_expected"] - p["cod_collected"]), 2)
    dp_rows = sorted(per_dp.values(),
                     key=lambda x: (-x.get("delivered", 0), x.get("name", "")))

    # ── telecaller activity ───────────────────────────────────────────────
    crows = call_rows(days)
    per_tc = {}
    for c in crows:
        mob = c.get("by") or "unknown"
        p = per_tc.setdefault(mob, {
            "mobile": mob,
            "name": (tm.get(mob) or {}).get("name") or c.get("name") or mob,
            "calls": 0, "confirmed": 0, "delivered": 0, "not_delivered": 0,
            "cancelled": 0, "rto": 0, "callback": 0, "wrong_number": 0,
            "called": 0, "other": 0, "ringing": 0, "busy": 0,
            "leads": set(), "last_at": "",
        })
        p["calls"] += 1
        p["leads"].add(c.get("tracking_id") or "")
        oc = (c.get("outcome") or "called").lower()
        fb = (c.get("feedback") or "").lower()
        if oc == "confirmed":
            p["confirmed"] += 1
        elif oc == "delivered":
            p["delivered"] += 1
        elif oc == "not_delivered":
            p["not_delivered"] += 1
            # ⚠️ TC app "Ringing No Response" / "Busy" dono ko
            #    outcome='not_delivered' deta hai - user ko alag-alag
            #    breakdown chahiye to FEEDBACK text se pehchan lo.
            if "busy" in fb:
                p["busy"] += 1
            elif "ring" in fb:
                p["ringing"] += 1
        elif oc == "cancelled":
            p["cancelled"] += 1
        elif oc == "rto":
            p["rto"] += 1
        elif oc == "callback":
            p["callback"] += 1
        elif oc == "wrong_number":
            p["wrong_number"] += 1
        elif oc == "called":
            p["called"] += 1
        else:
            p["other"] += 1
        if not p["last_at"] or (c.get("at") or "") > p["last_at"]:
            p["last_at"] = c.get("at") or ""
    tc_rows = []
    for p in per_tc.values():
        p["leads_called"] = len(p["leads"])
        p.pop("leads", None)
        tc_rows.append(p)
    tc_rows.sort(key=lambda x: (-x.get("calls", 0), x.get("name", "")))

    # ── sales + collection ────────────────────────────────────────────────
    # SALES range-aware hai: sirf us period me aaye orders ka value.
    ship = _shipment_index()
    sales_total = 0.0
    sales_delivered = 0.0
    orders_total = 0
    delivered_ids = set()
    for sid, rec in (delivery_records() or {}).items():
        if isinstance(rec, dict) and str(rec.get("status") or "") == "delivered":
            delivered_ids.add(str(sid))
    for sid, s in ship.items():
        # order range me aaya (first_receive_time) YA us period me koi
        # movement hua (latest_update_time) -> dono "is period ka order"
        if start and not (_in_range(s.get("at"), start)
                          or _in_range(s.get("updated_at"), start)):
            continue
        price = s.get("price") or 0
        sales_total += price
        orders_total += 1
        if sid in delivered_ids:
            sales_delivered += price
    cod_collected = round(sum(r.get("cod_collected") or 0
                               for r in drows
                               if r.get("status") == "delivered"), 2)

    # ── recent activity rows (with item name) ────────────────────────────
    recent_deliveries = []
    for r in drows[:60]:
        s = ship.get(r["tracking_id"]) or {}
        recent_deliveries.append({
            "at": r.get("at") or "",
            "by": r.get("by") or "",
            "name": (tm.get(r.get("by")) or {}).get("name") or r.get("name") or "",
            "tracking_id": r.get("tracking_id") or "",
            "item": s.get("name") or "",
            "cod": s.get("price") or 0,
            "collected": r.get("cod_collected") or 0,
            "status": r.get("status") or "",
            "photos": r.get("photos") or 0,
        })
    recent_calls = []
    for c in crows[:60]:
        s = ship.get(c["tracking_id"]) or {}
        recent_calls.append({
            "at": c.get("at") or "",
            "by": c.get("by") or "",
            "name": (tm.get(c.get("by")) or {}).get("name") or c.get("name") or "",
            "tracking_id": c.get("tracking_id") or "",
            "item": s.get("name") or "",
            "outcome": c.get("outcome") or "",
            "customer_mobile": c.get("customer_mobile") or "",
        })

    # ── stock (round-14) ─────────────────────────────────────────────────
    stock_rows = []
    stock_value = 0.0
    try:
        from core import stock
        stock_rows = stock.summary()
        stock_value = stock.stock_value()
    except Exception:
        stock_rows = []

    # ── team roster (DP + TC) with salary rate ───────────────────────────
    roster = []
    for mob, m in tm.items():
        role = m.get("role") or ""
        if role not in ("dp", "tc", "both"):
            continue
        roster.append({
            "mobile": mob,
            "name": m.get("name") or mob,
            "role": role,
            "active": m.get("active", True),
            "per_order_rate": _num(rates.get(mob), 0),
            "delivered": (per_dp.get(mob) or {}).get("delivered", 0),
            "calls": (per_tc.get(mob) or {}).get("calls", 0),
            "salary": (per_dp.get(mob) or {}).get("salary", 0),
        })
    roster.sort(key=lambda x: (x.get("role") or "", x.get("name") or ""))

    return {
        "ok": True,
        "range": str(rng or "all"),
        "from": start or "all",
        "to": _today(),
        "sales": {
            "orders_total": orders_total,
            "sales_total": round(sales_total, 2),
            "sales_delivered": round(sales_delivered, 2),
            "sales_pending": round(sales_total - sales_delivered, 2),
            "cod_collected": cod_collected,
        },
        "activity": {
            "deliveries_total": sum(p.get("delivered", 0) for p in dp_rows),
            "delivery_failures": sum(p.get("failed", 0) for p in dp_rows),
            "calls_total": sum(p.get("calls", 0) for p in tc_rows),
            "calls_confirmed": sum(p.get("confirmed", 0) for p in tc_rows),
            "leads_called": sum(p.get("leads_called", 0) for p in tc_rows),
        },
        "salary": {
            "total": round(total_salary, 2),
            "rates": rates,
        },
        "delivery_rows": dp_rows,
        "telecaller_rows": tc_rows,
        "roster": roster,
        "recent_deliveries": recent_deliveries,
        "recent_calls": recent_calls,
        "stock": {
            "rows": stock_rows,
            "value": stock_value,
            "low": [x for x in stock_rows if x.get("low_stock")],
        },
    }
