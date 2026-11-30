"""TMS CLIENT - relay tunnel se bulk search (multi-track).

Flow: VPN laptop -> byethost relay -> internal TMS (10.24.1.71).

Relay secret env var se aata hai (EKART_RELAY_SECRET). Code me hard-coded
kuch nahi hai - public repo safe rehta hai.

Bulk search ek call me 3000 IDs leta hai; chunk fail ho to half-split
karke retry hota hai.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

RELAY_URL = os.environ.get(
    "EKART_RELAY_URL", "https://ekart.byethost7.com/api/relay.php")
TMS_BASE = os.environ.get("EKART_TMS_BASE", "http://10.24.1.71")
PREFER_HOST = os.environ.get("EKART_PREFER_HOST", "DESKTOP-3631OUD")
MAX_CHUNK = int(os.environ.get("EKART_MAX_CHUNK", "3000"))


def secret():
    return os.environ.get("EKART_RELAY_SECRET", "")


def _post(payload, timeout=120):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        RELAY_URL, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "ekart-smart/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def relay(action, timeout=120, **extra):
    p = {"key": secret(), "action": action}
    p.update(extra)
    return _post(p, timeout=timeout)


def client_status():
    try:
        return relay("client_status", timeout=45)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def csrf_token():
    """TMS SPA page se real csrf-token (36 chars)."""
    try:
        from urllib.request import urlopen
        req = urllib.request.Request(
            TMS_BASE + "/hub-ops-routes-api/", headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=30) as r:
            html = r.read().decode("utf-8", "replace")
        import re
        m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def _proxy(method, url, headers=None, body=None, timeout=180):
    """relay proxy_push + proxy_fetch."""
    import uuid
    rid = uuid.uuid4().hex
    payload = {
        "key": secret(), "action": "proxy_push", "request_id": rid,
        "method": method.upper(), "url": url, "headers": headers or {},
        "body": base64.b64encode(body).decode() if body else "",
        "session_key": "", "follow": 0, "prefer_host": PREFER_HOST,
    }
    p = _post(payload, timeout=120)
    if not p.get("ok"):
        return {"status_code": 0, "text": "", "error": p.get("error", "PUSH_FAIL")}
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = _post({"key": secret(), "action": "proxy_fetch",
                       "request_id": rid}, timeout=60)
        except Exception:
            r = {}
        if r.get("ok") and r.get("ready"):
            raw = base64.b64decode(r.get("body") or "") if r.get("body") else b""
            return {"status_code": int(r.get("status_code") or 0),
                    "text": raw.decode("utf-8", "replace")}
        time.sleep(3)
    try:
        _post({"key": secret(), "action": "proxy_drop", "request_id": rid},
              timeout=20)
    except Exception:
        pass
    return {"status_code": 0, "text": "", "error": "TIMEOUT"}


def _headers(csrf):
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "csrf-token": csrf,
        "X-Requested-With": "XMLHttpRequest",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 Chrome/140.0.0.0 Safari/537.36",
        "Origin": TMS_BASE,
        "Referer": TMS_BASE + "/hub-ops-routes-api/",
    }


def multi_track(ids, chunk=None, timeout=300, progress=None):
    """Bulk search. Returns dict of shipment_id -> record.

    chunk None -> max chunk (3000) - 1 call me poora batch.
    Fail ho to half-split karke retry.
    """
    ids = [i.strip() for i in ids if i and i.strip()]
    if not ids:
        return {}
    if not secret():
        return {}
    chunk = chunk or MAX_CHUNK
    csrf = csrf_token()
    if not csrf:
        # SPA html nahi mila - relay worker ke paas session hai, csrf
        # optional maano, headers me bhej do kuch bhi
        csrf = ""
    out = {}

    def call(ch):
        body = json.dumps(ch).encode()
        r = _proxy("POST", TMS_BASE + "/hub-ops-routes-api/sal-proxy/v1/"
                   "shipment/multi-track",
                   headers=_headers(csrf), body=body, timeout=timeout)
        try:
            d = json.loads(r.get("text") or "")
        except Exception:
            d = {}
        return r.get("status_code") == 200 and isinstance(d.get("shipments"),
                                                          list), d

    def go(ch, depth=0):
        ok, d = call(ch)
        if ok:
            got = d.get("shipments") or []
            for s in got:
                sid = s.get("shipment_id")
                if sid:
                    out[sid] = s
            if progress:
                progress(len(out))
            return
        if len(ch) == 1:
            if progress:
                progress(len(out))
            return
        h = len(ch) // 2
        go(ch[:h], depth + 1)
        go(ch[h:], depth + 1)

    for i in range(0, len(ids), chunk):
        go(ids[i:i + chunk])
    return out


def save_result(records, out_dir):
    """Fetched records ko data/shipments.json format me save karo."""
    from tools.build_data import build_shipments
    mt = {"shipments": records, "ids": sorted(records.keys())}
    ships = build_shipments(mt)
    p = os.path.join(out_dir, "shipments.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "count": len(ships), "shipments": ships},
                  f, ensure_ascii=False, separators=(",", ":"))
    return p, len(ships)


# ══ BULK BAG SEARCH ═══════════════════════════════════════════════════
# TMS loadservice/bag/multi-track
# NOTE: 300 bags/call pe server HTTP 500 deta hai - safe limit 150 hai.
BAG_MAX_CHUNK = int(os.environ.get("EKART_BAG_MAX_CHUNK", "150"))


def _pick_sids(d):
    ids = []

    def add(v):
        if isinstance(v, str) and v.strip():
            s = v.strip()
            if s not in ids:
                ids.append(s)
        elif isinstance(v, dict):
            for kk in ("shipment_id", "shipment_tracking_id", "id",
                       "tracking_id", "waybill"):
                if kk in v and isinstance(v[kk], str):
                    add(v[kk])
                    break

    def walk(o, depth=0):
        if depth > 6:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                kl = str(k).lower()
                if kl in ("shipment_ids", "shipment_id_list") and isinstance(v, list):
                    for x in v:
                        add(x)
                elif kl in ("shipments", "shipment_list", "data",
                            "results") and isinstance(v, list):
                    for x in v:
                        add(x)
                walk(v, depth + 1)
        elif isinstance(o, list):
            for x in v[:300]:
                walk(x, depth + 1)

    walk(d)
    good = [x for x in ids if len(x) >= 9 and x[:3].isalpha()]
    return good or ids


def bag_multi_track(bag_ids, chunk=None, timeout=420, progress=None):
    """Bulk bag search. Returns {bag_tracking_id: record}."""
    ids = [i.strip() for i in bag_ids if i and i.strip()]
    if not ids or not secret():
        return {}
    chunk = chunk or BAG_MAX_CHUNK
    csrf = csrf_token()
    out = {}

    def call(ch):
        body = json.dumps({"bag_tracking_ids": ch}).encode()
        r = _proxy("POST", TMS_BASE + "/hub-ops-routes-api/sal-proxy/v1/"
                   "loadservice/bag/multi-track",
                   headers=_headers(csrf), body=body, timeout=timeout)
        try:
            d = json.loads(r.get("text") or "")
        except Exception:
            d = {}
        return r.get("status_code") == 200, d

    def go(ch, depth=0):
        ok, d = call(ch)
        if ok:
            n = 0
            for grp in (d.get("results") or []):
                for b in (grp.get("data") or []):
                    bid = b.get("bag_tracking_id")
                    if bid:
                        out[bid] = b
                        n += 1
            if progress:
                progress(len(out))
            return
        if len(ch) == 1:
            if progress:
                progress(len(out))
            return
        h = len(ch) // 2
        go(ch[:h], depth + 1)
        go(ch[h:], depth + 1)

    for i in range(0, len(ids), chunk):
        go(ids[i:i + chunk])
    return out


def save_bags(records, out_dir):
    """Bag records -> data/bags.json (web app ke liye)."""
    index = {}
    rows = []
    for bid in sorted(records):
        b = records[bid]
        sids = b.get("shipment_ids") or []
        for s in sids:
            index.setdefault(s, []).append(bid)
        rows.append({
            "bag_tracking_id": bid,
            "bag_status": b.get("bag_status"),
            "shipment_count": len(sids),
            "consignment_id": b.get("consignment_id"),
            "source_hub_name": b.get("source_hub_name"),
            "destination_hub_name": b.get("destination_hub_name"),
            "current_hub_name": b.get("current_hub_name"),
            "bag_receive_time": b.get("bag_receive_time"),
            "shipment_ids": sids,
        })
    p = os.path.join(out_dir, "bags.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "count": len(rows), "unique_shipments": len(index),
                   "bags": rows, "index": index},
                  f, ensure_ascii=False, separators=(",", ":"))
    return p, len(rows), len(index)
