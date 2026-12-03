"""TMS CLIENT - relay tunnel se search (single + bulk, tracking + bag).

Flow: app -> byethost relay -> VPN laptop (DESKTOP-3631OUD) -> TMS 10.24.1.71

Relay secret env var se aata hai (EKART_RELAY_SECRET). Code me hard-coded
kuch nahi hai - public repo safe rehta hai.

SESSION: TMS BFF ko `session` cookie + `csrf-token` chahiye. Ye relay ke
`get_config` se aata hai (VPN worker regularly push karta hai). Token 1 ghante
ka hota hai - 401 aaye to app khud VPN laptop ko "SESSION REFRESH" bhej ke
naya session le aata hai (user ko kuch na karna padta).

Bulk search ek call me 3000 tracking IDs leta hai; chunk fail ho to
half-split karke retry hota hai. Bulk BAG search ka safe limit 150 hai
(300 pe server HTTP 500 deta hai).
"""
import base64
import json
import os
import re
import time

from core import relay as relay_client

try:
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RELAY_URL = os.environ.get(
    "EKART_RELAY_URL", "https://ekart.byethost7.com/api/relay.php")
TMS_BASE = os.environ.get("EKART_TMS_BASE", "http://10.24.1.71")
PREFER_HOST = os.environ.get("EKART_PREFER_HOST", "DESKTOP-3631OUD")
MAX_CHUNK = int(os.environ.get("EKART_MAX_CHUNK", "3000"))
# Bag multi-track: TMS 250 bags tak fast hai (~8s), 300 par 90s me mar
# jaata hai. 200 safe hai - aur chunks parallel chalti hain.
BAG_MAX_CHUNK = int(os.environ.get("EKART_BAG_MAX_CHUNK", "200"))
CFG_TTL = int(os.environ.get("EKART_CFG_TTL", "240"))
CSRF_TTL = int(os.environ.get("EKART_CSRF_TTL", "3600"))
PROXY_WAIT = int(os.environ.get("EKART_PROXY_WAIT", "120"))
TERMINAL_DEFAULT = os.environ.get(
    "EKART_TERMINAL_ID", "01c22307-631f-4b0e-9c9a-7d3e1b9c8f2a")

_CFG = {"cfg": None, "at": 0.0, "csrf": "", "csrf_at": 0.0, "csrf_session": ""}
_REFRESH_LOCK = {"at": 0.0}
_LAST_ERR = {"code": 0, "text": "", "error": ""}
# Per-ID detail endpoint (/shipment/<id>/track) aksar 500 deta hai jabki
# multi-track chalta hai -> har search me 2 extra slow calls. Jab tak woh
# endpoint fail hota rahe, use skip karte hain (har 5 min me ek baar try).
_DETAIL_STATE = {"fail": 0, "broken_until": 0.0, "last_try": 0.0}
DETAIL_BROKEN_TTL = int(os.environ.get("EKART_DETAIL_BROKEN_TTL", "300"))
POLL_SLEEP = float(os.environ.get("EKART_POLL_SLEEP", "0.7"))


def last_error():
    """Last TMS call ka error (VPN_OFF / TIMEOUT / RELAY_FAIL etc.)."""
    return dict(_LAST_ERR)


def secret():
    """Relay secret - env var ya private file (gitignored).

    Priority:
      1. env EKART_RELAY_SECRET
      2. data/private/relay_secret.txt   (FTP upload se set kar sakte ho,
         env var ki zaroorat nahi)

    ⚠️ UTF-8 BOM hataya jata hai - Windows se file upload karne par BOM
    lag jata hai aur relay "BAD_KEY" de deta tha.
    """
    e = os.environ.get("EKART_RELAY_SECRET")
    if e:
        return e.strip().lstrip("\ufeff")
    try:
        p = paths.private_file("relay_secret.txt")
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig") as f:
                return f.read().strip().lstrip("\ufeff")
    except Exception:
        pass
    return ""


def _post(payload, timeout=120):
    """Relay POST - SSL (expired cert fallback) + byethost JS challenge solve."""
    return relay_client.post_any(payload, timeout=timeout)


def relay(action, timeout=120, **extra):
    p = {"key": secret(), "action": action}
    p.update(extra)
    return _post(p, timeout=timeout)


# ══ SESSION ═════════════════════════════════════════════════════════════
def live_config(force=False):
    """Relay se live config (session cookie + csrf secret)."""
    now = time.time()
    if (not force and _CFG["cfg"] and _CFG["cfg"].get("session")
            and now - _CFG["at"] < CFG_TTL):
        return _CFG["cfg"]
    try:
        # jis relay par session config hai wahi chahiye - primary par
        # khaali config ho to standby se le lo
        def _has_session(r):
            cj = (r or {}).get("config_json") or ""
            if not cj:
                return False
            try:
                return bool(json.loads(cj).get("session"))
            except Exception:
                return False

        d = relay_client.post_any_with_session(
            {"key": secret(), "action": "get_config"}, timeout=45, retries=2,
            need=_has_session)
    except Exception:
        return _CFG["cfg"] or {}
    cj = d.get("config_json") or ""
    cfg = {}
    if cj:
        try:
            cfg = json.loads(cj)
        except Exception:
            cfg = {}
    if cfg.get("session"):
        _CFG["cfg"] = cfg
        _CFG["at"] = now
        # csrf token session se juda hota hai - naya session aaya to csrf
        # invalid ho jayega (tab 205 aakar reset hota hai). Yahan reset
        # nahi karte, warna har config refresh par 30-45s ka "active"
        # call dobara lag jata hai.
        if _CFG.get("csrf_session") and _CFG["csrf_session"] != cfg.get("session"):
            _CFG["csrf"] = ""
            _CFG["csrf_at"] = 0.0
    return cfg or _CFG["cfg"] or {}


def session_age(cfg):
    sess = (cfg or {}).get("session") or ""
    if not sess:
        return 10 ** 9
    try:
        d = json.loads(base64.b64decode(sess + "=" * (-len(sess) % 4))
                       .decode("utf-8", "replace"))
        at = (d.get("hub-ops") or {}).get("accessToken") or ""
        p = at.split(".")[1]
        pay = json.loads(base64.urlsafe_b64decode(
            p + "=" * (-len(p) % 4)).decode("utf-8", "replace"))
        return int(time.time()) - int(pay.get("iat") or 0)
    except Exception:
        return 10 ** 9


def session_expired(cfg):
    sess = (cfg or {}).get("session") or ""
    if not sess:
        return True
    try:
        d = json.loads(base64.b64decode(sess + "=" * (-len(sess) % 4))
                       .decode("utf-8", "replace"))
        at = (d.get("hub-ops") or {}).get("accessToken") or ""
        p = at.split(".")[1]
        pay = json.loads(base64.urlsafe_b64decode(
            p + "=" * (-len(p) % 4)).decode("utf-8", "replace"))
        return int(pay.get("exp") or 0) <= int(time.time())
    except Exception:
        return True


def trigger_session_refresh(target=None):
    """VPN laptop ko remote 'SESSION REFRESH' command bhejo."""
    tgt = target or PREFER_HOST
    try:
        return relay("send_command", timeout=60, command="SESSION REFRESH",
                     target=tgt)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def refresh_session(wait=150):
    """Session refresh trigger + naya config wait karo.

    Throttle: 90s ke andar ek hi refresh (har refresh 30-45s leta hai).
    """
    now = time.time()
    if now - (_REFRESH_LOCK.get("at") or 0) < 90:
        return live_config()
    _REFRESH_LOCK["at"] = now
    trigger_session_refresh()
    old = (_CFG["cfg"] or {}).get("session", "")
    deadline = time.time() + wait
    while time.time() < deadline:
        cfg = live_config(force=True)
        if cfg.get("session") and cfg.get("session") != old:
            return cfg
        time.sleep(4)
    return live_config(force=True)


def csrf_token(cfg=None):
    """Asili CSRF token (36 chars) - app page ke meta csrf-token se.

    Cache session ke saath bind hota hai. Pehle har config refresh par token
    dobara fetch hota tha (30-45s per "active" call) - ab wahi token reuse
    hota hai jab tak session same hai.
    """
    now = time.time()
    cfg = cfg or live_config()
    sess = cfg.get("session") or ""
    cached_ok = (_CFG["csrf"]
                 and now - _CFG.get("csrf_at", 0) < CSRF_TTL
                 and (not _CFG.get("csrf_session")
                      or _CFG["csrf_session"] == sess))
    if cached_ok:
        return _CFG["csrf"]
    # NOTE: config ka "csrf" 24-char csrfSecret hai - multi-track POST ke liye
    # page ka 36-char csrf-token chahiye (csrfSecret se 205 EBADCSRFTOKEN aata
    # hai). Isliye token page se hi lena padta hai (worker claim fast hone se
    # ye ab 2-3 second me aata hai).
    if not sess:
        return _CFG.get("csrf", "") or ""
    try:
        r = _proxy("GET", TMS_BASE + "/hub-ops/runsheet/list-runsheet/active",
                   headers=_headers(cfg), timeout=120)
        html = r.get("text") or ""
        m = (re.search(r'<meta[^>]+name=["\']csrf-token["\'][^>]+'
                        r'content=["\']?([^"\']+)["\']?', html, re.I)
             or re.search(r'<meta[^>]+content=["\']?([^"\']+)["\']?[^>]+'
                          r'name=["\']csrf-token["\']', html, re.I))
        if m:
            _CFG["csrf"] = m.group(1)
            _CFG["csrf_at"] = now
            _CFG["csrf_session"] = sess
            return _CFG["csrf"]
    except Exception:
        pass
    # fetch fail hua to purana token use karo (TMS 205 dega to reset hoga)
    return _CFG.get("csrf", "") or cfg.get("csrf", "") or ""


def _headers(cfg=None, csrf=None, content_type="application/json"):
    cfg = cfg or live_config()
    h = {
        "Cookie": ("session=%s; session.sig=%s; ab=%s; X-TERMINAL-ID=%s"
                   % (cfg.get("session", ""),
                      cfg.get("session_sig", ""),
                      cfg.get("ab_cookie", "prodcluster"),
                      cfg.get("terminal_id", TERMINAL_DEFAULT))),
        "csrf-token": csrf or cfg.get("csrf", ""),
        "Accept": "application/json, text/plain, */*",
        "X-TERMINAL-ID": cfg.get("terminal_id", TERMINAL_DEFAULT),
        "x_requested_by": "TRFrontEnd",
        "x_tenant_id": "TRANSPORT",
        "Origin": TMS_BASE,
        "Referer": TMS_BASE + "/hub-ops/tracking/shipments",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/140.0.0.0 Safari/537.36"),
    }
    if content_type:
        h["Content-Type"] = content_type
    return h


# ══ RELAY PROXY ═════════════════════════════════════════════════════════
def _proxy(method, url, headers=None, body=None, timeout=180, poll_sleep=None):
    """relay proxy_push + proxy_fetch.

    Push/Fetch SAARE relay URLs par hota hai (byethost + apna standby relay):
    VPN laptop jis relay se claim karta hai, request wahi honi chahiye -
    warna request PENDING me atak jayegi.
    """
    import uuid
    rid = uuid.uuid4().hex
    payload = {
        "key": secret(), "action": "proxy_push", "request_id": rid,
        "method": method.upper(), "url": url, "headers": headers or {},
        "body": base64.b64encode(body).decode() if body else "",
        "session_key": "", "follow": 0, "prefer_host": PREFER_HOST,
    }
    pushed = []
    try:
        for u, p in relay_client.post_all(payload, timeout=60, retries=2):
            if p.get("ok"):
                pushed.append(u)
    except Exception as e:
        return {"status_code": 0, "text": "",
                "error": "RELAY_FAIL: %s" % (type(e).__name__)}
    if not pushed:
        return {"status_code": 0, "text": "", "error": "PUSH_FAIL"}
    deadline = time.time() + timeout
    # Poll bahut tez karne se relay (free PHP hosting) saturate ho jata hai
    # - har poll ek extra request hai. Bulk pull me 1.5-2s rakhte hain
    # (worker 2s me claim karta hai).
    sleep = poll_sleep or POLL_SLEEP
    while time.time() < deadline:
        try:
            results = relay_client.post_all(
                {"key": secret(), "action": "proxy_fetch", "request_id": rid},
                timeout=45, retries=1)
        except Exception:
            results = []
        for u, r in results:
            if r.get("ok") and r.get("ready"):
                raw = base64.b64decode(r.get("body") or "") if r.get("body") else b""
                text = raw.decode("utf-8", "replace")
                code = int(r.get("status_code") or 0)
                # VPN OFF laptop claim kar lega -> 502 + connect error
                if code == 502 and _is_vpn_off(text):
                    return {"status_code": 502, "text": text, "error": "VPN_OFF"}
                return {"status_code": code, "text": text}
        # relay result polling - 2s granularity bahut slow thi
        time.sleep(sleep)
    try:
        relay_client.post_all(
            {"key": secret(), "action": "proxy_drop", "request_id": rid},
            timeout=20, retries=1)
    except Exception:
        pass
    return {"status_code": 0, "text": "", "error": "TIMEOUT"}


def _is_vpn_off(text):
    t = (text or "").lower()
    return ("connecttimeout" in t or t.startswith("err:") or
            "newconnectionerror" in t or "refused" in t or
            "connection aborted" in t)


def _json(resp):
    try:
        return json.loads(resp.get("text") or "")
    except Exception:
        return {}


def _api(method, path, body=None, timeout=240, retries=2, allow_refresh=True,
         poll_sleep=None):
    """Central TMS call - session/cookie/csrf manage + 401 pe auto refresh.

    allow_refresh=False -> 401/500 par session refresh mat karo (detail
    endpoint 500 deta hai jabki multi-track chalta hai - extra refresh
    har search me 30-45s extra leta tha).
    """
    url = TMS_BASE + path
    wait = min(int(timeout), PROXY_WAIT)
    last = {"status_code": 0, "text": "", "error": "NO_CALL"}
    for attempt in range(retries):
        cfg = live_config(force=(attempt > 0))
        csrf = csrf_token(cfg)
        hdrs = _headers(cfg, csrf)
        payload = json.dumps(body).encode() if body is not None else None
        last = _proxy(method, url, headers=hdrs, body=payload, timeout=wait,
                      poll_sleep=poll_sleep)
        _LAST_ERR.update({"code": last.get("status_code") or 0,
                          "text": (last.get("text") or "")[:300],
                          "error": last.get("error") or ""})
        if last.get("error") == "VPN_OFF":
            return last
        code = last.get("status_code")
        if code == 401:
            # stale session -> VPN laptop se refresh karwao
            if not allow_refresh:
                return last
            refresh_session()
            continue
        if code == 500 and attempt < retries - 1:
            # TMS expired session pe 500 bhi deta hai - ek baar refresh karo
            body_txt = (last.get("text") or "").lower()
            if (allow_refresh
                    and any(k in body_txt for k in ("session", "csrf", "token",
                                                    "expired", "unauthor", "null"))):
                refresh_session()
                continue
        if code == 205 and "csrf" in (last.get("text") or "").lower():
            _CFG["csrf"] = ""
            meta = csrf_token(cfg)
            if meta:
                hdrs = _headers(cfg, meta)
                last = _proxy(method, url, headers=hdrs, body=payload,
                              timeout=wait, poll_sleep=poll_sleep)
                _LAST_ERR.update({"code": last.get("status_code") or 0,
                                  "text": (last.get("text") or "")[:300],
                                  "error": last.get("error") or ""})
        # 401 ke alawa koi error ho to retry mat karo (time waste)
        if code in (200, 205, 404) or attempt >= retries - 1:
            return last
    return last


# ══ BULK / SINGLE SHIPMENT SEARCH ══════════════════════════════════════
def multi_track(ids, chunk=None, timeout=300, progress=None):
    """Bulk search. Returns dict of shipment_id -> record.

    chunk None -> max chunk (3000) - 1 call me poora batch.
    Fail ho to half-split karke retry.
    """
    ids = [i.strip() for i in ids if i and i.strip()]
    if not ids or not secret():
        return {}
    chunk = chunk or MAX_CHUNK
    out = {}
    _LAST_ERR.update({"code": 0, "text": "", "error": ""})

    def call(ch):
        r = _api("POST", "/hub-ops-routes-api/sal-proxy/v1/shipment/multi-track",
                 body=ch, timeout=timeout)
        d = _json(r)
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
        # auth/server error pe chunk split mat karo - ek hi chunk retry karo
        # (split karne se 2^n calls ho jaate hain aur time 4x ho jaata hai)
        code = _LAST_ERR.get("code") or 0
        if code in (401, 403, 205, 500) and depth == 0:
            ok2, d2 = call(ch)
            if ok2:
                for s in (d2.get("shipments") or []):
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

    chunks = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]
    if len(chunks) > 1:
        # chunks parallel - worker ek hi cycle me 15 request claim karta hai
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as ex:
            list(ex.map(go, chunks))
    else:
        for ch in chunks:
            go(ch)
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


# ══ BULK / SINGLE BAG SEARCH ════════════════════════════════════════════
def bag_multi_track(bag_ids, chunk=None, timeout=420, progress=None,
                    deadline=None, stats=None):
    """Bulk bag search. Returns {bag_tracking_id: record}.

    `deadline` (epoch seconds) ke baad naye chunks start nahi hote -
    nginx front proxy 60s par request maar deta hai, isliye time bache
    to jo data mil gaya wahi return hota hai (stats["chunks_skipped"]).
    """
    ids = [i.strip() for i in bag_ids if i and i.strip()]
    if not ids or not secret():
        return {}
    chunk = chunk or BAG_MAX_CHUNK
    out = {}
    _LAST_ERR.update({"code": 0, "text": "", "error": ""})

    def call(ch):
        r = _api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                 "loadservice/bag/multi-track",
                 body={"bag_tracking_ids": ch}, timeout=timeout)
        d = _json(r)
        return r.get("status_code") == 200, d

    def go(ch, depth=0):
        ok, d = call(ch)
        if ok:
            for grp in (d.get("results") or []):
                for b in (grp.get("data") or []):
                    bid = b.get("bag_tracking_id")
                    if bid:
                        out[bid] = b
            if progress:
                progress(len(out))
            return
        # auth/server error pe chunk split mat karo (2^n calls bante hain)
        code = _LAST_ERR.get("code") or 0
        if code in (401, 403, 205, 500) and depth == 0:
            ok2, d2 = call(ch)
            if ok2:
                for grp in (d2.get("results") or []):
                    for b in (grp.get("data") or []):
                        bid = b.get("bag_tracking_id")
                        if bid:
                            out[bid] = b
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

    chunks = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]

    def run(ch):
        """Chunk ko chalao - deadline cross ho chuka ho to skip kar do."""
        if deadline and time.time() >= deadline:
            return False
        go(ch)
        return True

    if len(chunks) > 1:
        # Chunks parallel - worker side bhi parallel execute karta hai, to
        # 6 chunks ek saath chal sakte hain (batch me 15 ki limit hai).
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(6, len(chunks))) as ex:
            results = list(ex.map(run, chunks))
    elif chunks:
        results = [run(chunks[0])]
    else:
        results = []
    if stats is not None:
        stats["chunks_total"] = len(chunks)
        stats["chunks_done"] = sum(1 for r in results if r)
        stats["chunks_skipped"] = sum(1 for r in results if not r)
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


# ══ SINGLE ITEM SEARCH ═════════════════════════════════════════════════
def _attrs_of(v):
    """attributes: [{name,value}] -> dict."""
    out = {}
    for a in ((v or {}).get("attributes") or []):
        if isinstance(a, dict) and a.get("name"):
            out[str(a["name"])] = a.get("value")
    return out


def _detail_raw(sid, timeout=300, circuit=True, poll_sleep=None):
    """Per-ID full detail (events, customer, hubs) - raw.

    Ye endpoint aksar 500 deta hai (multi-track chalta hai). Do fail ke baad
    use 5 min ke liye skip kar dete hain - warna har single search me 2 extra
    slow calls (30-45s each) lagte hain.

    `circuit=False` -> wo 5-min ka global skip nahi lagta (bulk pull me
    chahiye - wahan har ID apni retry paas me rakhti hai).
    """
    now = time.time()
    if circuit and now < (_DETAIL_STATE.get("broken_until") or 0):
        return {"_error": "detail endpoint temporarily unavailable"}
    _DETAIL_STATE["last_try"] = now
    r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/shipment/%s/track" % sid,
             timeout=timeout, allow_refresh=False, retries=1,
             poll_sleep=poll_sleep)
    if r.get("status_code") != 200:
        if circuit:
            _DETAIL_STATE["fail"] = (_DETAIL_STATE.get("fail") or 0) + 1
            if _DETAIL_STATE["fail"] >= 2:
                _DETAIL_STATE["broken_until"] = now + DETAIL_BROKEN_TTL
                _DETAIL_STATE["fail"] = 0
        return {"_error": "HTTP %s %s" % (r.get("status_code"),
                                          (r.get("text") or "")[:160])}
    _DETAIL_STATE["fail"] = 0
    d = _json(r)
    res = d.get("results")
    if isinstance(res, list) and res:
        return res[0] if isinstance(res[0], dict) else {}
    if isinstance(res, dict) and res:
        return res
    return {}


def merge_shipment(mt_s, dt):
    """multi-track record + per-ID detail -> ek complete record."""
    rec = dict(mt_s or {})
    if not dt or dt.get("_error"):
        rec["_detail_error"] = (dt or {}).get("_error")
        return rec
    rec.update({k: dt.get(k) for k in (
        "customer_info", "events", "event_current_status", "attributes",
        "hub_info", "source_hub_info", "assigned_hub_info", "seller_info",
        "receiver_info", "pickup_info", "eta_info", "number_of_attempts",
        "number_of_cd_attempts", "number_of_ncd_attempts",
        "is_rto_verification_completed", "is_tradein", "obd_details",
        "doorstep_payment_details", "fe_app_notes") if dt.get(k) is not None})
    a = _attrs_of(dt)
    if a.get("tier_type"):
        rec["tier_type"] = a["tier_type"]
    if a.get("customer_promise_date"):
        rec["customer_promise_date"] = a["customer_promise_date"]
    if dt.get("shipment_type") and not rec.get("type"):
        rec["type"] = dt["shipment_type"]
    if dt.get("total_price") is not None and rec.get("total_price") is None:
        rec["total_price"] = dt["total_price"]
    if dt.get("cod_amount") is not None:
        rec["cod_amount"] = dt["cod_amount"]
    hi = dt.get("hub_info") or {}
    if hi.get("hub_name") and not rec.get("current_hub"):
        rec["current_hub"] = hi["hub_name"]
    ai = dt.get("assigned_hub_info") or {}
    if ai.get("hub_name") and not rec.get("delivery_hub"):
        rec["delivery_hub"] = ai["hub_name"]
    ci = dt.get("customer_info") or {}
    if ci.get("pincode") and not rec.get("delivery_pincode"):
        rec["delivery_pincode"] = ci["pincode"]
    ecs = dt.get("event_current_status")
    if isinstance(ecs, list):
        ecs = (ecs[0] if ecs else {}) or {}
    if isinstance(ecs, dict):
        if ecs.get("event_date_time") and not rec.get("latest_update_time"):
            rec["latest_update_time"] = ecs["event_date_time"]
        if not rec.get("status") and ecs.get("status"):
            rec["status"] = ecs["status"]
    bi = dt.get("bag_info") or {}
    if bi.get("tracking_id") and not rec.get("bag_id"):
        rec["bag_id"] = bi["tracking_id"]
    if bi.get("bag_status") and not rec.get("bag_status"):
        rec["bag_status"] = bi["bag_status"]
    return rec


def track_one(shipment_id, timeout=300, with_detail=True):
    """SINGLE tracking ID - complete record.

    2 calls (parallel): multi-track (status/items/hubs) + per-ID track
    (customer/events/timeline).  Merge karke ek record return hota hai.
    """
    sid = str(shipment_id or "").strip()
    if not sid or not secret():
        return {}
    from concurrent.futures import ThreadPoolExecutor
    mts = {}
    dt = {}
    skip_detail = time.time() < (_DETAIL_STATE.get("broken_until") or 0)
    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(multi_track, [sid], None, timeout, None)
            f2 = (ex.submit(_detail_raw, sid, timeout)
                  if (with_detail and not skip_detail) else None)
            mts = f1.result() or {}
            dt = f2.result() if f2 is not None else {}
    except Exception as e:
        return {"_error": "%s: %s" % (type(e).__name__, e)}
    if not mts and not dt:
        return {}
    rec = merge_shipment(mts.get(sid) or {}, dt)
    if not rec:
        return {}
    rec.setdefault("shipment_id", sid)
    return rec


def track_many(ids, workers=None, timeout=300, progress=None, deadline=None):
    """BULK single search - full customer record for every tracking ID.

    1 multi-track call (status/items/hubs for all IDs) + per-ID detail call
    (customer name/address/events) in parallel. Yahi "single search" hai -
    bas ek request me, background job ke andar.
    """
    ids = [i.strip() for i in ids if i and i.strip()]
    if not ids or not secret():
        return {}
    n = workers or int(os.environ.get("EKART_DETAIL_WORKERS", "6"))
    n = max(1, min(n, len(ids)))
    mts = multi_track(ids, timeout=timeout)
    if progress:
        progress(0, len(ids), "status fetched")

    def one(sid):
        if deadline and time.time() >= deadline:
            return sid, {"_error": "skipped - time limit"}
        try:
            dt = _detail_raw(sid, timeout=timeout)
        except Exception as e:
            dt = {"_error": "%s: %s" % (type(e).__name__, e)}
        return sid, dt

    out = {}
    done = 0
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=n) as ex:
        for sid, dt in ex.map(one, ids):
            rec = merge_shipment(mts.get(sid) or {}, dt)
            if rec:
                rec.setdefault("shipment_id", sid)
                out[sid] = rec
            done += 1
            if progress:
                progress(done, len(ids), sid)
    return out


def bag_one(bag_id, timeout=300):
    """SINGLE bag ID - bag detail + shipment list.

    Bulk endpoint (loadservice/bag/multi-track) hi use hota hai - 1 ID ke
    liye bhi wahi rich shape deta hai (hub names + shipment ids).
    """
    bid = str(bag_id or "").strip()
    if not bid or not secret():
        return {}
    recs = bag_multi_track([bid], chunk=1, timeout=timeout)
    b = recs.get(bid)
    if b:
        return b
    r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/load-service/bag/%s" % bid,
             timeout=timeout)
    if r.get("status_code") != 200:
        return {"_error": "HTTP %s %s" % (r.get("status_code"),
                                          (r.get("text") or "")[:160])}
    d = _json(r)
    res = d.get("results")
    if isinstance(res, list) and res:
        res = res[0]
    if isinstance(res, dict) and res:
        res = dict(res)
        sids = res.get("shipments") or []
        res.setdefault("shipment_ids", sids)
        res.setdefault("bag_status", res.get("status"))
        res.setdefault("shipment_count", len(sids))
        return res
    return {}


def bridge_one(shipment_id, phone="", timeout=180):
    """Bridge number + PIN (single shipment ke liye).

    1) GET /v1/get-bridge-details/{id}?number={phone}  -> {bridge_number, pin}
    2) fallback GET /v1/shipment/{id}/bridge-number
    """
    sid = str(shipment_id or "").strip()
    if not sid or not secret():
        return {"bridge": "", "pin": "", "source": ""}
    ph = str(phone or "").strip()
    out = {"bridge": "", "pin": "", "source": ""}
    if ph:
        r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/get-bridge-details/"
                 "%s?number=%s" % (sid, ph), timeout=timeout)
        d = _json(r)
        res = d.get("results")
        if isinstance(res, list) and res and isinstance(res[0], dict):
            out["bridge"] = (res[0].get("bridge_number")
                             or res[0].get("bridge") or "")
            out["pin"] = res[0].get("pin") or ""
            out["source"] = "get-bridge-details"
        elif isinstance(res, dict) and res:
            out["bridge"] = (res.get("bridge_number") or res.get("bridge") or "")
            out["pin"] = res.get("pin") or ""
            out["source"] = "get-bridge-details"
    if not out["bridge"]:
        r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/"
                 "shipment/%s/bridge-number" % sid, timeout=timeout)
        d = _json(r)
        v = (d.get("bridge_number") or d.get("bridge")
             or d.get("phone_number") or "")
        res = d.get("results")
        if not v and isinstance(res, list) and res and isinstance(res[0], dict):
            v = (res[0].get("bridge_number") or res[0].get("bridge")
                 or res[0].get("phone_number") or "")
        if v:
            out["bridge"] = v
            out["source"] = "shipment/bridge-number"
    out["shipment_id"] = sid
    out["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return out


def bridge_many(shipment_ids, phone="", timeout=180, progress=None,
                workers=None, deadline=None, stats=None):
    """Multiple bridge numbers (parallel - 6 at a time, server safe).

    Worker side bhi parallel proxy execution karta hai (EKART_PROXY_WORKERS),
    isliye yahan zyada concurrency = proportionally fast bulk bridge.

    `deadline` (epoch seconds) ke baad naye bridge calls start nahi hote -
    nginx front proxy 60s par request maar deta hai.
    """
    out = {}
    ids = [i.strip() for i in shipment_ids if i and i.strip()]
    if not ids:
        return out
    n = workers or int(os.environ.get("EKART_BRIDGE_WORKERS", "6"))
    n = max(1, min(n, len(ids)))
    from concurrent.futures import ThreadPoolExecutor, as_completed
    done = 0
    skipped = 0
    with ThreadPoolExecutor(max_workers=n) as ex:
        # Wave by wave - har wave se pehle deadline check, taaki time
        # bache to naye bridge calls start na hon.
        for i in range(0, len(ids), n):
            if deadline and time.time() >= deadline:
                skipped = len(ids) - i
                break
            wave = ids[i:i + n]
            futs = {ex.submit(bridge_one, sid, phone, timeout): sid
                    for sid in wave}
            for f in as_completed(futs):
                sid = futs[f]
                try:
                    out[sid] = f.result()
                except Exception as e:
                    out[sid] = {"bridge": "", "pin": "", "shipment_id": sid,
                                "error": "%s: %s" % (type(e).__name__, e)}
                done += 1
                if progress:
                    progress(done, len(ids), sid)
    if stats is not None:
        stats["bridge_total"] = len(ids)
        stats["bridge_done"] = done
        stats["bridge_skipped"] = skipped
    return out


def client_status(timeout=25):
    try:
        d = relay("client_status", timeout=timeout)
        devs = d.get("devices") or []
        return {"ok": bool(d.get("ok")), "devices": [
            {"host": v.get("host"), "vpn": v.get("vpn"), "last_seen": v.get("last_seen")}
            for v in devs]}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def relay_health(timeout=12):
    """Relay health - SAARI relay URLs ka status (kabhi hang nahi).

    Circuit breaker respect hota hai: jo relay abhi mar gaya hai use
    dobara probe nahi karte (warna har page load 5-12s lagta). Uska
    status cache se report hota hai - 120s baad wapas probe hota hai.
    """
    t0 = time.time()
    states = {s["url"]: s for s in relay_client.relay_states()}
    try:
        res = relay_client.post_all({"key": secret(), "action": "client_status"},
                                     timeout=timeout, retries=2, probe=False)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                "relays": [], "secs": round(time.time() - t0, 1)}
    out = []
    for i, (u, r) in enumerate(res):
        r = r or {}
        devs = r.get("devices") or []
        st = states.get(u) or {}
        err = r.get("_error") or r.get("error") or ""
        if st.get("dead") and not err:
            err = ("unreachable (last checked %.0fs ago)"
                   % (st.get("dead_for") or 0))
        out.append({
            "url": u,
            "host": st.get("host") or relay_client._host(u),
            "role": st.get("role") or ("primary" if i == 0 else "standby"),
            "ok": bool(r.get("ok")) and not r.get("_error"),
            "error": err,
            "devices": [{"host": v.get("host"), "vpn": v.get("vpn"),
                         "last_seen": v.get("last_seen"),
                         "version": v.get("version")}
                        for v in devs],
            "counts": r.get("counts") or [],
        })
    live = [r for r in out if r["ok"]]
    return {"ok": bool(live), "relays": out,
            "active": live[0]["url"] if live else "",
            "dead": relay_client.dead_hosts(),
            "secs": round(time.time() - t0, 1)}


def vpn_canary(timeout=10):
    """Chhota LIVE test - kya VPN tunnel sach me UP hai?

    Heartbeat note ("VPN OFF ...") kabhi kabhi stale ya galat hota hai -
    Accops ka track endpoint slow hone par monitor bhi "VPN OFF" bol
    deta tha jabki tunnel UP tha. Isliye relay se ek chhota request
    push karke dekhte hain: koi bhi HTTP response (200/401/404/500)
    matlab tunnel UP hai, 502/timeout matlab tunnel DOWN.
    """
    url = TMS_BASE + "/favicon.ico"
    t0 = time.time()
    try:
        r = _proxy("GET", url, headers={"User-Agent": "Mozilla/5.0"},
                   timeout=timeout, poll_sleep=1.0)
    except Exception as e:
        return {"ok": False, "code": 0,
                "error": "%s: %s" % (type(e).__name__, e),
                "secs": round(time.time() - t0, 1)}
    code = int(r.get("status_code") or 0)
    if code > 0:
        return {"ok": True, "code": code,
                "secs": round(time.time() - t0, 1)}
    return {"ok": False, "code": 0, "error": r.get("error") or "",
            "secs": round(time.time() - t0, 1)}


def _device_age_min(last_seen):
    """Heartbeat ki age (minute) - UTC parse karke."""
    try:
        import calendar
        ls = str(last_seen or "")
        t = time.strptime(ls[:19], "%Y-%m-%d %H:%M:%S")
        # last_seen UTC me hota hai - calendar.timegm use karo
        # (time.mktime local time maanta hai -> age galat nikalta hai)
        return round((time.time() - calendar.timegm(t)) / 60.0, 1)
    except Exception:
        return None


def worker_online(timeout=25, target=None, stale_minutes=10):
    """VPN laptop worker abhi ONLINE hai? (relay heartbeat se, LIVE)

    Bulk jobs (import / pull / contact fill) ke liye - agar worker offline
    hai to relay pe request pile up hoti hai aur har ID 4 minute wait
    karke fail hota hai. Isliye job ruk jaata hai aur user ko message
    dikhata hai.

    ⚠️ Ye canary NAHI chalata (canary ko worker chahiye hi) - sirf
    heartbeat age + VPN note dekhta hai.
    """
    tgt = (target or PREFER_HOST).lower()
    try:
        st = client_status(timeout=timeout)
    except Exception as e:
        return {"ok": True, "host": tgt, "reason": "", "unknown": True,
                "error": "%s: %s" % (type(e).__name__, e)}
    devs = st.get("devices") or []
    if not devs:
        # device list nahi mili - block mat karo (relay version mismatch)
        return {"ok": True, "host": tgt, "reason": "", "unknown": True}
    for d in devs:
        if str(d.get("host") or "").lower() != tgt:
            continue
        vpn = str(d.get("vpn") or "")
        age = _device_age_min(d.get("last_seen"))
        low = vpn.lower()
        if "vpn off" in low:
            return {"ok": False, "host": d.get("host"), "vpn": vpn,
                    "age_min": age,
                    "reason": "%s reports the VPN is OFF" % d.get("host")}
        if age is not None and age > stale_minutes:
            return {"ok": False, "host": d.get("host"), "vpn": vpn,
                    "age_min": age,
                    "reason": ("%s has not sent a heartbeat for %.0f minutes"
                               % (d.get("host"), age))}
        return {"ok": True, "host": d.get("host"), "vpn": vpn, "age_min": age,
                "reason": ""}
    return {"ok": True, "host": tgt, "reason": "", "unknown": True}


def vpn_ready(target=None, stale_minutes=12):
    """VPN laptop ka live status - search se pehle check (2-3 second).

    VPN OFF hua to TMS tak request pahunchegi hi nahi (relay pe job
    pending reh jata hai) - isliye pehle hi rok dete hain.

    ⚠️ Heartbeat note akela bharosa nahi - note "VPN OFF" bole to ek
    live canary chalti hai (8-10s). Canary pass = tunnel UP.
    """
    tgt = (target or PREFER_HOST).lower()
    st = client_status()
    devs = st.get("devices") or []
    for d in devs:
        if str(d.get("host") or "").lower() != tgt:
            continue
        vpn = str(d.get("vpn") or "")
        age_min = _device_age_min(d.get("last_seen"))
        low = vpn.lower()
        off = "vpn off" in low
        # worker "VPN ON (server HTTP 500)" bolta hai matlab tunnel UP hai,
        # error TMS server-side hai (expired session) - search block nahi hona
        # chahiye, warna SESSION REFRESH auto-repair path hi nahi chalega.
        degraded = ("vpn on" in low and "http 5" in low) or \
                   ("vpn on" in low and "error" in low)
        ok = (not off)
        reason = ""
        if off:
            # NOTE stale ho sakta hai - asli test karo (canary)
            cn = vpn_canary(timeout=9)
            if cn.get("ok"):
                return {"ok": True, "host": d.get("host"), "vpn": vpn,
                        "last_seen": d.get("last_seen"), "age_min": age_min,
                        "degraded": True,
                        "reason": "VPN note was stale - live check passed "
                                  "(HTTP %s)" % cn.get("code"),
                        "canary": cn}
            reason = vpn or "VPN OFF"
        elif degraded:
            reason = vpn or "worker degraded"
        elif age_min is not None and age_min > stale_minutes:
            ok = False
            reason = "worker %s min se stale" % age_min
        return {"ok": ok, "host": d.get("host"), "vpn": vpn,
                "last_seen": d.get("last_seen"), "age_min": age_min,
                "degraded": degraded, "reason": reason}
    # device list me nahi mila -> assume ok (worker abhi connect ho raha ho)
    return {"ok": True, "host": PREFER_HOST, "vpn": "", "last_seen": None,
            "age_min": None, "reason": ""}
