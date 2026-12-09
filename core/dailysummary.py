"""DAILY SUMMARY - roz ka business summary (admin + team).

Kya hai isme:
  * aaj kitni calls, kitne leads, kitne confirmed / delivered
  * per-telecaller aur per-delivery-boy performance
  * COD value (delivered vs pending)
  * bag / item highlights

Delivery:
  1. `private/summaries/YYYY-MM-DD.txt` me save (har din)
  2. optional webhook (Telegram bot API) - URL `private/summary_webhook.txt`
     me ho to message bhejega. Nahi hai to sirf file me likha jayega.

⚠️ TESTING: real message kabhi nahi jayega - webhook sirf tab use hota hai
jab wo PRIVATE file me set ho. Selftest me ye file nahi hoti.
"""
import json
import os
import threading
import time

try:
    from core import ops, paths, store
    from core import isttime
except ImportError:                     # direct module import
    from . import ops, paths, store  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
OUT_DIR = os.path.join(PRIVATE_DIR, "summaries")
WEBHOOK_FILE = os.path.join(PRIVATE_DIR, "summary_webhook.txt")
STATE_FILE = os.path.join(PRIVATE_DIR, "summary_state.json")

_lock = threading.Lock()


def _stamp():
    # ⚠️ (09-Dec) IST - daily summary ka "aaj" team ka calendar day.
    return isttime.stamp()


def _today():
    # ⚠️ (09-Dec) IST - server UTC hai. Raat 00:00-05:30 IST me ye
    #    KAL ka date deta tha -> summary galat din ka banta tha.
    return isttime.today()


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


def build(day=None):
    """Aaj (ya di gayi date) ka summary - dict."""
    day = day or _today()
    store.load()
    calls = ops.call_report(limit=0)
    today_calls = [c for c in calls if str(c.get("at") or "").startswith(day)]
    sm = ops.status_map()
    a = _read(os.path.join(PRIVATE_DIR, "assignments.json"), {})
    a = a.get("assignments") or {}

    per_user = {}
    for c in today_calls:
        k = c.get("by") or "unknown"
        u = per_user.setdefault(k, {"mobile": k, "name": c.get("name") or "",
                                    "calls": 0, "leads": set()})
        u["calls"] += 1
        u["leads"].add(c.get("tracking_id"))
    per_dp = {}
    for sid, rec in a.items():
        dp = rec.get("dp") or ""
        if not dp:
            continue
        stt = (sm.get(sid) or {}).get("status") or ""
        d = per_dp.setdefault(dp, {"mobile": dp, "assigned": 0,
                                    "delivered": 0, "confirmed": 0,
                                    "pending": 0, "cod": 0.0, "cod_ok": 0.0})
        d["assigned"] += 1
        row = (store.load().get("by_id") or {}).get(sid) or {}
        try:
            d["cod"] += float(row.get("total_price") or 0)
        except Exception:
            pass
        if stt == "delivered":
            d["delivered"] += 1
            try:
                d["cod_ok"] += float(row.get("total_price") or 0)
            except Exception:
                pass
        elif stt == "confirmed":
            d["confirmed"] += 1
        else:
            d["pending"] += 1

    tcs = []
    for u in per_user.values():
        u["leads"] = len(u["leads"])
        tcs.append(u)
    tcs.sort(key=lambda x: -x["calls"])
    dps = sorted(per_dp.values(), key=lambda x: -x["assigned"])

    cod_total = 0.0
    cod_delivered = 0.0
    pend = 0
    delivered = 0
    confirmed = 0
    by_id = store.load().get("by_id") or {}
    for sid, stt in sm.items():
        s = stt.get("status") or ""
        row = by_id.get(sid) or {}
        try:
            v = float(row.get("total_price") or 0)
        except Exception:
            v = 0.0
        cod_total += v
        if s == "delivered":
            delivered += 1
            cod_delivered += v
        elif s == "confirmed":
            confirmed += 1
        else:
            pend += 1

    return {
        "day": day,
        "generated": _stamp(),
        "calls": len(today_calls),
        "leads_called": len({c.get("tracking_id") for c in today_calls}),
        "delivered": delivered,
        "confirmed": confirmed,
        "pending": pend,
        "cod_total": round(cod_total, 2),
        "cod_delivered": round(cod_delivered, 2),
        "cod_pending": round(cod_total - cod_delivered, 2),
        "shipments": len(by_id),
        "per_telecaller": tcs[:50],
        "per_delivery_boy": dps[:50],
    }


def as_text(s=None):
    """Summary ko English text me badlo (WhatsApp / Telegram ke liye)."""
    s = s or build()
    lines = [
        "EKART SMART - Daily Summary (%s)" % s.get("day"),
        "",
        "Calls today: %d   |   Leads called: %d"
        % (s.get("calls") or 0, s.get("leads_called") or 0),
        "Delivered: %d   |   Confirmed: %d   |   Pending: %d"
        % (s.get("delivered") or 0, s.get("confirmed") or 0,
           s.get("pending") or 0),
        "COD total: Rs %.2f   |   COD delivered: Rs %.2f   |   COD pending: Rs %.2f"
        % (s.get("cod_total") or 0, s.get("cod_delivered") or 0,
           s.get("cod_pending") or 0),
        "",
        "Top telecallers:",
    ]
    for u in (s.get("per_telecaller") or [])[:5]:
        lines.append("  %s - %d calls (%d leads)"
                     % (u.get("name") or u.get("mobile"), u.get("calls") or 0,
                        u.get("leads") or 0))
    lines.append("")
    lines.append("Delivery boys:")
    for d in (s.get("per_delivery_boy") or [])[:5]:
        lines.append("  %s - %d assigned, %d delivered, %d confirmed, %d pending"
                     % (d.get("mobile"), d.get("assigned") or 0,
                        d.get("delivered") or 0, d.get("confirmed") or 0,
                        d.get("pending") or 0))
    return "\n".join(lines)


def webhook_url():
    try:
        if os.path.exists(WEBHOOK_FILE):
            with open(WEBHOOK_FILE, encoding="utf-8") as f:
                return f.read().strip()
    except Exception:
        pass
    return ""


def send(day=None, force=False):
    """Summary banao, file me likho, aur (agar webhook set hai) bhejo.

    ⚠️ (09-Dec) BUG FIX: do problems the -
       1) file-write ka exception chup-chaap ignore hota tha par return
          me "ok": True jaata tha -> admin ko "saved" dikhta tha par
          file likhi hi nahi gayi (aur recent() me list nahi hoti).
       2) `(force or True)` HAMESHA True tha -> `force` parameter ka
          koi effect nahi tha (dead parameter). Ab `force=False` par
          webhook bheja nahi jata.
    """
    s = build(day)
    txt = as_text(s)
    err = ""
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    path = os.path.join(OUT_DIR, "%s.txt" % s["day"])
    if not err:
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(txt + "\n")
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
    sent = False
    url = webhook_url()
    if url and force and not err:
        try:
            import urllib.request
            data = json.dumps({"text": txt}).encode("utf-8")
            rq = urllib.request.Request(url, data=data,
                                        headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(rq, timeout=20) as resp:
                sent = 200 <= resp.status < 300
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
    st = _read(STATE_FILE, {})
    st["last_day"] = s["day"]
    st["last_at"] = _stamp()
    st["sent"] = sent
    st["file"] = path
    if not _write(STATE_FILE, st):
        err = err or "could not save the summary state"
    return {"ok": not err, "summary": s, "file": path, "sent": sent,
            "webhook": bool(url), "error": err}


def recent(limit=10):
    """Pichhle summaries (list view ke liye)."""
    try:
        names = sorted(os.listdir(OUT_DIR), reverse=True)[:limit]
    except Exception:
        return []
    out = []
    for n in names:
        p = os.path.join(OUT_DIR, n)
        try:
            st = os.stat(p)
        except Exception:
            continue
        out.append({"day": n.replace(".txt", ""), "file": p,
                    "size": st.st_size,
                    "at": isttime.full(st.st_mtime)})
    return out


def scheduler_thread():
    """Roz raat 8:30 IST baje summary bhejo (app ke andar - cron nahi chahiye).

    ⚠️ (09-Dec) BUG FIX: pehle `datetime.datetime.now()` use hota tha.
       Server ka TZ = UTC hai -> "8:30" UTC hota tha = 14:00 IST
       (summary 5h30m late!). Ab IST-aware clock use hoti hai, jaisa
       baaki app me (core/isttime.py).
    """
    import datetime
    while True:
        try:
            now = isttime.now()
            nxt = now.replace(hour=8, minute=30, second=0, microsecond=0)
            if nxt <= now:
                nxt += datetime.timedelta(days=1)
            wait = max(60, (nxt - now).total_seconds())
            time.sleep(wait)
            st = _read(STATE_FILE, {})
            day = _today()
            if st.get("last_day") != day:
                # ⚠️ scheduler khud bhejta hai -> force=True
                send(day, force=True)
        except Exception:
            time.sleep(600)
