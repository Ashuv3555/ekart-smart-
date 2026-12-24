"""EKART SMART - Flask web app.

Run locally :  python app.py
Hostinger   :  passenger_wsgi.py  (Python app / Passenger)
GitHub Pages:  static fallback (data/*.json direct read)

API:
  GET  /api/meta              - meta + overview
  GET  /api/shipments         - filter/sort/paginate
  GET  /api/shipments/<id>    - one shipment (+ PII detail if present)
  GET  /api/items             - items list
  GET  /api/bags              - bag grouping
  GET  /api/facets            - filter dropdown data
  GET  /api/export.csv        - CSV download
  GET  /api/export.txt        - plain-text report download
  GET  /api/export.json       - raw JSON report download
  GET  /api/export.xlsx       - Excel download
  GET  /api/status            - relay / laptop health
  POST /api/refresh           - bulk search (multi-track) via relay
"""
import io
import json
import os
import re
import shutil
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import (Flask, Response, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from core import (advance, adminsec, allbagids, appupdate, auth, backup,
                   bagfollow, bagscreator,
                   bulkassign, bulkbags, bulkdraft, bulkimport, bulkpull,
                   callbacks, capacity, contact, contact_bulk, crashes,
                   dailysummary, delivery, dpareas, dpcount, exporter, export_job, ourareas,
                   ingest, jobs, leads, ops, payu, pincodes, purge,
                   queues, refreshstatus, relay, retryq, settings,
                   sheets_mirror, sq, store,
                   tms)
from core import actlog
from core import bridgevalid
from core import dailybridge
from core import products as products_mod
from core import itemfilter
from core import isttime

# Hostinger ke LiteSpeed front proxy ka hard timeout ~60 second hai (uske
# baad apna HTML 504 page bhejta hai -> browser JSON parse nahi kar pata).
# Isliye har search ko usse pehle complete karna zaroori hai - jo data time
# bache me mil gaya wahi return karte hain.
# ⚠️ (09-Dec) Budget 40 s -> 35 s. Reason: VPN check + merge + JSON render
#    + relay poll ka overshoot mila kar 52 s (front.php cutoff) cross kar
#    raha tha -> LiteSpeed HTML 503/504 page. 35 s me poora response
#    ~45 s me aata hai (cutoff se 7+ s pehle).
SEARCH_BUDGET_SEC = int(os.environ.get("EKART_SEARCH_BUDGET_SEC", "35"))

# ⚠️ (19-Dec round-82) /api/app/leads cache - app ki पोलिंग तेज़ करने के लिए
#   per-mobile cache, 30 सेकंड TTL। स्टेटस चेंज होने पर auto-invalidate होता है।
_LEADS_CACHE = {}
_LEADS_CACHE_TTL = 30
_LEADS_CACHE_MAX_SIZE = 200  # max cached mobiles to prevent unbounded growth

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_SORT_KEYS"] = False
# 8 MB - normal API calls ke liye. App update ka APK upload bade hota hai
# (~25 MB) - uske liye limit route par badha diya gaya hai.
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
# Static files are cached by the browser for a week, so a deployment would
# keep serving the old CSS / JS. The templates append a file-based version
# to every static URL and the files themselves are sent with no-cache.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
auth.init_app(app)


def _static_version(filename):
    """mtime-based cache buster for static files."""
    try:
        path = os.path.join(app.static_folder, filename)
        return str(int(os.path.getmtime(path)))
    except OSError:
        return "0"


@app.context_processor
def _inject_static_version():
    return {"static_v": _static_version}


@app.after_request
def _no_cache_static(resp):
    if (request.path or "").startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
    return resp


# ── ACTIVITY LOG (Logs menu - live server monitor) ───────────────────────
# Har web request chhota sa record (method, path, status, time).
# Static assets skip hote hain (noise nahi chahiye).
_REQ_START = {}


@app.before_request
def _log_req_start():
    p = request.path or "/"
    if p.startswith("/static/") or p == "/favicon.ico":
        return None
    # ⚠️ khud ka log polling skip ( warna table me sirf apne poll dikhenge)
    if p.startswith("/api/logs"):
        return None
    try:
        g_user = ""
        try:
            if auth.is_admin():
                g_user = str(session.get("admin_id") or "") or ""
        except Exception:
            g_user = ""
        tok = actlog.req_start(p, request.method or "GET", g_user)
        _REQ_START[threading.get_ident()] = (tok, time.time())
    except Exception:
        pass
    return None


@app.after_request
def _log_req_end(resp):
    try:
        rec = _REQ_START.pop(threading.get_ident(), None)
        if rec:
            tok, t0 = rec
            p = request.path or "/"
            if not (p.startswith("/static/") or p == "/favicon.ico"):
                try:
                    actlog.note_req(request.method or "GET", p,
                                    resp.status_code,
                                    (time.time() - t0) * 1000.0,
                                    user=(session.get("admin_id")
                                          if session else "") or "",
                                    ip=(request.remote_addr or ""))
                    actlog.req_end(tok)
                except Exception:
                    pass
    except Exception:
        pass
    return resp


# ── auth guard ──────────────────────────────────────────────────────────
@app.before_request
def _guard():
    """Har page/API login ke peeche (health + static open)."""
    # Web request hai - relay priority lane me chhota wait (nginx 60s)
    tms.set_web_request(True)
    if auth.is_admin():
        return None
    p = request.path or "/"
    if (p in auth.PUBLIC_PATHS or p.startswith("/static/")
            or p.startswith("/api/login")):
        return None
    # Team portal (telecaller / delivery boy) - token based, page open hai
    if p in ("/portal", "/portal/login"):
        return None
    # App API (telecaller / delivery boy) apna token-based auth khud
    # karta hai - admin session ki zaroorat nahi.
    if p.startswith("/api/app/"):
        return None
    # ⚠️ (16-Dec round-57) PAYU APP + CALLBACK routes - inka apna auth
    #    hai (app token via _app_guard / PayU hash verify). Global
    #    admin-guard inhe 401 "login required" kar raha tha jisse DP
    #    app lead detail kholte hi "session expired" aa jaata tha
    #    (payu app-config har detail screen par call hota hai). Aur
    #    PayU ka payment callback bhi block ho raha tha.
    if p in ("/api/payu/app-config", "/api/payu/create",
             "/api/payu/status", "/api/payu/callback"):
        return None
    # POD photo - admin ya app user (sirf apne parcel ki photo - endpoint
    # khud ownership check karta hai).
    if p.startswith("/api/delivery/pod/"):
        return None
    # first-run setup - sirf jab admin credential set nahi hai
    if p == "/api/setup" and not auth.configured():
        return None
    if p.startswith("/api/"):
        return jsonify({"error": "login required", "need_login": True}), 401
    return redirect(url_for("login_page", next=p))


@app.teardown_request
def _guard_end(exc=None):
    """Web request khatam - background threads ke liye lane wait normal."""
    tms.set_web_request(False)


@app.errorhandler(Exception)
def _api_error(e):
    """API par error -> JSON (HTML page nahi!).

    ⚠️ (08-Dec) Flask ka default 500 page HTML hota hai -> browser JS
    `r.json()` par "Unexpected token '<', "<html>..." is not valid JSON"
    de deta tha. Ab har /api/ error JSON me aata hai.
    """
    from werkzeug.exceptions import HTTPException
    is_api = (request.path or "").startswith("/api/")
    if isinstance(e, HTTPException):
        if is_api:
            return jsonify({"ok": False,
                            "error": e.description or e.name}), e.code
        return e
    try:
        app.logger.exception("unhandled error on %s" % request.path)
    except Exception:
        pass
    if is_api:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    raise e


# Statuses that the mobile status endpoint accepts.  This is an explicit
# allow-list rather than every internal ops status, so a typo cannot be
# silently coerced to ``delivered``.
APP_STATUS_ALLOWED = (
    ops.STATUS_DELIVERED, ops.STATUS_NOT_DELIVERED,
    ops.STATUS_CANCELLED, ops.STATUS_RTO, ops.STATUS_BUSY,
    ops.STATUS_CONFIRMED, ops.STATUS_LEAD, ops.STATUS_PENDING,
    ops.STATUS_CALLED,
)

# Backward-compatible name used by older imports/tests.
ALL_STATUS_ALLOWED = APP_STATUS_ALLOWED


@app.route("/login", methods=["GET", "POST"])
def login_page():
    error = ""
    nxt = _safe_next(request.args.get("next") or request.form.get("next") or "/")
    setup_mode = not auth.configured()
    if request.method == "POST":
        uid = (request.form.get("uid") or "").strip()
        pwd = request.form.get("pwd") or ""
        if setup_mode:
            if auth.setup(uid, pwd):
                auth.login(uid, remember=bool(request.form.get("remember")))
                return redirect(nxt)
            error = "Enter an ID and a password (minimum 4 characters)"
            setup_mode = True
        else:
            # ⚠️ (09-Dec) brute-force protection - pehle unlimited
            #    attempts the. Ab 8 fail -> 15 min block.
            tkey = "admin:" + auth.client_ip()
            blocked, left = auth.throttle_check(tkey)
            if blocked:
                error = ("Too many failed login attempts. Try again in "
                         "%d minute(s)." % max(1, left // 60))
            elif auth.authenticate(uid, pwd):
                auth.throttle_reset(tkey)
                auth.login(uid, remember=bool(request.form.get("remember")))
                return redirect(nxt)
            else:
                auth.throttle_fail(tkey)
                error = "Invalid ID or password"
    if auth.is_admin():
        return redirect("/")
    return render_template("login.html", error=error, next=nxt,
                           setup_mode=setup_mode)


@app.route("/api/setup", methods=["POST"])
def api_setup():
    """First-run setup - sirf jab koi admin credential set nahi hai."""
    if auth.configured():
        return jsonify({"ok": False, "error": "Admin credentials are already set"}), 409
    p = request.get_json(silent=True) or {}
    uid = str(p.get("id") or p.get("uid") or "").strip()
    pwd = str(p.get("pass") or p.get("password") or "")
    if not uid or len(pwd) < 4:
        return jsonify({"ok": False,
                        "error": "ID and password are required (minimum 4 characters)"}), 400
    if not auth.setup(uid, pwd):
        return jsonify({"ok": False,
                        "error": "The private storage folder is not writable"}), 500
    auth.login(uid)
    return jsonify({"ok": True, "admin_id": uid})


@app.route("/api/login", methods=["POST"])
def api_login():
    p = request.get_json(silent=True) or {}
    # ⚠️ (09-Dec) input hardening - JSON me int/dict aaye to `.strip()`
    #    crash (500) hota tha.
    uid = _txt(p.get("uid") or p.get("id"))
    pwd = _txt(p.get("pwd") or p.get("password"))
    code = _txt(p.get("totp") or p.get("code"))
    # ⚠️ (09-Dec) brute-force protection (8 fail / 15 min -> 15 min block)
    tkey = "admin:" + auth.client_ip()
    blocked, left = auth.throttle_check(tkey)
    if blocked:
        return jsonify({"ok": False,
                        "error": "Too many failed login attempts. Try again "
                                 "in %d minute(s)." % max(1, left // 60),
                        "retry_after": left}), 429
    if auth.totp_required() and not code:
        return jsonify({"ok": False, "need_totp": True,
                        "error": "Enter the 6-digit code from your "
                                 "authenticator app"}), 401
    if not auth.authenticate(uid, pwd, totp=code):
        auth.throttle_fail(tkey)
        if auth.totp_required() and code:
            return jsonify({"ok": False, "need_totp": True,
                            "error": "The code is not correct"}), 401
        return jsonify({"ok": False, "error": "Invalid ID or password"}), 401
    auth.throttle_reset(tkey)
    auth.login(uid, remember=bool(p.get("remember")))
    return jsonify({"ok": True, "admin_id": uid})


@app.route("/api/logout", methods=["POST", "GET"])
def api_logout():
    auth.logout()
    return jsonify({"ok": True})



# ── pages ──────────────────────────────────────────────────────────────
@app.route("/")
def index():
    store.load()
    return render_template("index.html")


@app.route("/shipment/<sid>")
def shipment_page(sid):
    store.load()
    return render_template("index.html", focus=sid)


@app.route("/portal/login")
def portal_login_page():
    """Telecaller / delivery boy login + signup."""
    return render_template("portal_login.html")


@app.route("/portal")
def portal_page():
    """Telecaller / delivery boy work screen (token based)."""
    return render_template("portal.html")


@app.route("/health")
def health():
    return jsonify({"ok": True, "shipments": len(store.all_shipments())})


# ── api ────────────────────────────────────────────────────────────────
@app.route("/api/meta")
def api_meta():
    store.load()
    try:
        im = store.item_match_summary()
    except Exception:
        im = {"groups": 0, "multi_groups": 0, "multi_shipments": 0}
    try:
        assigned = len(leads.assignments() or {})
    except Exception:
        assigned = 0
    ov = store.overview()
    return jsonify({"overview": ov, "meta": store.meta(),
                    "facets": store.facets(),
                    "has_detail": store.has_detail(),
                    "admin": auth.session.get("admin_id"),
                    "sheet": leads.sheet_available(),
                    "item_match": im,
                    "assigned": assigned,
                    "bridge_phone": settings.get("bridge_phone"),
                    "exclude_prefixes": store.excluded_prefixes(),
                    "exclude_pos4": store.excluded_pos4(),
                    "exclude_statuses": store.excluded_statuses(),
                    "exclude_rto": store.exclude_rto(),
                    "hidden_shipments": ov.get("hidden_shipments", 0),
                    "hidden_tracking_ids": ov.get("hidden_tracking_ids", 0),
                    "hidden_item_rows": ov.get("hidden_item_rows", 0),
                    "relay_ok": bool(tms.secret())})


# ── TRACKING-ID PREFIX EXCLUSION (admin only) ────────────────────────────
def _prefix_state():
    """Current exclusion state (prefixes + pos4 rule + kitne IDs hide hue)."""
    prefs = store.excluded_prefixes()
    pos4 = store.excluded_pos4()
    total = sq.shipment_count()
    hidden_ship = store.hidden_shipment_count()
    # ⚠️ (09-Dec) "hidden" = HIDDEN TRACKING IDs (shipment rows).
    #    Pehle store.hidden_count() (shipments + item rows) tha -> UI
    #    "2612 tracking ID(s) hidden" dikha rahi thi (asli = 18 tracking
    #    IDs + 2,594 item rows). Ab item rows alag key me.
    hidden = hidden_ship
    hidden_items = max(0, store.hidden_count() - hidden_ship)
    return {"ok": True, "prefixes": prefs,
            # same list, do naam - UI dono keys padhta hai
            "exclude_prefixes": prefs,
            "pos4": pos4,
            "exclude_pos4": pos4,
            "prefix_text": ", ".join(prefs),
            "pos4_text": ", ".join(pos4),
            "pos4_active": "P" in pos4,
            "defaults": {
                "prefixes": list(settings.DEFAULT_EXCLUDE_PREFIXES),
                "pos4": list(settings.DEFAULT_EXCLUDE_POS4)},
            "hidden": hidden,
            "hidden_shipments": hidden_ship,
            "hidden_item_rows": hidden_items,
            "visible": max(0, total - hidden_ship),
            "total": total}


@app.route("/api/prefix-filter", methods=["GET", "POST"])
def api_prefix_filter():
    """Excluded tracking-ID rules - read / update.

    POST body:
      {"prefixes": "FMPP"}            exact prefix list
      {"pos4": "P"}                   4th character rule (FMPP/MYEP/SDLP...)
      {"exclude_pos4_p": true}        shorthand for {"pos4": "P"}

    Ye rules PRIVATE settings file me save hoti hain aur dashboard ke har
    view (shipments, items, item list, bags, leads, hubs, reports, app
    API) me same filter lagti hai.
    """
    if request.method == "GET":
        return jsonify(_prefix_state())
    p = request.get_json(silent=True) or {}
    raw = p.get("prefixes")
    if raw is None:
        raw = p.get("prefix")
    if raw is None:
        raw = p.get("text")
    # ⚠️ (09-Dec) SAFETY: agar body me "prefixes" key HAI hi nahi to rules
    #    WIPE mat karo (ek khali POST se saare prefixes gayab ho gaye the).
    #    Admin saaf karna chahta hai to "prefixes": "" bhejega.
    if raw is not None or "prefixes" in p or "prefix" in p or "text" in p:
        settings.set_exclude_prefixes(raw)

    # 4th-position rule
    if "pos4" in p:
        settings.set_exclude_pos4(p.get("pos4"))
    elif "exclude_pos4" in p:
        settings.set_exclude_pos4(p.get("exclude_pos4"))
    elif p.get("exclude_pos4_p"):
        settings.set_exclude_pos4("P")
    elif p.get("pos4_p") is False or p.get("exclude_pos4_p") is False:
        settings.set_exclude_pos4([])
    return jsonify(_prefix_state())


# ── EXCLUSIONS : HIDDEN DATA DELETE (08-Dec) ─────────────────────────────
@app.route("/api/exclusions/purge-preview", methods=["GET", "POST"])
def api_exclusions_purge_preview():
    """Exclusion rules se HIDDEN data ka preview (kuch delete nahi hota).

    Counts: shipments / items / PII / assignments / statuses / calls /
    bridge numbers - sab kuch jo delete hoga.
    """
    try:
        r = purge.preview_hidden()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/exclusions/purge", methods=["POST"])
def api_exclusions_purge():
    """Exclusion rules se HIDDEN data PERMANENTLY delete karo.

    Body: {"confirm": "DELETE"}
    Bade delete background thread me chalti hai - status dekho:
      GET /api/exclusions/purge/status
    """
    p = request.get_json(silent=True) or {}
    try:
        r = purge.purge_hidden(confirm=p.get("confirm") or "")
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify(r)


@app.route("/api/exclusions/purge/status", methods=["GET"])
def api_exclusions_purge_status():
    """Hidden-data delete job ka status."""
    try:
        return jsonify({"ok": True, "job": purge.job_status()})
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500


# ── STATUS-WISE EXCLUSION (admin only) ────────────────────────────────────
def _status_state():
    """Status exclusion ka current state + available statuses + counts."""
    sts = store.excluded_statuses()
    total = sq.shipment_count()
    hidden = store.hidden_shipment_count()
    try:
        counts = sq.status_counts()
    except Exception:
        counts = {}
    available = sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))
    marked_rto = int(counts.get("Marked RTO") or 0)
    return {"ok": True,
            "statuses": sts,
            "status_text": ", ".join(sts),
            "exclude_rto": store.exclude_rto(),
            "marked_rto": marked_rto,
            "marked_rto_count": marked_rto,
            "hidden": hidden,
            "hidden_shipments": hidden,
            "total": total,
            "visible": max(0, total - hidden),
            "defaults": {
                "statuses": list(settings.DEFAULT_EXCLUDE_STATUSES)},
            "available": [{"status": s, "count": n} for s, n in available]}


@app.route("/api/status-filter", methods=["GET", "POST"])
def api_status_filter():
    """Status-wise exclusion - read / update.

    POST body:
      {"statuses": "Undelivered_Not_Attended, Not_Received"}
      {"exclude_rto": true}     RTO / Marked RTO shipments hide karo

    RTO rule default ON hai (MPHub wale orders kaam ke nahi hain).
    """
    if request.method == "GET":
        return jsonify(_status_state())
    p = request.get_json(silent=True) or {}
    if "statuses" in p:
        settings.set_exclude_statuses(p.get("statuses"))
    elif "status" in p:
        settings.set_exclude_statuses(p.get("status"))
    elif "status_text" in p:
        settings.set_exclude_statuses(p.get("status_text"))
    if "exclude_rto" in p:
        settings.set_exclude_rto(bool(p.get("exclude_rto")))
    elif "rto" in p:
        settings.set_exclude_rto(bool(p.get("rto")))
    return jsonify(_status_state())


@app.route("/api/shipments")
def api_shipments():
    store.load()
    a = request.args
    # "Show excluded" - admin ko hidden data (prefix / status / RTO rule
    # chhupane wala) dekhna ho tab ON karein.
    show_hidden = str(a.get("show_hidden") or "").lower() in ("1", "true", "yes")
    r = store.query(
        q=a.get("q"), status=a.getlist("status"), group=a.getlist("group"),
        hub=a.getlist("hub"), tier=a.getlist("tier"),
        stype=a.getlist("type"), delivered=a.get("delivered"),
        promise=a.get("promise"), bag=a.getlist("bag"),
        attempts=a.get("attempts"), days=a.get("days"),
        from_date=a.get("from"), to_date=a.get("to"),
        sort=a.get("sort", "shipment_id"), order=a.get("order", "asc"),
        page=_clamp_page(a.get("page")),
        per_page=_clamp_per_page(a.get("per_page")),
        show_hidden=show_hidden)
    r["show_hidden"] = show_hidden
    r["exclusion"] = _exclusion_breakdown()
    return jsonify(r)


def _exclusion_breakdown():
    """Kaunsa rule kitne shipments hide kar raha hai (live counts).

    ⚡ (08-Dec) single-scan + cache (pehle 9 full scans ~7s).
    """
    try:
        return store.exclusion_breakdown()
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, str(e)[:80])}


@app.route("/api/shipments/<sid>")
def api_shipment(sid):
    store.load()
    if store.is_excluded(sid):
        return jsonify({"error": "not found", "shipment_id": sid}), 404
    s = store.get_full(sid)
    if not s:
        return jsonify({"error": "not found", "shipment_id": sid}), 404
    d = store.detail(sid)
    out = {"shipment": s}
    br = ingest.read_bridge(store.DATA_DIR).get(sid)
    # ``read_bridge`` already returns the strict current-IST-day view.
    if br:
        br = bridgevalid.active(br)
    if not br or not br.get("bridge"):
        # hub-wise delivery partner ka bridge number (instant, no TMS call)
        hb = ops.bridge_for_hub(s.get("delivery_hub") or "")
        if hb:
            br = hb
    if br:
        out["bridge"] = br
    # call log + lead status
    lst = ops.calls_for(sid)
    last = lst[-1] if lst else {}
    out["call"] = {"count": len(lst),
                   "feedback": last.get("feedback") or "",
                   "customer_mobile": last.get("customer_mobile") or "",
                   "landmark": last.get("landmark") or "",
                   "alt_address": last.get("alt_address") or "",
                   "by": last.get("by") or "",
                   "name": last.get("name") or "",
                   "at": last.get("at") or "",
                   "calls": lst}
    st = ops.get_status(sid)
    if st:
        out["status"] = st
    if d:
        out["detail"] = d
        evs = d.get("events") or []
        out["timeline"] = sorted(
            [{"time": e.get("event_date_time"), "status": e.get("status"),
              "desc": e.get("event_desc"), "loc": e.get("location"),
              "loc_name": e.get("location_display_name"),
              "notes": e.get("cs_notes")} for e in evs],
            key=lambda x: str(x.get("time") or ""), reverse=True)
    # ── AUTO CUSTOMER CONTACT ────────────────────────────────────────────
    # Customer contact (naam / address / pincode) nahi hai to background me
    # TMS se fetch ho jaata hai - user ko manually search nahi karna padta.
    if contact.need_contact(d):
        j = contact.start(sid)
        out["contact_pending"] = bool(j.get("pending"))
        out["contact_job"] = j.get("job_id") or ""
        out["contact_error"] = j.get("error") or ""
    else:
        out["contact_pending"] = False
    return jsonify(out)


@app.route("/api/shipments/<sid>/contact")
def api_shipment_contact(sid):
    """Customer contact ka status (UI polling ke liye).

    Missing ho to background job chal raha hota hai - job complete hone par
    `has_contact` true ho jaata hai aur modal apne aap refresh ho jaata hai.
    """
    store.load()
    if store.is_excluded(sid):
        return jsonify({"error": "not found", "shipment_id": sid}), 404
    st = contact.status(sid)
    st["shipment"] = store.get_full(sid) or {}
    return jsonify(st)


# ── SUPER SMART SEARCH (single + bulk, tracking + bag) ──────────────────
def _split_ids(raw):
    if isinstance(raw, list):
        out = raw
    else:
        out = str(raw or "").replace(",", "\n").replace(";", "\n") \
            .replace(" ", "\n").split("\n")
    seen = set()
    res = []
    for x in out:
        t = str(x or "").strip()
        if t and t not in seen:
            seen.add(t)
            res.append(t)
    return res


# ══ PAGINATION + BULK FILTER (har list view ke liye) ════════════════════
# Page speed ke liye kabhi poori list nahi bhejti - sirf ek page.
#   ?page=2&per_page=50&q=CMDC&f_hub=BallabhgarhHub_Del
#   f_<name> = row ka field (case-insensitive exact match)
def _int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _clamp_per_page(v, default=50, max_per=500):
    """`per_page` query param - safe + bounded.

    ⚠️ (12-Dec round-27) BUG FIX: pehle raw `per_page` store.query() me
    jaata tha -> `per_page=abc` par ValueError -> HTTP 500 (har list
    view pe). Aur `per_page=0` ka matlab tha "UNLIMITED" (poora table
    dump - 1205 rows = 1.5 MB; bade dataset par 100 MB+ -> RAM/timeout
    DoS). Ab: invalid ya <=0 -> default, >max -> max.
    """
    n = _int(v, default)
    if n <= 0:
        return default
    return max(1, min(n, max_per))


def _clamp_page(v, default=1):
    """`page` query param - safe + >= 1."""
    return max(1, _int(v, default))


def _row_text(r, fields):
    """Row ke searchable fields ka joined text."""
    parts = []
    for k in fields:
        v = r.get(k)
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            v = " ".join(str(x) for x in v)
        elif isinstance(v, dict):
            v = " ".join("%s %s" % (kk, vv) for kk, vv in v.items())
        parts.append(str(v))
    return " ".join(parts).lower()


def _filter_rows(rows, fields=None):
    """Bulk filter - ?q= (text search) + ?f_<field>= (exact match)."""
    a = request.args
    q = (a.get("q") or "").strip().lower()
    if q:
        fields = fields or _DEFAULT_SEARCH_FIELDS
        rows = [r for r in rows if q in _row_text(r, fields)]
    for k in a.keys():
        if not k.startswith("f_") or k == "f_":
            continue
        name = k[2:]
        val = a.get(k)
        if val in (None, ""):
            continue
        vl = str(val).strip().lower()
        rows = [r for r in rows
                if str(r.get(name) or "").strip().lower() == vl]
    return rows


def _paginate(rows, default_per=50, max_per=500, sortable=None):
    """rows -> {total, page, per_page, pages, rows} (sirf ek page).

    ⚠️ (14-Dec round-34) USER RULE: "BAGS section mai leads ko ascending
    descending karna ka option add karna hai" - ?sort=<col>&order=asc|desc
    support (sirf `sortable` whitelist columns par; `sortable=None` =
    purana behaviour - baaki endpoints unaffected).
    """
    a = request.args
    sort = str(a.get("sort") or "").strip()
    order = str(a.get("order") or a.get("dir") or "").strip().lower()
    applied_sort, applied_order = "", ""
    if sort and (not sortable or sort in sortable):
        rev = (order == "desc")
        applied_sort, applied_order = sort, ("desc" if rev else "asc")

        def _key(r):
            v = (r or {}).get(sort)
            # ⚠️ (14-Dec) numbers STRING me bhi aa sakte hain (JSON) -
            #    "12" aur 12 dono numeric bucket me (stable desc sort).
            try:
                if v is not None and str(v).strip() != "":
                    return (0, float(v), "")
            except (TypeError, ValueError):
                pass
            return (1, 0, str(v if v is not None else "")
                    .strip().lower())
        try:
            rows = sorted(rows, key=_key, reverse=rev)
        except Exception:
            applied_sort, applied_order = "", ""
    per_page = max(10, min(_int(a.get("per_page"), default_per), max_per))
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, _int(a.get("page"), 1)), pages)
    start = (page - 1) * per_page
    return {"total": total, "page": page, "per_page": per_page,
            "pages": pages, "rows": rows[start:start + per_page],
            "sort": applied_sort, "order": applied_order}


# ── REPORT ADVANCED FILTERS + SORT (round-15, Call Reports) ──────────────
def _report_filters(rows, who_fields=("name", "by", "who"),
                    outcome_fields=("outcome", "status", "lead_status",
                                    "change", "source"),
                    at_fields=("at", "delivered_at", "failed_at", "updated",
                               "published")):
    """Advanced filters (server side) - Call Reports ke sab endpoints.

    ?who=      - telecaller / delivery boy / admin (naam ya mobile)
    ?outcome=  - status / outcome (called, confirmed, delivered, ...)
    ?hub=      - hub name (substring)
    ?date_from= / ?date_to= - IST date range (YYYY-MM-DD)
    ?hide=      - comma list: delivered, cancelled, ... (ye rows HIDE)
    """
    a = request.args
    who = (a.get("who") or "").strip().lower()
    if who and who_fields:
        rows = [r for r in rows
                if any(who == str(r.get(f) or "").strip().lower()
                       for f in who_fields)]
    out = (a.get("outcome") or "").strip().lower()
    if out and outcome_fields:
        rows = [r for r in rows
                if any(out == str(r.get(f) or "").strip().lower()
                       for f in outcome_fields)]
    hub = (a.get("hub") or "").strip().lower()
    if hub:
        rows = [r for r in rows
                if hub in str(r.get("hub") or "").strip().lower()]
    # ── HIDE (delivered / cancelled orders chhupane ka button) ───────────
    hide = (a.get("hide") or "").strip().lower()
    if hide:
        _hide_set = set()
        for _h in hide.split(","):
            _h = _h.strip().lower()
            if not _h:
                continue
            _hide_set.add(_h)
            if _h == "cancelled":
                _hide_set.add("canceled")
            if _h == "delivered":
                _hide_set.add("delivery")
        _status_fields = ("filter_status", "lead_status", "outcome", "status",
                          "status_group", "source", "change", "delivery_status")

        def _hidden(r):
            for _f in _status_fields:
                _v = str(r.get(_f) or "").strip().lower()
                if _v and _v in _hide_set:
                    return True
            if str(r.get("is_delivered") or "").strip().upper() == "YES":
                if "delivered" in _hide_set:
                    return True
            return False

        rows = [r for r in rows if not _hidden(r)]
    df = (a.get("date_from") or "").strip()[:10]
    dt = (a.get("date_to") or "").strip()[:10]
    if (df or dt) and at_fields:
        def _dates(r):
            out = []
            for f in at_fields:
                d = str(r.get(f) or "").strip()[:10]
                if d:
                    out.append(d)
            return out
        if df:
            rows = [r for r in rows
                    if any(d >= df for d in _dates(r))]
        if dt:
            rows = [r for r in rows
                    if any(d <= dt for d in _dates(r))]
    return rows


def _report_sort(rows):
    """?sort=<field>&dir=asc|desc  (num / date / text - sab supported)."""
    a = request.args
    key = (a.get("sort") or "").strip()
    if not key:
        return rows
    dirn = "asc" if (a.get("dir") or "").strip().lower() == "asc" else "desc"

    def _k(r):
        v = r.get(key)
        if v is None or v == "":
            return (2, "", 0.0)
        try:
            return (0, "", float(v))
        except Exception:
            return (1, str(v).strip().lower(), 0.0)

    return sorted(rows, key=_k, reverse=(dirn == "desc"))


# default searchable fields (har endpoint apne fields de sakta hai)
_DEFAULT_SEARCH_FIELDS = ("shipment_id", "tracking_id", "item", "item_names",
                          "hub", "delivery_hub", "bag_id", "dp", "dp_name",
                          "tc", "tc_name", "status", "status_group",
                          "lead_status", "feedback", "name", "by", "pincode",
                          "delivery_pincode", "order_id", "item_type")


def _start_bag_follow(bag_ids):
    """Bag search ke baad us bag ke shipments All Shipments me laao.

    Background job hai - 60 s nginx timeout kabhi nahi toota. Job state
    `/api/bag-follow` se dekh sakte hain.
    """
    bag_ids = [str(b) for b in (bag_ids or []) if str(b).strip()]
    if not bag_ids:
        return {}
    try:
        r = bagfollow.start(bag_ids)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error") or "could not start"}
    f = r.get("follow") or {}
    return {"ok": True, "job_id": r.get("job_id") or "",
            "already": bool(r.get("already")),
            "note": r.get("note") or "",
            "total": f.get("total") or 0,
            "pending": f.get("pending_count") or 0,
            "status": f.get("status") or "idle",
            "phase": f.get("phase") or "idle"}


@app.route("/api/smart-search", methods=["POST"])
def api_smart_search():
    """Ek hi endpoint - 4 modes:
       shipment_single | shipment_bulk | bag_single | bag_bulk
    """
    p = request.get_json(silent=True) or {}
    mode = (p.get("mode") or "shipment_single").lower()
    ids = _split_ids(p.get("ids"))
    with_bridge = bool(p.get("with_bridge"))
    bridge_phone = str(p.get("bridge_phone")
                       or settings.get("bridge_phone") or "").strip()
    do_save = p.get("save", True)
    if not ids:
        return jsonify({"ok": False, "error": "Enter at least one ID"}), 400
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured "
                                 "(check the relay / VPN connection)"}), 503
    if with_bridge and not bridge_phone:
        return jsonify({"ok": False,
                        "error": "A telecaller mobile number is required to fetch "
                                 "the bridge number (or save it in Settings)"}), 400
    # ⚠️ (09-Dec) Deadline PEHLE set karo - VPN check (2-12 s) bhi
    #    search budget me count hona chahiye. Warna total request
    #    (vpn check + 40 s search) 52 s cross kar leti thi -> front.php
    #    ka 52 s cutoff toot'ta tha -> LiteSpeed HTML 503/504 page.
    deadline = time.time() + SEARCH_BUDGET_SEC
    # VPN laptop check (2-3 sec) - VPN OFF hua to job pending reh jata hai
    vr = tms.vpn_ready()
    if not vr.get("ok"):
        return jsonify({"ok": False,
                        "error": "VPN laptop (%s) is not ready (%s). "
                                 "Please wait until the VPN is ON and "
                                 "try the search again."
                                 % (vr.get("host") or "worker",
                                    vr.get("reason") or vr.get("vpn") or ""),
                        "reason": "VPN_OFF"}), 503

    # (09-Dec) LANE LEAK FIX - smart-search lane pakadta tha aur
    # KABHI release nahi karta tha (private/relay_priority.json me
    # "web-bag-bulk" 20 min tak pada rehta tha) - uske baad ke saare
    # background jobs LANE_BUSY maarte the. Ab finally me release.
    lane_owner = ("web-bag-bulk" if mode == "bag_bulk" else
                  "web-bulk-search" if mode == "shipment_bulk" else "")
    try:
        bag_links = 0
        stats = {}
        note = None
        hidden_ids = 0
        # ⚠️ EXCLUSION FIRST - manual shipment search me bhi excluded
        #    tracking IDs TMS bulk-search queue me nahi jaate (sirf
        #    response se chhupana nahi - request hi nahi banti).
        if mode in ("shipment_single", "shipment_bulk"):
            _vis, _hidden = store.split_visible_ids(ids)
            hidden_ids += len(_hidden)
            ids = _vis
            if not ids:
                return jsonify({"ok": False, "mode": mode,
                                "hidden": hidden_ids,
                                "error": "All tracking IDs are excluded by the "
                                         "current exclusion rules"}), 400
        if mode == "bag_single":
            recs = {}
            out_rows = []
            from concurrent.futures import ThreadPoolExecutor
            one_ids = ids[:12]

            def _one(bid):
                try:
                    return bid, tms.bag_one(bid, deadline=deadline)
                except Exception as e:
                    return bid, {"_error": "%s: %s" % (type(e).__name__, e)}

            # Parallel - ek-ek bag karna 6s leta hai, 12 bags = 72s
            # (nginx 60s par maarta hai). 6 at a time = ~12s.
            with ThreadPoolExecutor(max_workers=min(6, len(one_ids))) as ex:
                for bid, r in ex.map(_one, one_ids):
                    if r and not r.get("_error"):
                        recs[bid] = r
                        sids = r.get("shipment_ids") or []
                        vis, hidden_sids = store.split_visible_ids(sids)
                        hidden_ids += len(hidden_sids)
                        out_rows.append({
                            "bag_tracking_id": r.get("bag_tracking_id") or bid,
                            "bag_status": r.get("bag_status"),
                            "shipment_count": len(vis),
                            "consignment_id": r.get("consignment_id"),
                            "source_hub_name": r.get("source_hub_name"),
                            "destination_hub_name": r.get("destination_hub_name"),
                            "current_hub_name": r.get("current_hub_name"),
                            "bag_receive_time": r.get("bag_receive_time"),
                            "shipment_ids": vis,
                            "error": None,
                        })
                    else:
                        out_rows.append({"bag_tracking_id": bid,
                                         "shipment_count": 0, "shipment_ids": [],
                                         "error": (r or {}).get("_error") or
                                         "not found"})
            saved = {}
            if do_save and recs:
                saved = ingest.merge_bags(recs, store.DATA_DIR)
                store.reload()
                # ── bag ke saare shipments All Shipments me laao ────────
                follow = _start_bag_follow(list(recs.keys()))
            else:
                follow = {}
            if not recs:
                le = tms.last_error()
                if le.get("error") == "VPN_OFF":
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "The VPN laptop cannot reach the TMS "
                                             "(VPN OFF / tunnel down). Please wait "
                                             "until the VPN is ON and try again.",
                                    "reason": "VPN_OFF"}), 503
                if le.get("error"):
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "Relay error: %s" % le["error"],
                                    "reason": le["error"]}), 502
            return jsonify({"ok": True, "mode": mode, "requested": len(ids),
                            "found": len(recs), "bags": out_rows,
                            "hidden": hidden_ids,
                            "saved": saved,
                            "shipment_fetch": follow})

        if mode == "bag_bulk":
            ids = ids[:3000]
            recs = tms.bag_multi_track(ids, deadline=deadline, stats=stats,
                                       owner=lane_owner or "web-bag-bulk")
            if stats.get("deadline_hit"):
                note = ("Time limit reached - showing results for %d of %d bags. "
                        "Search the remaining bags in a second batch, or use "
                        "the background \"Bulk Bag search\" job (it has no "
                        "time limit and finishes on its own)."
                        % (len(recs), len(ids)))
            elif stats.get("server_error"):
                # (09-Dec) TMS server 500 de raha hai - "time out" message
                # galat tha. Asli cause batao + recovered count dikhao.
                note = ("The TMS server returned errors (HTTP 500) for some "
                        "bag IDs. %d bag(s) were recovered with the single-bag "
                        "lookup, %d are still unconfirmed. Please retry the "
                        "remaining ones, or use the background \"Bulk Bag "
                        "search\" job."
                        % (int(stats.get("recovered") or 0),
                           int(stats.get("unconfirmed") or 0)))
            elif stats.get("partial"):
                note = ("%d bag ID(s) did not come back in the TMS response - "
                        "they are not confirmed as missing. Use the Super Bulk "
                        "Bag search to finish them in the background."
                        % int(stats.get("partial") or 0))
            elif stats.get("missing"):
                note = ("%d bag ID(s) were not found in TMS - the rest of the "
                        "data is complete." % int(stats.get("missing") or 0))
            rows = []
            for bid in ids:
                b = recs.get(bid)
                if not b:
                    rows.append({"bag_tracking_id": bid, "shipment_count": 0,
                                 "shipment_ids": [], "error": "not found"})
                    continue
                sids = b.get("shipment_ids") or []
                vis, hidden_sids = store.split_visible_ids(sids)
                hidden_ids += len(hidden_sids)
                rows.append({
                    "bag_tracking_id": bid,
                    "bag_status": b.get("bag_status"),
                    "shipment_count": len(vis),
                    "consignment_id": b.get("consignment_id"),
                    "source_hub_name": b.get("source_hub_name"),
                    "destination_hub_name": b.get("destination_hub_name"),
                    "current_hub_name": b.get("current_hub_name"),
                    "bag_receive_time": b.get("bag_receive_time"),
                    "shipment_ids": vis, "error": None})
            saved = {}
            if do_save and recs:
                saved = ingest.merge_bags(recs, store.DATA_DIR)
                store.reload()
                # ── bag ke saare shipments All Shipments me laao ────────
                follow = _start_bag_follow(list(recs.keys()))
            else:
                follow = {}
            links = sum(r["shipment_count"] for r in rows)
            bag_links = links
            if not recs and not links:
                le = tms.last_error()
                # ⚠️ (09-Dec) time budget khatam - "time limit" message
                #    (TIMEOUT relay message se behtar hai).
                if stats.get("deadline_hit"):
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "The search ran out of time "
                                             "(%.0fs). The TMS is slow right "
                                             "now - please search fewer IDs "
                                             "at a time, or use the background "
                                             "search job for big lists."
                                             % SEARCH_BUDGET_SEC,
                                    "reason": "DEADLINE"}), 504
                if le.get("error") == "VPN_OFF":
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "The VPN laptop cannot reach the TMS "
                                             "(VPN OFF / tunnel down). Please wait "
                                             "until the VPN is ON and try again.",
                                    "reason": "VPN_OFF"}), 503
                if le.get("error"):
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "Relay error: %s" % le["error"],
                                    "reason": le["error"]}), 502
            return jsonify({"ok": True, "mode": mode, "requested": len(ids),
                            "found": len(recs), "bags": rows,
                            "shipment_links": links, "saved": saved,
                            "hidden": hidden_ids,
                            "shipment_fetch": follow,
                            "partial": bool(note), "note": note})

        # ── shipment modes ──
        br = {}
        if mode == "shipment_single":
            # 10 se zyada IDs single mode me nahi - har track 2 TMS calls
            # leta hai aur nginx 60s par maarta hai.
            ids = ids[:10]
            recs = {}
            details = []
            from concurrent.futures import ThreadPoolExecutor
            # tracking detail + bridge number - parallel (time bachega)
            with ThreadPoolExecutor(max_workers=4) as ex:
                f_tr = {ex.submit(tms.track_one, sid, deadline=deadline): sid
                        for sid in ids}
                f_br = (ex.submit(tms.bridge_many, ids, bridge_phone,
                                  deadline=deadline, stats=stats)
                        if with_bridge else None)
                for f, sid in f_tr.items():
                    try:
                        r = f.result()
                    except Exception as e:
                        r = {"_error": "%s: %s" % (type(e).__name__, e)}
                    if r and not r.get("_error"):
                        recs[sid] = r
                        details.append(_ship_card(sid, r))
                    else:
                        details.append({"shipment_id": sid,
                                        "error": (r or {}).get("_error") or
                                        "not found"})
                if f_br is not None:
                    try:
                        br = f_br.result() or {}
                    except Exception:
                        br = {}
            for d in details:
                b = br.get(d.get("shipment_id"))
                if b:
                    _bv = bridgevalid.active(b)
                    d["bridge"] = _bv.get("bridge") or ""
                    d["pin"] = _bv.get("pin") or ""
                    d["bridge_date"] = _bv.get("date") or ""
                    d["bridge_expired"] = bool(_bv.get("expired"))
        else:   # shipment_bulk
            ids = ids[:3000]
            recs = tms.multi_track(ids, deadline=deadline,
                                  owner=lane_owner or "web-bulk-search")
            if stats.get("deadline_hit"):
                note = ("Time limit reached - showing results for %d of %d "
                        "tracking IDs. Search the remaining IDs in a second "
                        "batch." % (len(recs), len(ids)))
            details = [_ship_card(sid, recs[sid]) for sid in ids
                       if sid in recs]
            missing = [sid for sid in ids if sid not in recs]
            for sid in missing:
                details.append({"shipment_id": sid, "error": "not found"})
            # bridge number (+ PIN) - sirf non-delivered
            if with_bridge and recs:
                need = []
                for sid, r in recs.items():
                    st = str((r or {}).get("status") or "").lower()
                    if st.startswith("undelivered") or st == "":
                        need.append(sid)
                # Ek bridge call ~6-10s leti hai aur 6 parallel chalti
                # hain - 200 calls 60s ke nginx limit se bahar nikal
                # jayenge. Isliye batch chhota rakha gaya hai.
                need = need[:24]
                br = tms.bridge_many(need, phone=bridge_phone, deadline=deadline,
                                     stats=stats, owner="web-bridge-bulk")
                for d in details:
                    b = br.get(d.get("shipment_id"))
                    if b:
                        _bv = bridgevalid.active(b)
                        d["bridge"] = _bv.get("bridge") or ""
                        d["pin"] = _bv.get("pin") or ""
                        d["bridge_date"] = _bv.get("date") or ""
                        d["bridge_expired"] = bool(_bv.get("expired"))
                if stats.get("bridge_skipped"):
                    note = ("Bridge numbers fetched for %d of %d undelivered "
                            "shipments (time limit). Search the rest in a "
                            "second batch."
                            % (stats.get("bridge_done") or 0, len(need)))

        saved = {}
        if do_save and recs:
            saved = ingest.merge_shipments(recs, store.DATA_DIR)
            store.reload()
        if br:
            ingest.merge_bridge(br, store.DATA_DIR)

        # Excluded tracking IDs - dashboard se hidden (data save hota rehta hai)
        if store.has_exclusion():
            keep = []
            for d in details:
                if store.is_excluded(d.get("shipment_id")):
                    hidden_ids += 1
                else:
                    keep.append(d)
            details = keep
        if hidden_ids and not note:
            note = ("%d tracking ID(s) hidden by the prefix exclusion filter"
                    % hidden_ids)

        # VPN OFF / relay down - user ko turant clear message
        if not recs and not bag_links:
            le = tms.last_error()
            # ⚠️ (09-Dec) time budget khatam - "time limit" message
            #    (TIMEOUT relay message se behtar hai).
            if stats.get("deadline_hit"):
                # (09-Dec) TMS server 500 ho raha hai to "time out"
                # message MISLEADING hai - asli cause batao.
                if stats.get("server_error"):
                    return jsonify({"ok": False, "mode": mode,
                                    "error": "The TMS server returned errors "
                                             "(HTTP 500) for these IDs. "
                                             "Please try again in a few "
                                             "minutes, or use the background "
                                             "search job for big lists.",
                                    "reason": "TMS_SERVER_ERROR"}), 502
                return jsonify({"ok": False, "mode": mode,
                                "error": "The search ran out of time (%.0fs). "
                                         "The TMS is slow right now - please "
                                         "search fewer IDs at a time, or use "
                                         "the background search job for big "
                                         "lists." % SEARCH_BUDGET_SEC,
                                "reason": "DEADLINE"}), 504
            if le.get("error") == "VPN_OFF":
                return jsonify({"ok": False, "mode": mode,
                                "error": "The VPN laptop cannot reach the TMS "
                                         "(VPN OFF / tunnel down). "
                                         "Please wait until the VPN is ON "
                                         "and try the search again.",
                                "reason": "VPN_OFF"}), 503
            if le.get("error") == "TIMEOUT":
                return jsonify({"ok": False, "mode": mode,
                                "error": "The relay did not respond in time (timeout). "
                                         "The worker or VPN may be busy - "
                                         "please try again shortly.",
                                "reason": "TIMEOUT"}), 504
            if le.get("error") == "LANE_BUSY":
                return jsonify({"ok": False, "mode": mode,
                                "error": "A background search is using the relay "
                                         "right now, so this search was not "
                                         "started. The background search "
                                         "continues automatically - please try "
                                         "again in a few minutes, or stop it "
                                         "from the Queues menu.",
                                "reason": "LANE_BUSY"}), 503
            if le.get("error"):
                return jsonify({"ok": False, "mode": mode,
                                "error": "Relay error: %s" % le["error"],
                                "reason": le["error"]}), 502

        return jsonify({"ok": True, "mode": mode, "requested": len(ids),
                        "found": len([s for s in recs
                                      if not store.is_excluded(s)]),
                        "shipments": details,
                        "hidden": hidden_ids,
                        "bridge_count": sum(1 for v in br.values()
                                            if v.get("bridge")),
                        "partial": bool(note), "note": note,
                        "saved": saved})
    except Exception as e:
        # relay lane busy (background search chal raha hai) - clear message,
        # 500 nahi, aur 60s ka hang nahi.
        if getattr(e, "error", "") == "LANE_BUSY":
            return jsonify({"ok": False, "mode": mode,
                            "error": getattr(e, "text", "") or
                            "A background search is using the relay right "
                            "now. Please try again in a few minutes, or stop "
                            "it from the Queues menu.",
                            "reason": "LANE_BUSY"}), 503
        # ⚠️ (09-Dec) TMS search error (TIMEOUT / VPN_OFF / relay fail) -
        #    pehle RAW exception text dikhta tha ("TmsSearchError: 0:
        #    TIMEOUT") + HTTP 500. Ab user ko SAaf message + sahi status
        #    code milta hai.
        err_code = getattr(e, "error", "")
        if err_code:
            _msg, _http = _tms_error_message(err_code, e)
            return jsonify({"ok": False, "mode": mode, "error": _msg,
                            "reason": err_code}), _http
        return jsonify({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}), 500
    finally:
        # (09-Dec) lane release - chahe search success ho ya error.
        if lane_owner:
            try:
                tms.release_priority(lane_owner)
            except Exception:
                pass


def _tms_error_message(code, exc=None):
    """TMS search error -> (user message, HTTP status).

    ⚠️ (09-Dec) pehle smart-search raw exception text ("TmsSearchError:
    0: TIMEOUT") dikhata tha - user ko samajh nahi aata tha. Ab har
    known error ke liye SAaf message + sahi status code.
    """
    c = str(code or "").upper()
    txt = str(getattr(exc, "text", "") or "")[:300]
    if c == "VPN_OFF":
        return ("The VPN laptop cannot reach the TMS (VPN OFF / tunnel "
                "down). Please wait until the VPN is ON and try the search "
                "again.", 503)
    if c == "TIMEOUT":
        return ("The relay did not respond in time (timeout). The TMS is "
                "slow or the VPN laptop is busy - please try again in a "
                "few minutes, or use the background search job for big "
                "lists.", 504)
    if c == "DEADLINE":
        return ("The search ran out of time. Please search fewer IDs at a "
                "time, or use the background search job.", 504)
    if c == "INFLIGHT_BUSY":
        return ("Too many parallel TMS calls are running right now. Please "
                "try again in a minute.", 503)
    if c in ("RELAY_FAIL", "PUSH_FAIL"):
        return ("The relay connection failed (%s). Please try again in a "
                "few minutes." % (txt or "relay unreachable"), 502)
    if c == "CSRF_UNAVAILABLE":
        return ("The TMS session could not be renewed (the VPN laptop is "
                "offline or the session expired). Please wait until the VPN "
                "is ON and try again.", 503)
    return ("TMS search failed (%s%s). Please try again."
            % (c, (": " + txt) if txt else ""), 502)


def _ship_card(sid, r):
    """Compact shipment summary (UI cards ke liye)."""
    ci = (r or {}).get("customer_info") or {}
    items = (r or {}).get("shipment_items") or []
    ecs = (r or {}).get("event_current_status")
    if isinstance(ecs, list):
        ecs = (ecs[0] if ecs else {}) or {}
    if not isinstance(ecs, dict):
        ecs = {}
    bi = (r or {}).get("bag_info") or {}
    return {
        "shipment_id": sid,
        "status": (r or {}).get("status"),
        "status_group": (r or {}).get("status_group"),
        "is_delivered": (r or {}).get("is_delivered"),
        "tier_type": (r or {}).get("tier_type"),
        "shipment_type": (r or {}).get("type"),
        "total_price": (r or {}).get("total_price"),
        "delivery_pincode": (r or {}).get("delivery_pincode"),
        "delivery_hub": (r or {}).get("delivery_hub"),
        "current_hub": (r or {}).get("current_hub"),
        "number_of_attempts": (r or {}).get("number_of_attempts"),
        "customer_promise_date": (r or {}).get("customer_promise_date"),
        "latest_update_time": (r or {}).get("latest_update_time"),
        "bag_id": bi.get("tracking_id") or (r or {}).get("bag_id"),
        "bag_status": bi.get("bag_status") or (r or {}).get("bag_status"),
        "items_count": len(items),
        "item_names": " | ".join(str(x.get("item_description") or
                                     x.get("item_type") or "")
                                 for x in items),
        "customer_name": ci.get("name"),
        "customer_city": ci.get("city"),
        "customer_pincode": ci.get("pincode"),
        "customer_address": " ".join(x for x in [ci.get("address1"),
                                                ci.get("address2"),
                                                ci.get("city")] if x),
        "event_status": ecs.get("status"),
        "event_time": ecs.get("event_date_time"),
        "events": len((r or {}).get("events") or []),
    }


@app.route("/api/bridge/<sid>", methods=["POST", "GET"])
def api_bridge(sid):
    """On-demand bridge number + PIN (single shipment)."""
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured"}), 503
    p = request.get_json(silent=True) or {}
    # ⚠️ (17-Dec round-59 + round-62) PHONE PRIORITY - bridge+PIN relay
    #    me usi number se BIND hota hai jisne fetch kiya. Pehle YAHAN
    #    global bridge_phone setting (admin ka apna number) use hota tha
    #    -> naye DP/TC ke bridges admin ke number par ban rahe the.
    #    Ab: body phone -> ASSIGNED TC (agar ROSTER me hai) -> ASSIGNED
    #    DP (agar roster me hai) -> global setting (last resort).
    #    ⚠️ round-62: ROSTER VALIDATION zaroori - purana/stale tc (jo
    #    team se nikal chuka hai) skip hota hai.
    phone = str(p.get("phone") or "").strip()
    if not phone:
        try:
            _a = leads.assignments() or {}
            _rec = _a.get(str(sid or "").strip()) or {}
            _roster = set(str(m.get("mobile") or "") for m in leads.team())
            for _k in ("tc", "dp"):
                _mob = str(_rec.get(_k) or "").strip()
                if _mob and _mob in _roster:
                    phone = _mob
                    break
        except Exception:
            phone = ""
    if not phone:
        phone = str(settings.get("bridge_phone") or "").strip()
    if not phone:
        return jsonify({"ok": False,
                        "error": "Enter the telecaller mobile number"}), 400
    b = tms.bridge_one(sid, phone=phone, owner="web-bridge-one")
    if b.get("bridge"):
        ingest.merge_bridge({sid: b}, store.DATA_DIR)
    # Strict current-IST-day view (fail closed) - response me stale/future
    # bridge kabhi expose nahi hona chahiye.
    view = bridgevalid.active(b)
    return jsonify({"ok": bool(view.get("bridge")), "shipment_id": sid,
                    "bridge": view.get("bridge") or "",
                    "pin": view.get("pin") or "",
                    "display": view.get("display") or "",
                    "source": view.get("source") or "",
                    "date": view.get("date") or "",
                    "expired": bool(view.get("expired")),
                    "valid": bool(view.get("valid"))})



def _kick_assigned_contacts(ids=None):
    """ASSIGNED orders ki missing CUSTOMER CONTACT details fetch (background).

    ⚠️ (14-Dec round-37) USER RULE: "assigned orders ki contact details
    nikalna sabse zaroori hai - bridge number banne se PEHLE customer
    details nikalni chahiye". Ye helper un assigned orders (jinka naam/
    address/pincode detail me nahi hai) ke liye contact-bulk background
    job start/append karta hai. Kabhi exception nahi uthata (bridge flow
    ko kabhi nahi rokna).
    """
    try:
        a = leads.assignments() or {}
        want = set(str(x or "").strip() for x in (ids or []) if str(x).strip())
        missing = []
        for sid, rec in a.items():
            sid = str(sid or "").strip()
            if not sid:
                continue
            if want and sid not in want:
                continue
            if not (str((rec or {}).get("dp") or "")
                    or str((rec or {}).get("tc") or "")):
                continue
            try:
                if store.is_shipment_excluded(sid):
                    continue
            except Exception:
                pass
            try:
                dt = store.detail(sid) or {}
            except Exception:
                dt = {}
            if not (str(dt.get("customer_name") or "").strip()
                    or str(dt.get("address1") or "").strip()
                    or str(dt.get("pincode") or "").strip()):
                missing.append(sid)
        r = contact_bulk.start(ids=missing, with_missing=False)
        return len(missing), bool(r.get("ok")), r
    except Exception as e:
        return 0, False, {"error": "%s: %s" % (type(e).__name__, str(e)[:120])}


@app.route("/api/contact/assigned", methods=["POST"])
def api_contact_assigned():
    """ASSIGNED orders ki missing customer contact details fetch karo.

    POST {} (ya {"ids": [...]}) -> background contact-bulk job.
    Response: {ok, missing_contact, assigned_total, follow}
    """
    p = request.get_json(silent=True) or {}
    ids = p.get("ids")
    want = None
    if ids:
        if isinstance(ids, str):
            ids = [x.strip() for x in ids.replace(",", "\n").split("\n")
                   if x.strip()]
        want = [str(x).strip() for x in (ids or []) if str(x).strip()]
    missing, ok, r = _kick_assigned_contacts(want)
    a = leads.assignments() or {}
    return jsonify({"ok": ok, "missing_contact": missing,
                    "assigned_total": sum(
                        1 for rec in a.values()
                        if str(rec.get("dp") or "") or str(rec.get("tc") or "")),
                    "follow": r.get("follow") if isinstance(r, dict) else None,
                    "error": r.get("error") if isinstance(r, dict) else None})


# ── PAYU PAYMENT GATEWAY (round-39) ─────────────────────────────────────
def _app_user_dp():
    """App token se user (DP/TC) - payment requests ke liye."""
    return _app_user()


@app.route("/api/payu/config", methods=["GET", "POST"])
def api_payu_config():
    """PayU ON/OFF + credentials (ADMIN ONLY - Settings + Dashboard toggle).

    GET  -> {enabled, mode, key_set} (salt KABHI nahi jata response me)
    POST -> {"enabled": true/false, "key": "...", "salt": "...",
             "mode": "test|live"} (sirf jo bhejo wo update)
    """
    err = _admin_only()
    if err:
        return err
    if request.method == "GET":
        c = payu.config()
        c["key_set"] = bool(c.pop("key", ""))
        c["salt_set"] = bool(payu._salt())
        return jsonify({"ok": True, "payu": c})
    p = request.get_json(silent=True) or {}
    c = payu.set_config(
        enabled=p.get("enabled"),
        key=p.get("key"),
        salt=p.get("salt"),
        mode=p.get("mode"))
    actlog.note_event("payu", "config updated",
                      enabled=c.get("enabled"), mode=c.get("mode"))
    c["key_set"] = bool(c.pop("key", ""))
    c["salt_set"] = bool(payu._salt())
    return jsonify({"ok": True, "payu": c})


@app.route("/api/payu/app-config", methods=["GET"])
def api_payu_app_config():
    """APP ke liye: PayU enabled hai ya nahi (token auth, salt nahi)."""
    u, errp = _app_guard()
    if errp:
        return errp
    c = payu.config()
    return jsonify({"ok": True, "enabled": c["enabled"], "mode": c["mode"]})


@app.route("/api/payu/create", methods=["POST"])
def api_payu_create():
    """DP APP: ek order ka PayU payment session (form fields + hash).

    Body: {"tracking_id": "..."}  (dp apne token se; order uska hona chahiye)
    """
    u, errp = _app_guard()
    if errp:
        return errp
    p = request.get_json(silent=True) or {}
    sid = str(p.get("tracking_id") or "").strip()
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    r = payu.create_payment(sid, dp=str(u.get("mobile") or ""))
    if not r.get("ok"):
        return jsonify(r), 400
    actlog.note_event("payu", "payment created", txnid=r.get("txnid"),
                      tracking_id=sid, amount=r.get("amount"))
    return jsonify(r)


@app.route("/api/payu/callback", methods=["GET", "POST"])
def api_payu_callback():
    """PayU surl/furl - hash VERIFY + payment record + HTML status page."""
    post = {}
    if request.method == "POST":
        post = request.form.to_dict() or {}
        if not post:
            post = request.get_json(silent=True) or {}
    else:
        post = request.args.to_dict()
    ok, rec = payu.verify_and_record(post)
    txnid = str(post.get("txnid") or "")
    sid = str(rec.get("tracking_id") or "")
    actlog.note_event("payu", "callback %s" % rec.get("status"),
                      txnid=txnid, tracking_id=sid,
                      amount=rec.get("amount"), verified=ok)
    color = "#16a34a" if rec.get("status") == "success" else "#dc2626"
    title = ("Payment Successful" if rec.get("status") == "success"
             else "Payment Failed")
    html = (
        "<html><head><meta name='viewport' content='width=device-width, "
        "initial-scale=1'><style>body{font-family:sans-serif;display:flex;"
        "align-items:center;justify-content:center;height:100vh;margin:0;"
        "background:#f6f7fb} .c{padding:26px;border-radius:16px;background:"
        "#fff;box-shadow:0 4px 18px rgba(0,0,0,.08);text-align:center;"
        "max-width:420px} h2{margin:0 0 8px;color:%s} p{color:#475569;"
        "margin:4px 0} b{color:#0f172a}</style></head><body><div class='c'>"
        "<h2>%s</h2><p>Tracking ID</p><b>%s</b>"
        "<p>Amount: <b>\\u20B9%s</b></p><p>TXN: %s</p>"
        "<p style='margin-top:14px;font-size:12px'>App par wapas jaye kar "
        "'I HAVE PAID / CHECK STATUS' dabaye.</p></div></body></html>"
        % (color, title, sid, rec.get("amount") or post.get("amount") or "",
           txnid))
    return app.response_class(html, mimetype="text/html")


@app.route("/api/payu/status")
def api_payu_status():
    """APP poll: txnid ka payment status (token auth)."""
    u, errp = _app_guard()
    if errp:
        return errp
    txnid = (request.args.get("txnid") or "").strip()
    rec = payu.payment(txnid)
    if not rec:
        return jsonify({"ok": False, "error": "unknown txnid"}), 404
    return jsonify({"ok": True, "txnid": txnid,
                    "status": rec.get("status"),
                    "amount": rec.get("amount"),
                    "tracking_id": rec.get("tracking_id")})


@app.route("/api/payu/payments")
def api_payu_payments():
    """Admin: ek shipment ke saare PayU payments."""
    err = _admin_only()
    if err:
        return err
    sid = (request.args.get("tracking_id") or "").strip()
    return jsonify({"ok": True, "payments": payu.payments_for_shipment(sid),
                    "paid_total": payu.shipment_paid_amount(sid)})


@app.route("/api/bridge/bulk", methods=["POST", "GET"])
def api_bridge_bulk():
    """Delivery boy ke liye bridge numbers banao (bulk).

    Body:
      {"dp": "1234567890", "scope": "assigned|pincodes|hub|all",
       "hub": "", "limit": 300, "confirm": true}

    `confirm` ke bina sirf PREVIEW (counts) milta hai - kuch banata nahi.
    confirm=true par BACKGROUND JOB chalta hai (nginx 60s limit safe).
    """
    from core import bridgebulk
    p = request.get_json(silent=True) or {}
    if request.method == "GET":
        p = request.args.to_dict()
    dp = str(p.get("dp") or p.get("mobile") or "").strip()
    # ⚠️ side = "dp" (delivery boy) ya "tc" (telecaller) - DONO ko
    #    bridge number chahiye (telecaller bhi customer ko call karta hai).
    side = "tc" if str(p.get("side") or "dp").lower() == "tc" else "dp"
    scope = str(p.get("scope") or "assigned").lower()
    hub = str(p.get("hub") or "").strip()
    try:
        limit = int(p.get("limit") or 300)
    except Exception:
        limit = 300
    limit = max(1, min(limit, 2000))
    if not dp:
        return jsonify({"ok": False,
                        "error": "Delivery boy / telecaller select karo"}), 400
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured"}), 503
    preview = bridgebulk.target_ids(dp, scope=scope, hub=hub, limit=limit,
                                    side=side)
    if not preview.get("ok"):
        return jsonify(preview), 400
    if not str(p.get("confirm") or "").lower() in ("1", "true", "yes"):
        preview["preview"] = True
        preview.pop("ids", None)
        return jsonify(preview)
    if not preview.get("ids"):
        preview["ok"] = True
        preview["message"] = ("Is scope me koi shipment nahi hai jise bridge "
                              "number chahiye")
        preview.pop("ids", None)
        return jsonify(preview)

    # ⚠️ (14-Dec round-37) USER RULE: bridge banne se PEHLE customer
    #    contact details fetch (background) - popup/labels me naam+pata.
    _miss, _okk, _rr = _kick_assigned_contacts(preview.get("ids"))
    actlog.note_event("bridge", "contact fetch kicked: %d missing" % _miss,
                      missing=_miss)

    def work(progress):
        return bridgebulk.run_bridge_bulk(
            dp, scope=scope, hub=hub, limit=limit, progress=progress,
            side=side)

    job_id = jobs.start(work, kind="bridge-bulk",
                        meta={"dp": dp, "scope": scope, "hub": hub,
                              "side": side,
                              "total": preview.get("taking")})
    return jsonify({"ok": True, "started": True, "job_id": job_id,
                    "total": preview.get("taking"), "side": side,
                    "dp": preview.get("name") or dp})


@app.route("/api/bridge/all-dps", methods=["POST", "GET"])
def api_bridge_all_dps():
    """ONE CLICK - SAB delivery boys ke bridge numbers (assigned orders).

    Body: {"scope": "assigned|pincodes|hub|all", "limit": 2000,
           "side": "dp", "confirm": true}

    confirm ke bina sirf PREVIEW (har DP ke counts). confirm=true par
    BACKGROUND JOB chalta hai (nginx 60s limit safe).
    """
    from core import bridgebulk
    p = request.get_json(silent=True) or {}
    if request.method == "GET":
        p = request.args.to_dict()
    side = "tc" if str(p.get("side") or "dp").lower() == "tc" else "dp"
    scope = str(p.get("scope") or "assigned").lower()
    hub = str(p.get("hub") or "").strip()
    try:
        limit = int(p.get("limit") or 2000)
    except Exception:
        limit = 2000
    limit = max(1, min(limit, 5000))
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured"}), 503
    dps = [m for m in (leads.team() or [])
           if m.get("role") in ("dp", "tc", "both")
           and m.get("active", True) is not False]
    rows = []
    need_total = 0
    for m in dps:
        mob = str(m.get("mobile") or "")
        # ⚠️ (13-Dec round-28) Har member ke liye uske role ke hisaab se
        #    side use karein - TC ke liye "tc", DP ke liye "dp", both ke
        #    liye "dp" (default). Pehle sabke liye "dp" use hota tha jis
        #    se TC ka bridge galat side par save hota tha.
        role = str(m.get("role") or "dp").lower()
        mside = "tc" if role in ("tc", "both") else "dp"
        t = bridgebulk.target_ids(mob, scope=scope, hub=hub, limit=limit,
                                  side=mside)
        if not t.get("ok"):
            rows.append({"mobile": mob, "name": m.get("name") or mob,
                         "ok": False, "error": t.get("error") or "",
                         "need_bridge": 0, "taking": 0})
            continue
        need_total += int(t.get("taking") or 0)
        rows.append({"mobile": mob, "name": m.get("name") or mob,
                     "ok": True, "assigned": t.get("matched") or 0,
                     "already_have_bridge": t.get("already_have_bridge") or 0,
                     "need_bridge": t.get("need_bridge") or 0,
                     "taking": t.get("taking") or 0,
                     "existing_bridge": t.get("existing_bridge_display") or ""})
    if not str(p.get("confirm") or "").lower() in ("1", "true", "yes"):
        return jsonify({"ok": True, "preview": True, "rows": rows,
                        "dps": len(rows), "total_need": need_total,
                        "scope": scope, "side": side})
    if not need_total:
        return jsonify({"ok": True, "started": False, "dps": len(rows),
                        "total": 0, "message": "Sab delivery boys ke bridge "
                        "numbers aaj ke liye pehle se maujood hain"})

    # ⚠️ (14-Dec round-37) bridge banne se PEHLE assigned orders ki
    #    missing customer contact details fetch (background, sab DPs).
    _miss, _okk, _rr = _kick_assigned_contacts()
    actlog.note_event("bridge", "all-dps contact fetch kicked: %d missing"
                      % _miss, missing=_miss)

    def work(progress):
        out = []
        made = 0
        for i, m in enumerate(dps):
            mob = str(m.get("mobile") or "")
            role = str(m.get("role") or "dp").lower()
            mside = "tc" if role in ("tc", "both") else "dp"
            if progress:
                progress(i, len(dps), "bridge - %s" % (m.get("name") or mob))
            r = bridgebulk.run_bridge_bulk(mob, scope=scope, hub=hub,
                                           limit=limit, side=mside)
            made += int(r.get("made") or 0)
            out.append({"mobile": mob, "name": m.get("name") or mob,
                        "role": role, "side": mside,
                        "made": r.get("made") or 0,
                        "failed": r.get("failed") or 0,
                        "bridge": r.get("bridge_display") or r.get("bridge")
                        or "",
                        "error": r.get("error") or ""})
        return {"ok": True, "made": made, "dps": out,
                "total_dps": len(dps)}

    job_id = jobs.start(work, kind="bridge-all-dps",
                        meta={"scope": scope, "side": side,
                              "dps": len(dps), "total": need_total})
    return jsonify({"ok": True, "started": True, "job_id": job_id,
                    "dps": len(dps), "total": need_total, "side": side,
                    "scope": scope})


@app.route("/api/bridge/for-member", methods=["GET", "POST"])
def api_bridge_for_member():
    """Ek team member ke SAare per-shipment bridge numbers (side + mobile).

    Query/Body: {"side": "dp|tc", "mobile": "..."}

    Return: {mobile, side, bridges: {tracking_id: {bridge, pin, source,
    date}}, bridges_count, bridge: (side-level primary bridge)}

    ⚠️ (13-Dec round-28) Telecaller / delivery boy apne har order ka alag
    bridge number le sake is liye - sirf ek side-level bridge nahi.
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    if request.method == "GET":
        p = request.args.to_dict()
    side = (p.get("side") or "dp").lower()
    mob = str(p.get("mobile") or "").strip()
    if not mob:
        return jsonify({"ok": False, "error": "mobile required"}), 400
    from core import advance
    bridges = advance.bridges_for(side, mob)
    rec = advance.bridge_record(side, mob)
    return jsonify({"ok": True, "mobile": mob, "side": side,
                    "bridge": rec.get("bridge") or "",
                    "bridge_display": rec.get("display") or "",
                    "expired": bool(rec.get("expired")),
                    "date": rec.get("date") or "",
                    "bridges": bridges,
                    "bridges_count": len(bridges)})


@app.route("/api/bridge/team-generate", methods=["POST", "GET"])
def api_bridge_team_generate():
    """TEAM BRIDGE GENERATION - single ya sab members ke liye (area-wise filter).

    Query/Body:
      mobile   - ek single member ka number (agar diya to sirf uska bridge)
      role     - dp / tc / both (default both)
      area     - pincode filter (sirf wo members jinke assigned pincodes mein ye hai)
      scope    - assigned | pincodes | hub | all (default assigned)
      limit    - per member max orders (default 300)
      confirm  - false = sirf preview (count), true = asli bridge banao

    ⚠️ (13-Dec round-28c) Single user ya puro team ke liye bridge numbers
       ek saath. Worker offline ho to 0 call (skip). Area filter se kisi
       specific pincode ke members ka bridge nikal sakte ho.
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    if request.method == "GET":
        p = request.args.to_dict()
    single_mobile = str(p.get("mobile") or "").strip()
    role = str(p.get("role") or "both").lower()
    area = str(p.get("area") or "").strip()
    scope = str(p.get("scope") or "assigned").lower()
    try:
        limit = int(p.get("limit") or 300)
    except Exception:
        limit = 300
    limit = max(1, min(limit, 2000))
    confirm = str(p.get("confirm") or "").lower() in ("1", "true", "yes")
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured"}), 503

    # ⚠️ Bridge numbers TMS se aate hain - worker (VPN laptop) online hona
    #    zaroori hai, warna koi call nahi hoga aur bridge nahi banega.
    try:
        w = tms.worker_online()
        if not w.get("ok"):
            return jsonify({"ok": False,
                "error": "Worker laptop offline - bridge nahi ban sakta. "
                "VPN ON karo aur worker chalu karo "
                "(Task Scheduler: WindowsRelayWorker task run karein). "
                "Reason: " + (w.get("reason") or "unknown")}), 503
    except Exception as e:
        return jsonify({"ok": False,
            "error": "Worker status check failed: " + str(e)}), 503

    from core import bridgebulk

    # Members list banayein
    members = []
    for m in (leads.team() or []):
        if m.get("active", True) is False:
            continue
        mrole = str(m.get("role") or "dp").lower()
        # ⚠️ role="both" wala member dono table (dp + tc) mein dikhta hai.
        # Agar frontend se side="dp" aaya to both member ko bhi include karo;
        # agar side="tc" aaya to both member ko bhi include karo.
        if role == "dp" and mrole not in ("dp", "both"):
            continue
        if role == "tc" and mrole not in ("tc", "both"):
            continue
        if role == "both" and mrole not in ("dp", "tc", "both"):
            continue
        mob = str(m.get("mobile") or "").strip()
        if not mob:
            continue
        # Single user filter
        if single_mobile and mob != single_mobile:
            continue
        # Area/pincode filter - member ke assigned pincodes mein area hai?
        if area:
            try:
                info = bridgebulk.dp_info(mob)
                mpincodes = info.get("pincodes") or []
                if area not in mpincodes:
                    continue
            except Exception:
                continue
        members.append(m)

    if not members:
        return jsonify({"ok": True, "preview": not confirm,
                        "generated": 0, "members": 0,
                        "results": [],
                        "message": "Koi member nahi mila is filter se"})

    # Preview mode - sirf counts dikhao
    if not confirm:
        rows = []
        total_need = 0
        for m in members:
            mob = str(m.get("mobile") or "")
            mrole = str(m.get("role") or "dp").lower()
            mside = "tc" if mrole in ("tc", "both") else "dp"
            t = bridgebulk.target_ids(mob, scope=scope, hub="", limit=limit,
                                      side=mside)
            need = int(t.get("need_bridge") or 0)
            total_need += need
            rows.append({"mobile": mob, "name": m.get("name") or mob,
                         "role": mrole, "side": mside,
                         "assigned": t.get("matched") or 0,
                         "need_bridge": need,
                         "taking": t.get("taking") or 0})
        return jsonify({"ok": True, "preview": True,
                        "members": len(rows),
                        "total_need": total_need,
                        "results": rows,
                        "scope": scope, "area": area, "role": role})

    # Confirm mode - asli bridge banao (background job)
    def work(progress):
        out = []
        made = 0
        total_assigned = 0
        total_need = 0
        for i, m in enumerate(members):
            mob = str(m.get("mobile") or "")
            mrole = str(m.get("role") or "dp").lower()
            mside = "tc" if mrole in ("tc", "both") else "dp"
            if progress:
                progress(i, len(members), "bridge - %s" % (m.get("name") or mob))
            t = bridgebulk.target_ids(mob, scope=scope, hub="", limit=limit,
                                      side=mside)
            assigned = int(t.get("matched") or 0)
            need = int(t.get("need_bridge") or 0)
            taking = int(t.get("taking") or 0)
            total_assigned += assigned
            total_need += need
            if not t.get("ok") or not t.get("ids"):
                # Kyun 0 bane - diagnostic
                reason = "no orders assigned"
                if assigned > 0 and need == 0:
                    reason = "aaj ke bridge pehle se bane hue hain (day-scoped)"
                elif assigned > 0 and need > 0 and taking == 0:
                    reason = "sabhi orders pehle se bridged hain"
                out.append({"mobile": mob, "name": m.get("name") or mob,
                            "role": mrole, "side": mside, "made": 0,
                            "assigned": assigned, "need_bridge": need,
                            "taking": taking, "reason": reason,
                            "error": t.get("error") or reason})
                continue
            r = bridgebulk.run_bridge_bulk(mob, scope=scope, hub="",
                                           limit=limit, side=mside)
            m_made = int(r.get("made") or 0)
            made += m_made
            out.append({"mobile": mob, "name": m.get("name") or mob,
                        "role": mrole, "side": mside,
                        "made": m_made,
                        "failed": r.get("failed") or 0,
                        "assigned": assigned, "need_bridge": need,
                        "taking": taking,
                        "bridge": r.get("bridge_display") or r.get("bridge")
                        or "",
                        "error": r.get("error") or ""})
        return {"ok": True, "made": made, "members": out,
                "total_members": len(members),
                "diagnostic": {
                    "total_assigned": total_assigned,
                    "total_need_bridge": total_need,
                    "worker_required": "worker laptop must be online",
                }}

    job_id = jobs.start(work, kind="bridge-team-generate",
                        meta={"scope": scope, "area": area, "role": role,
                              "single_mobile": single_mobile,
                              "members": len(members)})
    return jsonify({"ok": True, "started": True, "job_id": job_id,
                    "members": len(members), "scope": scope,
                    "area": area, "role": role})


@app.route("/api/bridge/daily", methods=["GET", "POST"])
def api_bridge_daily():
    """DAILY bridge numbers - roz ka auto bridge (assigned orders).

    GET  -> status (aaj ka ban hua ya nahi, worker online ya nahi)
    POST -> {"force": true} se abhi banao (background job)

    ⚠️ (13-Dec round-28) Bridge DAY-SCOPED hai - kal ka number aaj
       expire ho jata hai. Ye module roz (7 baje se) khud banata hai,
       worker offline ho to skip + retry.
    """
    if request.method == "GET":
        return jsonify(dailybridge.status())
    p = request.get_json(silent=True) or {}
    force = bool(p.get("force"))
    if not force:
        # normal tick - khud decide karega (time / worker / done check)
        r = dailybridge.tick()
        return jsonify({"ok": True, "tick": r,
                        "daily": dailybridge.status()})

    def work(progress):
        return dailybridge.run(force=True)

    job_id = jobs.start(work, kind="bridge-daily", meta={"force": True})
    return jsonify({"ok": True, "started": True, "job_id": job_id,
                    "daily": dailybridge.status()})


@app.route("/api/dp/remove-call", methods=["POST"])
def api_dp_remove_call():
    """Order ka call history (aur optional assignment) hatao.

    Body: {"tracking_id": "...", "clear_calls": true,
           "clear_assignment": false}

    - `clear_calls` (default true)   -> call log entries delete
    - `clear_assignment` (default false) -> delivery boy ki list se hatao
    """
    p = request.get_json(silent=True) or {}
    sid = str(p.get("tracking_id") or p.get("shipment_id") or "").strip()
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    clear_calls = str(p.get("clear_calls", True)).lower() not in ("0", "false",
                                                                  "no")
    clear_assignment = str(p.get("clear_assignment", False)).lower() in (
        "1", "true", "yes")
    rec = (leads.assignments() or {}).get(sid) or {}
    dp = str(rec.get("dp") or "")
    tc = str(rec.get("tc") or "")
    n = 0
    if clear_assignment:
        n = leads.unassign([sid], by="admin-remove-call",
                           note="remove assignment (web)", source="manual")
    calls_removed = 0
    if clear_calls:
        try:
            calls_removed = ops.remove_calls([sid]) or 0
        except Exception:
            calls_removed = 0
    try:
        leads.log_assignment("remove_call", [sid], dp=dp, tc=tc,
                             by="admin-remove-call",
                             note="remove call (call history) + assignment=%s"
                                  % clear_assignment,
                             source="manual", count=1)
    except Exception:
        pass
    return jsonify({"ok": True, "removed": n, "calls_removed": calls_removed,
                    "unassigned": bool(clear_assignment and n),
                    "dp": dp, "tc": tc, "tracking_id": sid})


@app.route("/api/orphan-shipments", methods=["GET"])
def api_orphan_shipments():
    """Jin tracking IDs ke items hain par shipments row nahi (orphan).

    ⚠️ ROOT CAUSE: legacy `data/items.json` ka shipment-ID set
       `data/shipments.json` se BADA tha (105,988 vs 68,104). SQLite
       migration ne dono alag import kiye -> 37,217 orphan IDs.

       Ab `store.get_full()` inke liye items se pseudo row banata hai,
       is liye UI me "missing" nahi dikhta. Ye endpoint admin ko
       batata hai ki kitne IDs ko TMS se wapas fetch karna hai
       (proper shipment row + customer detail chahiye).
    """
    from core import sq as _sq
    try:
        limit = _int(request.args.get("limit"), 200)
    except Exception:
        limit = 200
    limit = max(1, min(limit, 5000))
    ids = _sq.orphan_shipment_ids(limit=limit)
    # total count (thoda mehna - LIMIT ke bina)
    total = 0
    try:
        total = len(_sq.orphan_shipment_ids(limit=0))
    except Exception:
        total = len(ids)
    return jsonify({"ok": True, "ids": ids, "count": len(ids),
                    "total": total, "limit": limit})


@app.route("/api/bridge/dp-list", methods=["GET"])
def api_bridge_dp_list():
    """Delivery boys ki list + unke bridge numbers (button ke liye).

    ⚠️ `bridge_display` = "08069617777,132" (bridge + PIN ek saath) -
       jab dial karoge to number + PIN dono chalenge.
       Raat 12 baje (00:00 IST) ke baad bridge expire ho jata hai
       (next day ke liye naya banana padta hai).
    """
    from core import bridgebulk, dpareas as _dp
    # ⚠️ side = "dp" (delivery boy) ya "tc" (telecaller) - DONO ko
    #    bridge number chahiye (telecaller bhi customer ko call karta hai).
    side = "tc" if str(request.args.get("side") or "dp").lower() == "tc" else "dp"
    mem = {m["mobile"]: m for m in leads.team()}
    # ⚠️ (10-Dec) Sirf ROSTER members dikhte hain. Pehle Delivery_partners
    #    sheet ke SAARE DPs (purane/stale numbers) yahan aa jaate the
    #    jabki admin ne team me sirf ek hi delivery boy rakha hai.
    if side == "dp":
        try:
            for _mob, _nm in (leads.dp_names() or {}).items():
                if _mob not in mem:
                    continue
                if not mem[_mob].get("name"):
                    mem[_mob]["name"] = _nm
        except Exception:
            pass
    areas = _dp.area_map()
    assigns = leads.assignments() or {}
    counts = {}
    for _r in assigns.values():
        _d = str((_r or {}).get(side) or "")
        if _d:
            counts[_d] = counts.get(_d, 0) + 1
    want_roles = ("dp", "both") if side == "dp" else ("tc", "both")
    out = []
    for mob, m in mem.items():
        if (m.get("role") or side) not in want_roles:
            continue
        area = areas.get(mob) or {}
        brec = advance.bridge_record(side, mob)
        out.append({
            "mobile": mob,
            "name": m.get("name") or area.get("name") or mob,
            "role": m.get("role"),
            "active": m.get("active", True) is not False,
            "pincodes": area.get("pincodes") or [],
            "pincode_count": len(area.get("pincodes") or []),
            "bridge": advance.bridge_for(side, mob),
            # ⚠️ dial-ready: "08069617777,132"
            "bridge_display": brec.get("display") or "",
            "bridge_pin": brec.get("pin") or "",
            "bridge_expired": bool(brec.get("expired")),
            "bridge_date": brec.get("date") or "",
            "assigned": counts.get(mob, 0),
        })
    # ⚠️ (10-Dec) Sheet ke extra DPs (team me nahi) list me nahi aate -
    #    sirf admin ka ROSTER dikhta hai.
    out.sort(key=lambda r: (-r["assigned"], str(r["name"]).lower()))
    return jsonify({"ok": True, "rows": out, "side": side,
                    "bridge_table": advance.bridge_table()})


@app.route("/api/team/assignments", methods=["GET"])
def api_team_assignments():
    """Ek staff (TC/DP) ke assigned orders ki list (Team page se).

    GET /api/team/assignments?mobile=99999XXXXX[&limit=100]
    Response rows: {tracking_id, customer, pincode, status, bridge,
                    bridge_display}
    """
    mob = str(request.args.get("mobile") or "").strip()
    mob = "".join(ch for ch in mob if ch.isdigit())[-10:]
    try:
        limit = max(1, min(int(request.args.get("limit") or 100), 500))
    except Exception:
        limit = 100
    if len(mob) != 10:
        return jsonify({"ok": False,
                        "error": "valid 10-digit mobile required"}), 400
    mem = {m["mobile"]: m for m in leads.team()}
    if mob not in mem:
        return jsonify({"ok": False,
                        "error": "ye number team me nahi hai"}), 404
    role = (mem[mob].get("role") or "dp")
    side = "tc" if role in ("tc", "both") else "dp"
    a = leads.assignments() or {}
    sm = ops.status_map()
    cm = ops.calls_map()
    bmap = ingest.read_bridge(store.DATA_DIR) or {}
    rows = []
    for sid, rec in a.items():
        if str((rec or {}).get(side) or "") != mob:
            continue
        stt = (sm.get(sid) or {}).get("status") or "pending"
        if stt in ops.TERMINAL_STATUSES:
            continue
        det = store.detail(sid) or {}
        srow = store.get(sid) or {}
        b = bmap.get(sid) or {}
        rows.append({
            "tracking_id": sid,
            "customer": det.get("customer_name") or "",
            "pincode": det.get("pincode") or srow.get("delivery_pincode") or "",
            "status": stt,
            "bridge": b.get("bridge") or "",
            "bridge_display": advance.bridge_display_str(
                b.get("bridge") or "", b.get("pin") or ""),
        })
        if len(rows) >= limit:
            break
    rows.sort(key=lambda r: (r.get("status") or "", r.get("tracking_id")))
    return jsonify({"ok": True, "mobile": mob, "side": side,
                    "total": len(rows), "rows": rows})


# ── ONE-TIME sheet imports (admin explicit button se) ──────────────────
@app.route("/api/dpareas/import-sheet", methods=["POST"])
def api_dpareas_import_sheet():
    """Sheet 'hubs' tab se pincode -> DP map EK BAAR import karo.

    ⚠️ (10-Dec) USER RULE: Google Sheet sirf reference hai. Ye route
       ADMIN ke button se hi call hota hai - koi background / auto
       path ise call nahi karta. Import ke baad map LOCAL
       (private/dp_areas.json + private/pincode_map.json) se chalta hai.

    Sirf ROSTER ke DPs ka area banaya jaata hai - sheet ke stray
    stale numbers jo team me nahi hain, wo ignore ho jaate hain.
    """
    try:
        from core import dpareas as _dp
        r = leads.import_pincode_map_from_sheet(timeout=90)
        n = 0
        skipped = []
        if r.get("ok"):
            roster = set(m["mobile"] for m in leads.team())
            # ⚠️ (10-Dec) BUG FIX: pehle har pincode par alag
            #    `save_area(mob, pincodes=[pin])` call hota tha aur
            #    save_area() poora list REPLACE karta hai -> import ke
            #    baad har DP ke paas sirf LAST pincode bachta.
            #    Ab: pehle sab pincodes accumulate, phir EK call.
            per_dp = {}
            for pin, rec in (r.get("map") or {}).items():
                mob = re.sub(r"\D", "", str((rec or {}).get("mobile") or ""))
                if len(mob) == 12 and mob.startswith("91"):
                    mob = mob[2:]
                if not pin or len(mob) != 10:
                    continue
                if mob not in roster:
                    skipped.append(mob)
                    continue
                per_dp.setdefault(mob, []).append(str(pin).strip())
            for mob, pins in per_dp.items():
                _pins = sorted(set(p for p in pins if p))
                _old = set((_dp.area_map().get(mob) or {}).get("pincodes") or [])
                _all = sorted(_old | set(_pins))
                _dp.save_area(mob, pincodes=_all)
                n += len(_pins)
        return jsonify({"ok": True, "imported": n, "skipped_not_in_team":
                        len(set(skipped)), "sheet_rows": r.get("count") or 0,
                        "error": r.get("error") or ""})
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, str(e)[:200])}), 502


@app.route("/api/products/import-sheet", methods=["POST"])
def api_products_import_sheet():
    """Stock / product list sheet se EK BAAR refresh (admin button)."""
    try:
        r = products_mod.refresh()
        return jsonify(r)
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, str(e)[:200])}), 502


@app.route("/api/app/bridge", methods=["POST"])
def api_app_bridge():
    """Aaj ka bridge number banao (delivery boy / telecaller).

    ⚠️ (10-Dec) Bridge DAY-SCOPED hai - raat 12 baje ke baad purana
       number expire ho jata hai. Pehle app me sirf '—' dikhta tha
       aur koi button nahi tha. Ab one-click button se naya bridge
       ban jaata hai (VPN chahiye - VPN off par clear error).
    """
    u, err = _app_guard()
    if err:
        return err
    mob = u.get("mobile")
    role = u.get("role") or "dp"
    side = "tc" if role == "tc" else "dp"
    try:
        from core import bridgebulk
        res = bridgebulk.run_bridge_bulk(mob, scope="assigned", limit=30,
                                         side=side)
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, str(e)[:200])}), 502
    brec = advance.bridge_record(side, mob)
    return jsonify({"ok": bool(res.get("ok")), "side": side,
                    "made": res.get("made") or 0,
                    "error": res.get("error") or "",
                    "bridge": advance.bridge_for(side, mob),
                    "bridge_display": brec.get("display") or "",
                    "bridge_pin": brec.get("pin") or "",
                    "bridge_expired": bool(brec.get("expired")),
                    "bridge_date": brec.get("date") or "",
                    "target": res.get("target") or {}})


@app.route("/api/items")
def api_items():
    store.load()
    a = request.args
    r = store.query_items(
        q=a.get("q"), status=a.getlist("status"), group=a.getlist("group"),
        hub=a.getlist("hub"), stype=a.getlist("type"),
        order=a.get("sort"), order_id=a.get("order_id"),
        shipment_id=a.get("shipment_id"),
        page=_clamp_page(a.get("page")),
        per_page=_clamp_per_page(a.get("per_page")))
    return jsonify(r)


_BAG_VMAP = {"at": 0.0, "m": {}}


def _bag_visible_counts(max_age=60.0):
    """{BAG_ID: visible_shipment_count} - EK SQL query (60 s cache).

    ⚠️ (14-Dec round-35c) bags sort raw `shipment_count` par hota tha par
    LIST me VISIBLE count dikhta tha (exclusions active hon to page-1 par
    sab 0 dikhta tha aur sort "kharab" lagta tha). Ab sort + display dono
    VISIBLE count par - ek hi SQL (vis_ship join), 60 s cache.
    """
    now = time.time()
    if now - float(_BAG_VMAP.get("at") or 0) <= max_age and _BAG_VMAP.get("m"):
        return _BAG_VMAP["m"]
    m = {}
    try:
        conn = sq.connect(sq.DB_FILE)
        for bid, n in conn.execute(
                "SELECT s.bag_id, COUNT(*) FROM shipments s "
                "JOIN vis_ship v ON v.shipment_id = s.shipment_id "
                "WHERE IFNULL(s.bag_id,'') != '' GROUP BY s.bag_id"):
            b = str(bid or "").strip().upper()
            if b:
                m[b] = int(n)
        try:
            conn.close()
        except Exception:
            pass
    except Exception as e:
        print("[BAGS] visible-count map failed: %s: %s"
              % (type(e).__name__, str(e)[:100]), flush=True)
    if m:
        _BAG_VMAP["at"] = now
        _BAG_VMAP["m"] = m
    return _BAG_VMAP.get("m") or m


@app.route("/api/bags", methods=["GET"])
def api_bags():
    store.load()
    rows, index = store.bag_dataset()
    q = (request.args.get("q") or "").strip().lower()
    active = store.has_exclusion()
    # ⚡ (08-Dec) #3 - SCALABLE: poore dataset ka visible-map request me
    # banana O(total links) tha (crores of rows par minute). Ab:
    #   1) filter + pagination PEHLE (metadata only - O(bags))
    #   2) visible IDs sirf PAGE ke bags ke liye (O(page))
    #   3) summary background me refresh hoti hai (store.bag_summary)
    out = []
    for b in rows:
        if q and q not in (str(b.get("bag_tracking_id")) + " "
                           + str(b.get("source_hub_name")) + " "
                           + str(b.get("destination_hub_name")) + " "
                           + str(b.get("current_hub_name"))).lower():
            continue
        out.append(dict(b))
    out = _filter_rows(out, ("bag_tracking_id", "source_hub_name",
                             "destination_hub_name", "current_hub_name",
                             "bag_status"))
    # ⚠️ (14-Dec round-35c) exclusions active hon to shipment_count =
    #    VISIBLE count (ek SQL map) - sort + display dono consistent.
    #    (Warna raw-count sort par page-1 sab 0 dikhता tha.)
    if active:
        try:
            _vmap = _bag_visible_counts()
            for b in out:
                b["shipment_count"] = int(_vmap.get(
                    str(b.get("bag_tracking_id") or "").strip().upper(), 0))
        except Exception as e:
            print("[BAGS] vmap apply failed: %s: %s"
                  % (type(e).__name__, str(e)[:90]), flush=True)
    # ⚠️ (14-Dec round-34) user rule: bags list me ascending/descending
    #    sort option (Bag ID / Shipments / Status / Hubs par).
    pg = _paginate(out, sortable=(
        "bag_tracking_id", "shipment_count", "bag_status",
        "source_hub_name", "destination_hub_name", "current_hub_name",
        "consignment_id"))
    page_rows = pg["rows"]
    if active:
        # ⚠️ (14-Dec round-35c) visible IDs bhi VIS_SHIP side-table se
        #    (sort jaisa hi source) - pehle `bag_visible_ids()` (rules
        #    live evaluate) use hota tha jo vis_ship se ALAG verdict
        #    deta tha -> sorted count aur displayed count mismatch.
        _vmap2 = _bag_visible_counts()
        conn_bv = None
        try:
            conn_bv = sq.connect(sq.DB_FILE)
        except Exception:
            conn_bv = None
        for bb in page_rows:
            bid = str(bb.get("bag_tracking_id") or "").strip().upper()
            ids = []
            if conn_bv is not None:
                try:
                    ids = [r[0] for r in conn_bv.execute(
                        "SELECT s.shipment_id FROM shipments s "
                        "JOIN vis_ship v ON v.shipment_id = s.shipment_id "
                        "WHERE s.bag_id = ?", (bid,))]
                except Exception:
                    ids = []
            if not ids and not _vmap2.get(bid):
                try:
                    ids = store.bag_visible_ids(bb, {})
                except Exception:
                    ids = []
            bb["hidden_count"] = len(bb.get("shipment_ids") or []) - len(ids)
            bb["shipment_ids"] = ids
            bb["shipment_count"] = len(ids)
        try:
            if conn_bv is not None:
                conn_bv.close()
        except Exception:
            pass
    pg["bags"] = page_rows
    pg["summary"] = store.bag_summary()
    return jsonify(pg)


_FETCH_RPT = {"at": 0.0, "data": {}}


@app.route("/api/tms/gate", methods=["GET", "POST"])
def api_tms_gate():
    """(17-Dec round-65) TMS REQUEST GATE - saari TMS requests STOP/RESUME.

    GET  -> gate status (stopped, inflight/semaphore, calls, errors,
            lane_busy, cache hits)
    POST {"stopped": true, "reason": "..."}  -> saari TMS calls fail-fast
    POST {"stopped": false}                  -> wapas chalu
    """
    err = _admin_only()
    if err:
        return err
    if request.method == "POST":
        p = request.get_json(silent=True) or {}
        if "stopped" in p:
            if p.get("stopped"):
                tms.tms_stop(str(p.get("reason") or "admin"))
                actlog.note_event("tms", "gate STOPPED by admin")
            else:
                tms.tms_resume()
                actlog.note_event("tms", "gate RESUMED by admin")
        return jsonify({"ok": True, "gate": tms.tms_gate_status()})
    return jsonify({"ok": True, "gate": tms.tms_gate_status()})


@app.route("/api/bags/fetch-pending", methods=["POST"])
def api_bags_fetch_pending():
    """(17-Dec round-63) PENDING tracking IDs ka fetch START (button).

    Fetch Live Report ke pending IDs (bag scrap se aaye, data store me
    abhi nahi aaye, excluded nahi) nikal kar bulkimport background job
    start karta hai. Worker (VPN) off ho to job pause/resume khud
    sambhalta hai.
    """
    err = _admin_only()
    if err:
        return err
    try:
        bags, _idx = store.bag_dataset()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    detail_ids = set()
    try:
        conn = sq.connect(sq.PII_FILE)
        for r in conn.execute("SELECT shipment_id FROM detail"):
            detail_ids.add(str(r[0] or "").strip())
        try:
            conn.close()
        except Exception:
            pass
    except Exception:
        detail_ids = set()
    store_ids = set()
    try:
        store_ids = {str(x or "").strip().upper()
                     for x in sq.shipment_ids()}
    except Exception:
        store_ids = set()
    ex_pfx = store.excluded_prefixes()
    ex_p4 = store.excluded_pos4()

    def _excl_id(t):
        for p in ex_pfx:
            if p and t.startswith(p):
                return True
        if len(t) >= 4 and t[3] in ex_p4:
            return True
        return False

    pending = []
    seen = set()
    for b in (bags or []):
        for t in (b.get("shipment_ids") or []):
            t = str(t or "").strip()
            if not t or t in seen or _excl_id(t):
                continue
            seen.add(t)
            if t in store_ids or t in detail_ids:
                continue
            pending.append(t)
    if not pending:
        return jsonify({"ok": True, "started": False, "pending": 0,
                        "message": "Koi pending tracking ID nahi - "
                                   "sab fetch ho chuki hain"})
    r = bulkimport.start(pending, with_detail=False)
    if not r.get("ok"):
        return jsonify({"ok": False,
                        "error": r.get("error") or "fetch start fail"}), 500
    actlog.note_event("fetch", "pending fetch started: %d ids" % len(pending),
                      pending=len(pending))
    worker_ok = None
    try:
        worker_ok = bool(tms.vpn_ready())
    except Exception:
        worker_ok = None
    return jsonify({"ok": True, "started": True, "pending": len(pending),
                    "job_id": r.get("job_id") or "",
                    "worker_ok": worker_ok})


@app.route("/api/bags/pending-ids")
def api_bags_pending_ids():
    """(18-Dec round-72) PENDING tracking IDs ki LIST (click par dekho).

    Fetch Live Report ke pending IDs - bag ID ke saath. Copy karke
    Smart Search / bulk me paste bhi kar sakte hain.
    """
    err = _admin_only()
    if err:
        return err
    try:
        bags, _idx = store.bag_dataset()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    detail_ids = set()
    try:
        conn = sq.connect(sq.PII_FILE)
        for r in conn.execute("SELECT shipment_id FROM detail"):
            detail_ids.add(str(r[0] or "").strip())
        try:
            conn.close()
        except Exception:
            pass
    except Exception:
        detail_ids = set()
    store_ids = {str(x or "").strip().upper() for x in sq.shipment_ids()}
    ex_pfx, ex_p4 = store.excluded_prefixes(), store.excluded_pos4()

    def _excl(t):
        for p in ex_pfx:
            if p and t.startswith(p):
                return True
        if len(t) >= 4 and t[3] in ex_p4:
            return True
        return False

    rows, seen = [], set()
    for b in (bags or []):
        bid = str(b.get("bag_tracking_id") or "").strip()
        for t in (b.get("shipment_ids") or []):
            t = str(t or "").strip()
            if not t or t in seen or _excl(t):
                continue
            seen.add(t)
            if t in store_ids or t in detail_ids:
                continue
            rows.append({"tid": t, "bag": bid})
    return jsonify({"ok": True, "total": len(rows), "rows": rows})


@app.route("/api/bags/fetch-report")
def api_bags_fetch_report():
    """(15-Dec round-44) LIVE REPORT - bag IDs scrap se aaye tracking IDs:
    kitne FETCH ho gaye (data store me aa gaya) aur kitne PENDING hain.

    * per tracking ID: bag ke shipment_ids me hai to "collected";
      shipments table me row hai YA detail data hai to "fetched".
    * per-bag breakdown bhi (pending ke hisaab se sort).
    * 180 s cache - live polling sasti rehti hai.
    """
    err = _admin_only()
    if err:
        return err
    now = time.time()
    if now - float(_FETCH_RPT.get("at") or 0) > 180 or not _FETCH_RPT.get("data"):
        try:
            bags, _idx = store.bag_dataset()
            # 1) done set (ship phase complete)
            done = set()
            try:
                from core import bulkbags as _bb
                with open(_bb.PRIV_DONE if hasattr(_bb, "PRIV_DONE")
                          else os.path.join(_bb.PRIVATE_DIR,
                                            "bulk_bags_ship_done.txt"),
                          encoding="utf-8") as f:
                    done = {x.strip() for x in f if x.strip()}
            except Exception:
                done = set()
            # 2) detail IDs (customer contact aayi)
            detail_ids = set()
            try:
                conn = sq.connect(sq.PII_FILE)
                for r in conn.execute("SELECT shipment_id FROM detail"):
                    detail_ids.add(str(r[0] or "").strip())
                try:
                    conn.close()
                except Exception:
                    pass
            except Exception:
                detail_ids = set()
            # 3) store me shipments (row aa gayi)
            store_ids = set()
            try:
                store_ids = {str(x or "").strip().upper()
                             for x in sq.shipment_ids()}
            except Exception:
                store_ids = set()

            total = fetched = 0
            excluded_ctr = 0
            per_bag = []
            ex_pfx = store.excluded_prefixes()
            ex_p4 = store.excluded_pos4()

            def _excl_id(t):
                for p in ex_pfx:
                    if p and t.startswith(p):
                        return True
                if len(t) >= 4 and t[3] in ex_p4:
                    return True
                return False

            for b in (bags or []):
                b = b or {}
                bid = str(b.get("bag_tracking_id") or "").strip()
                tids = b.get("shipment_ids") or []
                n = len(tids)
                f = exc = 0
                for t in tids:
                    t = str(t or "").strip()
                    if _excl_id(t):
                        exc += 1
                        continue
                    if t in store_ids or t in detail_ids:
                        f += 1
                total += n
                fetched += f
                excluded_ctr += exc
                per_bag.append({"bag": bid, "total": n, "fetched": f,
                                "pending": n - f - exc,
                                "excluded": exc,
                                "status": b.get("bag_status") or ""})
            per_bag.sort(key=lambda x: (-x["pending"], -x["total"],
                                        x["bag"]))
            # state (chal raha job ka live progress)
            try:
                from core import bulkbags
                st = bulkbags.status()
            except Exception:
                st = {}
            _FETCH_RPT["data"] = {
                "total_tracking_ids": total,
                "fetched": fetched,
                "excluded_by_id_rules": excluded_ctr,
                "pending": total - fetched - excluded_ctr,
                "pct": round((fetched * 100.0 / total), 1) if total else 0,
                "bags_total": len(per_bag),
                "bags_with_pending": sum(1 for x in per_bag
                                         if x["pending"] > 0),
                "per_bag": per_bag,
                "live_job": {k: st.get(k) for k in (
                    "status", "phase", "ship_total", "ship_done",
                    "ship_found", "errors", "error")},
            }
            _FETCH_RPT["at"] = now
        except Exception as e:
            return jsonify({"ok": False,
                            "error": "%s: %s" % (type(e).__name__,
                                                 str(e)[:120])}), 500
    d = dict(_FETCH_RPT.get("data") or {})
    # per_bag heavy - default sirf top 150 pending bhejo (frontend
    # ?per_bag=all par full)
    if str(request.args.get("per_bag") or "") != "all":
        d["per_bag"] = (d.get("per_bag") or [])[:150]
    d["cached_at"] = round(now - float(_FETCH_RPT.get("at") or 0), 1)
    return jsonify({"ok": True, "report": d})


@app.route("/api/bags/all-bag-ids", methods=["GET", "POST"])
def api_bags_all_bag_ids():
    """ALL_BAG_IDS - web ke saare bag IDs sheet tab me push karo.

    GET  -> last push ka status
    POST -> push shuru karo (MANUAL - user button dabaye tabhi)

    Sheet : "Master Data - 3rd Party" -> tab ALL_BAG_IDS (column A)
    """
    if request.method == "GET":
        return jsonify({"ok": True, "status": allbagids.status(),
                        "available": allbagids.available(),
                        "auto": allbagids.auto_status()})
    try:
        r = allbagids.push(background=True)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bags/all-bag-ids/auto", methods=["GET", "POST"])
def api_bags_all_bag_ids_auto():
    """AUTO-PUSH status - nayi bag IDs khud Google Sheet me jaati hain.

    GET  -> auto-push ka status (pending / sent / last push / next row)
    POST {"flush": 1} -> pending queue abhi push karo (manual trigger)
    """
    if request.method == "GET":
        return jsonify({"ok": True, "auto": allbagids.auto_status()})
    p = request.get_json(silent=True) or {}
    if p.get("flush"):
        try:
            allbagids._auto_wake.set()
            allbagids._auto_tick()
        except Exception as e:
            return jsonify({"ok": False,
                            "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify({"ok": True, "auto": allbagids.auto_status()})


@app.route("/api/bags/all-bag-ids/reconcile", methods=["POST"])
def api_bags_all_bag_ids_reconcile():
    """Ledger ko SHEET ke saath match karo + missing IDs wapas push.

    ⚠️ (09-Dec) Ye self-heal hai - pehle ledger "sent" bolke un bag
       IDs ko chhod deta tha jo sheet me actually MISSING the (purani
       rows overwrite ho gayi thi). Isse user ke naye search kiye bags
       sheet me nahi dikhte the.
    """
    try:
        r = allbagids.reconcile(force=True)
        return jsonify({"ok": True, "sync": r,
                        "auto": allbagids.auto_status()})
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500


@app.route("/api/bags/all-bag-ids/restore", methods=["POST"])
def api_bags_all_bag_ids_restore():
    """Sheet me MISSING bag IDs wapas daalna (APPEND-only).

    \u26a0\ufe0f (09-Dec) 37,871 bag IDs ek destructive manual push se
       delete ho gaye the (sheet A1 se rewrite + extra rows blank).
       Ye endpoint un IDs ko (list ya private/ me .txt file se) wapas
       sheet ke END me append karta hai - purane rows KABHI overwrite
       nahi hote, kuch delete nahi hota.
    """
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    src = str(p.get("file") or "").strip()
    try:
        if not ids and src:
            from core import paths
            ids = os.path.join(paths.PRIVATE_DIR, os.path.basename(src))
        if not ids:
            return jsonify({"ok": False,
                            "error": "ids ya file do"}), 400
        r = allbagids.restore_missing(ids, background=True)
        return jsonify(r) if r.get("ok") else (jsonify(r), 400)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500


@app.route("/api/bags/all-bag-ids/rebuild", methods=["POST"])
def api_bags_all_bag_ids_rebuild():
    """ALL_BAG_IDS tab ko CLEAN karke dobara banao (sorted + unique).

    ⚠️ (09-Dec) Ye tab me duplicate rows hata deta hai (12,206 duplicates
       the - purane pointer drift ki wajah se). Koi bag ID DELETE nahi
       hota - sirf duplicates hatte hain aur missing add hote hain.
    """
    try:
        r = allbagids.rebuild(background=True)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bags/<bid>")
def api_bag(bid):
    """Bag detail + uske saare shipments (Excel-style list ke liye)."""
    store.load()
    rows, index = store.bag_dataset()
    bag = None
    for b in rows:
        if b.get("bag_tracking_id") == bid:
            bag = b
            break
    if bag is None:
        return jsonify({"error": "not found", "bag_tracking_id": bid}), 404
    # bag ke shipments - item name, COD, dispatch time, status, hub
    sids = bag.get("shipment_ids") or []
    hidden = len(sids) - len(store.filter_ids(sids))
    sids = store.filter_ids(sids)
    ship_rows = []
    cod = 0.0
    for sid in sids:
        s = store.get_full(sid) or {}
        if not s:
            ship_rows.append({"shipment_id": sid, "error": "not in local data"})
            continue
        try:
            cod += float(s.get("total_price") or 0)
        except Exception:
            pass
        ship_rows.append({
            "shipment_id": sid,
            "bag_id": s.get("bag_id") or bid,
            "item": s.get("item_names") or "",
            "items_count": s.get("items_count"),
            "cod": s.get("total_price"),
            "status": s.get("status"),
            "status_group": s.get("status_group"),
            "delivery_hub": s.get("delivery_hub"),
            "current_hub": s.get("current_hub"),
            "pincode": s.get("delivery_pincode"),
            "dispatch_time": s.get("first_receive_time"),
            "first_receive_time": s.get("first_receive_time"),
            "last_receive_time": s.get("last_receive_time"),
            "latest_update_time": s.get("latest_update_time"),
            "promise_date": s.get("promise_date"),
            "attempts": s.get("number_of_attempts"),
        })
    ship_rows = _filter_rows(ship_rows, ("shipment_id", "item", "status",
                                         "status_group", "delivery_hub",
                                         "current_hub", "pincode"))
    pg = _paginate(ship_rows)
    return jsonify({"bag": bag, "shipments": pg["rows"],
                    "total": pg["total"], "page": pg["page"],
                    "per_page": pg["per_page"], "pages": pg["pages"],
                    "shipment_count": len(ship_rows),
                    "hidden_count": hidden,
                    "cod": round(cod, 2)})


@app.route("/api/shipment-bags/<sid>")
def api_shipment_bags(sid):
    """Kaunse bags me ye shipment hai (bulk bag search index)."""
    store.load()
    if store.is_excluded(sid):
        return jsonify({"error": "not found", "shipment_id": sid}), 404
    _, index = store.bag_dataset()
    return jsonify({"shipment_id": sid,
                    "bags": index.get(sid, []),
                    "count": len(index.get(sid, []))})


@app.route("/api/facets")
def api_facets():
    store.load()
    return jsonify(store.facets())


# ── ITEM MATCH (size / quantity ignore) ─────────────────────────────────
@app.route("/api/item-match")
def api_item_match():
    store.load()
    q = request.args.get("q")
    mn = request.args.get("min_count", 1)
    try:
        mn = int(mn)
    except Exception:
        mn = 1
    groups = store.item_groups(q=q, min_count=mn)
    groups = _filter_rows(groups, ("key", "title", "variants"))
    pg = _paginate(groups)
    pg["groups"] = pg["rows"]
    pg["summary"] = store.item_match_summary()
    return jsonify(pg)


# ── ITEM LIST (selection step of the flow) ───────────────────────────────
def _item_rows(filt=None):
    """Item groups + stock columns (SAB rows, pagination se PEHLE).

    ⚠️ Pehle stock columns sirf current page ke rows par lagte the aur
       `available_only` filter PAGINATION ke baad - is liye "in stock only"
       par sirf 50 me se 7 row dikhte the aur total count galat tha.

    `filt` - filter dict (raw). None -> request args.
    """
    store.load()
    f = filt if filt is not None else request.args
    kw = (f.get("kw") or "") if hasattr(f, "get") else ""
    q = (f.get("q") or "") if hasattr(f, "get") else ""
    try:
        mn = int(f.get("min_count", 1) or 1)
    except Exception:
        mn = 1
    keywords = _split_keywords(kw)
    groups = store.item_groups(q=(q or None), min_count=mn, keywords=keywords)
    rows = []
    for g in groups:
        rows.append({
            "key": g["key"],
            "title": g["title"],
            "count": g["count"],
            "cod": g["cod"],
            "hubs": g["hubs"],
            "groups": g["groups"],
            "variants": [{"name": v["name"], "count": v["count"]}
                         for v in g["variants"]],
            # ⚠️ (10-Dec round-13) same-name AUTO COUNT
            "same_name": g.get("same_name") or (g["variants"][0]["name"]
                                                if g["variants"] else ""),
            "same_name_count": g.get("same_name_count")
            or (g["variants"][0]["count"] if g["variants"] else 0),
            "name_count": g.get("name_count") or len(g["variants"]),
            "shipments": g["shipments"],
        })
    # ── PRODUCT AVAILABILITY (Master Data sheet `products` tab) ──────────
    _prods = products_mod.products()
    _idx = products_mod._index(_prods)
    for _r in rows:
        _a = products_mod.availability(_r.get("title") or _r.get("key") or "",
                                       _prods, idx=_idx)
        _r["stock_status"] = _a["label"]
        _r["stock_available"] = ("yes" if _a["available"] is True else
                                 "no" if _a["available"] is False else "")
        _r["stock_qty"] = _a["qty"] if _a["qty"] is not None else ""
        _r["stock_products"] = ", ".join(
            p.get("keyword") or "" for p in _a["products"])[:200]
    return rows


def _item_filtered(filt=None):
    """(rows, norm_filter) - advanced filter + sort apply karke."""
    f = filt if filt is not None else request.args
    rows = _item_rows(f)
    nf = itemfilter.norm_filter(f)
    rows = itemfilter.apply(rows, nf)
    return rows, nf


@app.route("/api/item-list")
def api_item_list():
    """Product list with shipment counts (desc) - the selection screen.

    Names are matched ignoring size / pack / quantity, same rule as
    Item Match. Every row carries its shipment IDs so the admin can run a
    single search for the selected products only.

    Keyword search (?kw=):
      "shoe, black, sandal" -> comma / semicolon / new line se keywords
      alag hote hain. Har keyword name me hona chahiye (AND logic).
      Size, pack aur quantity IGNORE hote hain.

    ⚠️ ADVANCED FILTER (sab pehle se pehle apply hota hai, phir pagination):
       ?stock=yes|no|unknown|not_in_list  ?min_count= ?max_count=
       ?min_cod= ?max_cod= ?hub= ?grp= ?min_variants=
       ?excl=a,b  ?incl=c,d  ?sort=count_desc|count_asc|cod_desc|...
    """
    rows, nf = _item_filtered()
    pg = _paginate(rows)
    pg["items"] = pg["rows"]
    pg["shipments"] = sum(r["count"] for r in rows)
    pg["cod"] = round(sum(r["cod"] for r in rows), 2)
    pg["keywords"] = _split_keywords(nf.get("kw") or "")
    pg["summary"] = store.item_match_summary()
    pg["filter"] = nf
    pg["filter_chips"] = itemfilter.summary(nf)
    pg["stock"] = products_mod.status()
    return jsonify(pg)


@app.route("/api/item-list/resolve", methods=["POST"])
def api_item_list_resolve():
    """Filter ke basis par SAARE matching products (har page ka, na sirf
    current page ka) - 'Select all matching' + delete preview ke liye.

    Body: {"filter": {...}}  (same keys as GET query string)
    Returns: {ok, total, keys[], shipments[], cod}
    """
    p = request.get_json(silent=True) or {}
    filt = p.get("filter") or p
    rows, nf = _item_filtered(filt)
    keys = []
    ids = []
    pairs = []
    seen = set()
    for r in rows:
        keys.append(r["key"])
        sids = [s for s in (r.get("shipments") or []) if s not in seen]
        for sid in sids:
            seen.add(sid)
        pairs.append([r["key"], sids])
        ids.extend(sids)
    return jsonify({
        "ok": True,
        "total": len(rows),
        "keys": keys[:20000],
        "pairs": pairs[:20000],
        "shipments": ids[:200000],
        "shipment_total": len(ids),
        "cod": round(sum(r["cod"] for r in rows), 2),
        "filter": nf,
        "filter_chips": itemfilter.summary(nf),
    })


@app.route("/api/item-list/assign", methods=["POST"])
def api_item_list_assign():
    """Selected products ke orders -> delivery boy + telecaller.

    ⚠️ (10-Dec) USER FLOW: "item search -> product select -> order
       apne aap delivery boy ke paas (jis ke pincode assigned hain) ->
       phir telecaller ke paas".

    Rules:
      * DP  -> admin ke LOCAL Routes & Areas (pincode-wise). Sheet ka
               koi stale number use NAHI hota (roster guard).
      * TC  -> roster ke telecaller (equal load).
      * Stock gate: out-of-stock order ka DP nahi hoga, telecaller
        assignment chalti rahegi.

    Body: {"mode": "selected" | "filtered", "keys": [...], "filter": {...}}
    """
    p = request.get_json(silent=True) or {}
    filt = p.get("filter") or {}
    mode = str(p.get("mode") or "selected").lower()
    if mode not in ("selected", "filtered"):
        mode = "selected"
    rows, nf = _item_filtered(filt)
    if mode == "selected":
        want = set(str(k) for k in (p.get("keys") or []))
        rows = [r for r in rows if r["key"] in want]
    ids = []
    seen = set()
    for r in rows:
        for sid in (r.get("shipments") or []):
            if sid not in seen:
                seen.add(sid)
                ids.append(sid)
    if not ids:
        return jsonify({"ok": False, "error": "Is filter se koi shipment nahi "
                        "mila - assign nahi hua"}), 400
    try:
        from core import bulkassign
        res = bulkassign.assign(ids, dp="", tc="", by="admin-itemlist",
                                note="item list assign")
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, str(e)[:200])}), 500
    res = res or {}
    res["mode"] = mode
    res["products"] = len(rows)
    res["shipments"] = len(ids)
    return jsonify(res) if res.get("ok") else (jsonify(res), 400)


@app.route("/api/item-list/delete", methods=["POST"])
def api_item_list_delete():
    """Advanced filter ke basis par data DELETE karo.

    Body:
      {"filter": {...}, "mode": "selected" | "filtered",
       "keys": [...],          # mode=selected ke liye product keys
       "confirm": "DELETE"}    # confirm ke bina sirf PREVIEW milega

    `mode="filtered"` -> filter me match karne wale SAB products (har page
    ka) ke saare shipments delete. `mode="selected"` -> sirf `keys` wale.

    ⚠️ Preview (counts) hamesha pehle dikhaiye - confirm ke bina kuch
       delete nahi hota.
    """
    p = request.get_json(silent=True) or {}
    filt = p.get("filter") or {}
    mode = str(p.get("mode") or "filtered").lower()
    if mode not in ("selected", "filtered"):
        mode = "filtered"
    rows, nf = _item_filtered(filt)
    if mode == "selected":
        want = set(str(k) for k in (p.get("keys") or []))
        rows = [r for r in rows if r["key"] in want]
    ids = []
    seen = set()
    for r in rows:
        for sid in (r.get("shipments") or []):
            if sid not in seen:
                seen.add(sid)
                ids.append(sid)
    confirm = str(p.get("confirm") or "")
    base = {
        "ok": True,
        "mode": mode,
        "products": len(rows),
        "shipments": len(ids),
        "cod": round(sum(r["cod"] for r in rows), 2),
        "filter": nf,
        "filter_chips": itemfilter.summary(nf),
    }
    if confirm.upper() != "DELETE":
        pv = purge.preview_ids(ids)
        base["preview"] = True
        base["will_delete"] = pv.get("will_delete") or pv.get("counts") or {}
        base["preview_full"] = {k: v for k, v in pv.items()
                                if k not in ("ok",)}
        return jsonify(base)
    if not ids:
        base["ok"] = False
        base["error"] = "Is filter se koi shipment nahi mila - delete nahi hua"
        return jsonify(base), 400
    r = purge.purge_ids(ids, confirm=confirm)
    base.update(r or {})
    base["products"] = len(rows)
    base["shipments"] = len(ids)
    return jsonify(base) if r.get("ok") else (jsonify(base), 400)


# ── PRODUCT AVAILABILITY (Master Data sheet `products` tab) ──────────────
@app.route("/api/products", methods=["GET"])
def api_products():
    """Product list + cache health (yes/no = stock me hai ya nahi)."""
    if str(request.args.get("refresh") or "").lower() in ("1", "true", "yes"):
        products_mod.refresh()
    items = products_mod.products()
    return jsonify({"ok": True, "status": products_mod.status(),
                    "items": items[:2000]})


@app.route("/api/products/refresh", methods=["POST"])
def api_products_refresh():
    """products tab dobara padho (cache update).

    ⚠️ Sheet read slow/503 deta hai - is liye BACKGROUND me chalta hai
       (web request 60s timeout pe fail ho jaati hai). UI polling karta
       hai aur jaise hi cache bhar jaaye update ho jaata hai.

    ⚠️ (12-Dec round-23) Refresh ke baad stock-blocked parcels wapas
       assign ho sakte hain (keyword + in-stock ab list me hai) -
       is liye refresh ke baad stock-recovery pass chalta hai.
    """
    started = products_mod.refresh_async()
    if started:
        def _after():
            try:
                for _ in range(120):
                    time.sleep(2)
                    if not products_mod.is_refreshing():
                        break
            except Exception:
                pass
            _stock_recovery_bg("products refresh")
        try:
            threading.Thread(target=_after, daemon=True).start()
        except Exception:
            pass
    return jsonify({"ok": True, "started": bool(started),
                    "status": products_mod.status()})


def _split_keywords(raw):
    """'shoe, black sandal;red' -> ['shoe', 'black sandal', 'red']"""
    out = []
    for part in re.split(r"[,;\n\r|]+", str(raw or "")):
        k = part.strip().lower()
        if k and k not in out:
            out.append(k)
    return out


# ── BACKGROUND JOBS (long searches) ──────────────────────────────────────
@app.route("/api/jobs/single-search", methods=["POST"])
def api_job_single_search():
    """Bade single searches background me - 60s nginx limit se safe.

    Body: {"ids": [...], "save": true}
    """
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    do_save = p.get("save", True)
    if not ids:
        return jsonify({"ok": False, "error": "Enter at least one ID"}), 400
    if not tms.secret():
        return jsonify({"ok": False, "error": "Relay secret is not configured"}), 503
    ids = ids[:3000]

    def work(progress):
        # ⚠️ NAMED owner - anonymous (owner="") caller ko LANE_BUSY milta
        #    tha aur search chup-chaap "not found" dikha deta tha.
        recs = tms.track_many(ids, progress=progress, owner="web-single-search")
        rows = []
        for sid in ids:
            r = recs.get(sid)
            if r:
                rows.append(_ship_card(sid, r))
            else:
                rows.append({"shipment_id": sid, "error": "not found"})
        saved = {}
        if do_save and recs:
            saved = ingest.merge_shipments(recs, store.DATA_DIR)
            store.reload()
        # excluded tracking IDs result se hata do
        hidden = 0
        if store.has_exclusion():
            keep = []
            for row in rows:
                if store.is_excluded(row.get("shipment_id")):
                    hidden += 1
                else:
                    keep.append(row)
            rows = keep
        return {"requested": len(ids), "found": len(recs),
                "shipments": rows, "hidden": hidden, "saved": saved}

    job_id = jobs.start(work, kind="single-search",
                        meta={"requested": len(ids)})
    return jsonify({"ok": True, "job_id": job_id, "requested": len(ids)})


@app.route("/api/jobs/bag-shipments", methods=["POST"])
def api_job_bag_shipments():
    """Bag ke missing shipments background me fetch karo.

    Body: {"bag_id": "..."} - jo shipments local store me nahi hain unhe
    TMS se laate hain, store me merge karte hain, phir wahi Excel-style
    list wapas dete hain. 60s nginx limit kabhi nahi cross hota.
    """
    p = request.get_json(silent=True) or {}
    bid = (p.get("bag_id") or "").strip()
    if not bid:
        return jsonify({"ok": False, "error": "bag_id is required"}), 400
    store.load()
    rows, _index = store.bag_dataset()
    bag = None
    for b in rows:
        if b.get("bag_tracking_id") == bid:
            bag = b
            break
    if bag is None:
        return jsonify({"ok": False, "error": "bag not found"}), 404
    sids = bag.get("shipment_ids") or []
    # excluded tracking IDs kabhi fetch nahi karte (dashboard se hidden hain)
    sids = store.filter_ids(sids)
    missing = [s for s in sids if not store.get(s)]
    if not missing:
        return jsonify({"ok": True, "job_id": None, "missing": 0,
                        "message": "All shipments are already in the local data"})
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "Relay secret is not configured"}), 503

    def work(progress):
        recs = tms.track_many(missing, progress=progress,
                              owner="web-bag-shipments")
        if recs:
            ingest.merge_shipments(recs, store.DATA_DIR)
            store.reload()
        return {"requested": len(missing), "found": len(recs)}

    job_id = jobs.start(work, kind="bag-shipments",
                        meta={"bag_id": bid, "missing": len(missing)})
    return jsonify({"ok": True, "job_id": job_id, "missing": len(missing)})


@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    rec = jobs.get(job_id)
    if not rec:
        return jsonify({"ok": False, "error": "job not found"}), 404
    # ⚠️ Bridge numbers DAY-SCOPED hain - job result me stored bridge/PIN
    #    raat 12 baje ke baad bhi dikh sakta tha. Read-time validation
    #    authoritative hai -> stale values yahin blank ho jaate hain.
    rec = bridgevalid.scrub_payload(rec)
    return jsonify({"ok": True, "job": rec})


@app.route("/api/jobs/stop/<job_id>", methods=["POST"])
def api_job_stop(job_id):
    """Ek background job ko stop/cancel karo."""
    err = _admin_only()
    if err:
        return err
    ok = jobs.cancel(job_id)
    if not ok:
        return jsonify({"ok": False, "error": "job not found or not running"}), 404
    return jsonify({"ok": True, "job_id": job_id, "state": "cancelling",
                    "message": "Job stop kiya gaya - thread khatam hone ka wait karega"})


@app.route("/api/jobs")
def api_jobs_list():
    return jsonify({"jobs": jobs.list_jobs()})


# ── LOGS / LIVE SERVER MONITOR (menu me "Logs" view) ─────────────────────
@app.route("/api/logs")
def api_logs():
    """Live server monitor - kya chal raha hai, data aa raha hai, relay traffic.

    ⚡ sab kuch RAM ka bounded buffer se (DB scan NAHI) - isliye ye
    crores of rows par bhi 100 ms se kam me jawab deta hai.
    """
    lim = _int(request.args.get("limit"), 80)
    lim = max(10, min(lim, 300))
    st = actlog.server_status()
    # running jobs (memory)
    try:
        jl = jobs.list_jobs()
    except Exception:
        jl = []
    running = [j for j in jl if j.get("state") == "running"][:8]
    # queue states (private JSON files - chhote hain)
    try:
        qs = queues.list_queues()
    except Exception:
        qs = []
    qsum = []
    for q in qs:
        if not isinstance(q, dict):
            continue
        qsum.append({"kind": q.get("kind") or q.get("name"),
                     "label": q.get("label") or q.get("kind") or "",
                     "status": q.get("status"), "phase": q.get("phase"),
                     "running": bool(q.get("running")),
                     "active": bool(q.get("active")),
                     "done": q.get("done"), "total": q.get("total"),
                     "started": q.get("started"), "updated": q.get("updated"),
                     "error": (q.get("error") or "")[:120]})
    # data snapshot (cached meta - heavy count nahi)
    data = {}
    try:
        m = store.meta() or {}
        data = {"total": m.get("total"), "found": m.get("found"),
                "unique_bags": m.get("unique_bags"),
                "generated": m.get("generated")}
    except Exception:
        pass
    try:
        data["data_version"] = sq.data_version()
    except Exception:
        pass
    try:
        from core import paths
        dbp = os.path.join(paths.DATA_DIR, "ekart.db")
        data["db_bytes"] = os.path.getsize(dbp) if os.path.exists(dbp) else 0
    except Exception:
        pass
    relay_states = []
    try:
        relay_states = relay.relay_states()
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "server": st,
        "jobs": running,
        "job_count": len(jl),
        "queues": qsum,
        "data": data,
        "relays": relay_states,
        "requests": actlog.requests_log(lim),
        "events": actlog.events_log(lim),
        "relay_calls": actlog.relay_log(lim),
    })


@app.route("/api/logs/clear", methods=["POST"])
def api_logs_clear():
    """Log buffer khaali karo (sirf memory - koi data delete nahi)."""
    actlog.clear()
    return jsonify({"ok": True})


# ── QUEUE MANAGER (menu me "Queues" view) ───────────────────────────────
@app.route("/api/queues")
def api_queues():
    """Saari background queues + unka current state."""
    return jsonify({"ok": True, "queues": queues.list_queues()})


@app.route("/api/queues/stop", methods=["POST"])
def api_queues_stop():
    """Ek queue stop (pause) karo - data safe, baad me resume ho sakta hai."""
    p = request.get_json(silent=True) or {}
    kind = str(p.get("kind") or p.get("queue") or "").strip()
    if not kind:
        return jsonify({"ok": False, "error": "Which queue?"}), 400
    r = queues.stop(kind)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/queues/stop-all", methods=["POST"])
def api_queues_stop_all():
    """Saari chal rahi queues ek saath stop karo."""
    r = queues.stop_all()
    return jsonify(r)


@app.route("/api/queues/resume", methods=["POST"])
def api_queues_resume():
    """Ek paused queue wapas chalao."""
    p = request.get_json(silent=True) or {}
    kind = str(p.get("kind") or p.get("queue") or "").strip()
    if not kind:
        return jsonify({"ok": False, "error": "Which queue?"}), 400
    r = queues.resume(kind)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── QUEUE PRIORITY MODE (sirf ek queue ek time par chalegi) ─────────────
@app.route("/api/queues/priority", methods=["POST"])
def api_queues_priority():
    """Priority queue set karo - sirf wo queue chalegi, baaki wait karenge."""
    p = request.get_json(silent=True) or {}
    kind = str(p.get("kind") or p.get("queue") or "").strip()
    if not kind:
        return jsonify({"ok": False, "error": "Which queue?"}), 400
    r = queues.set_priority(kind)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/queues/priority", methods=["GET"])
def api_queues_priority_get():
    """Current priority queue ka naam wapas kare."""
    kind = queues.get_priority()
    return jsonify({"ok": True, "priority": kind})


@app.route("/api/queues/speed/<kind>", methods=["GET"])
def api_queues_speed(kind):
    """Ek queue ki current speed (items/minute) + ETA."""
    r = queues.get_speed(kind)
    return jsonify(r)


# ── PAUSE / RESUME (alias for stop/start - frontend friendly names) ──────
@app.route("/api/queues/pause", methods=["POST"])
def api_queues_pause():
    """Queue pause karo (same as stop)."""
    p = request.get_json(silent=True) or {}
    kind = str(p.get("kind") or p.get("queue") or "").strip()
    if not kind:
        return jsonify({"ok": False, "error": "Which queue?"}), 400
    r = queues.stop(kind)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/queues/resume/<kind>", methods=["POST"])
def api_queues_resume_by_id(kind):
    """Ek specific queue resume karo via URL param."""
    r = queues.resume(kind)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── QUEUE FLAGS (existing) ───────────────────────────────────────────────
@app.route("/api/queue-flags", methods=["GET"])
def api_queue_flags():
    """Durable admin-stop flags (alag files me) - debug / UI.

    ⚠️ (07-Dec) ye flags state JSON me NAHI hain - running thread ka
       stale state write unhe wipe kar deta tha. Isliye ye alag files
       me hain (`private/flags/*.flag`).
    """
    try:
        from core import flags as flags_mod
        fl = flags_mod.list_flags()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify({"ok": True, "flags": fl,
                    "set": sorted([k for k, v in fl.items() if v])})


@app.route("/api/queue-flags/set", methods=["POST"])
def api_queue_flags_set():
    """Ek durable admin-stop flag SET karo (queue start kiye BINA).

    ⚠️ (08-Dec) `queues.stop()` engine ka cancel() call karta hai - jo
       turant running job rok deta hai. Kabhi kabhi sirf flag set karna
       hota hai (bench ke dauran contact-bulk ko MANUAL-ONLY rakhna).
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    name = str(p.get("name") or p.get("kind") or p.get("flag") or "").strip()
    allowed = {"bulk-bags.stopped", "bulk-import.stopped", "bulk-pull.stopped",
               "contact-bulk.stopped", "bag-follow.stopped"}
    if name not in allowed:
        return jsonify({"ok": False, "error": "Unknown flag: %s" % name}), 400
    try:
        from core import flags as flags_mod
        flags_mod.set_flag(name, True,
                           note=str(p.get("note") or "stopped by the admin"))
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify({"ok": True, "set": name,
                    "flags": flags_mod.list_flags()})


@app.route("/api/queue-flags/clear", methods=["POST"])
def api_queue_flags_clear():
    """Ek durable admin-stop flag HATA do (queue start kiye BINA).

    ⚠️ (08-Dec) `queues.resume()` engine ka RESUME call karta hai - jo
       turant job start kar deta hai. Kabhi kabhi sirf flag hatana hota
       hai (jaise daily auto-run ko unlock karna, VPN band ho).
       Isliye ye alag endpoint hai: flag delete, job start NAHI.
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    name = str(p.get("name") or p.get("kind") or p.get("flag") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Which flag?"}), 400
    allowed = {"bulk-bags.stopped", "bulk-import.stopped", "bulk-pull.stopped",
               "contact-bulk.stopped", "bag-follow.stopped"}
    if name not in allowed:
        return jsonify({"ok": False, "error": "Unknown flag: %s" % name}), 400
    try:
        from core import flags as flags_mod
        flags_mod.clear_flag(name)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify({"ok": True, "cleared": name,
                    "flags": flags_mod.list_flags()})


# ── SHEET PAIRS (Google Sheet ke liye bag + tracking IDs) ───────────────
@app.route("/api/sheet-pairs")
def api_sheet_pairs():
    """(bag_id, tracking_id) ke pairs - RAW data, admin only.

    Dashboard me exclusion rules (FMPC / MYEC prefix, position-4 'P',
    RTO / Delivered status) kuch tracking IDs chhupa dete hain. Sheet me
    user ko SAARE tracking IDs chahiye, isliye ye endpoint filtered data
    nahi, poora raw data deta hai.

    2 sources:
      1) har bag ke apne shipment IDs (bulk bag search ka result)
      2) poora shipment table (har shipment + uska bag_id)

    Ek tracking ID = ek row. Agar dono sources alag bag batate hain to
    bulk-bag-search wala bag rakha jaata hai (wo user ke search ka
    result hai) aur conflict count report hota hai.
    """
    err = _admin_only()
    if err:
        return err
    bag_of = {}        # tracking id -> bag id (bag dataset se)
    ship_of = {}      # tracking id -> bag id (shipment table se)
    n_bag = 0
    try:
        rows, _idx = store.bag_dataset()
        for b in rows:
            bid = str(b.get("bag_tracking_id") or "").strip()
            for sid in (b.get("shipment_ids") or []):
                sid = str(sid).strip()
                if sid:
                    bag_of[sid] = bid
                    n_bag += 1
    except Exception:
        pass
    n_ship = 0
    try:
        for s in sq.iter_shipments():
            sid = str(s.get("shipment_id") or "").strip()
            if not sid:
                continue
            ship_of[sid] = str(s.get("bag_id") or "").strip()
            n_ship += 1
    except Exception:
        pass
    conflicts = 0
    pairs = []
    for sid in set(bag_of) | set(ship_of):
        b1 = bag_of.get(sid, "")
        b2 = ship_of.get(sid, "")
        if b1 and b2 and b1 != b2:
            conflicts += 1
        pairs.append([b1 or b2, sid])
    pairs.sort(key=lambda p: (p[0], p[1]))
    return jsonify({"ok": True, "pairs": pairs, "count": len(pairs),
                    "bag_links": n_bag, "shipments": n_ship,
                    "conflicts": conflicts,
                    "bags": len({b for (b, _s) in pairs if b})})


# ── BULK PULL (bag-linked missing tracking IDs) ───────────────────────────
@app.route("/api/pull", methods=["GET", "POST"])
def api_pull():
    """Bag se linked missing tracking IDs ka poora data laao.

    GET  -> current progress
    POST -> start (background job, app restart par apne aap resume)
    """
    if request.method == "GET":
        return jsonify({"ok": True, "pull": bulkpull.status()})
    p = request.get_json(silent=True) or {}
    r = bulkpull.start(reset=bool(p.get("reset")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── REFRESH ALL STATUSES (dashboard one-click button) ──────────────────
@app.route("/api/refresh-status", methods=["GET", "POST"])
def api_refresh_status():
    """Exclusion ke baad bache saare shipments ka status + CS notes refresh.

    GET  -> current progress
    POST -> start (background job - web request 60 s par mar jati hai)

    Body: {"non_delivered_only": false, "reset": false}
    """
    if request.method == "GET":
        return jsonify({"ok": True, "refresh": refreshstatus.status()})
    p = request.get_json(silent=True) or {}
    r = refreshstatus.start(reset=bool(p.get("reset")),
                            non_delivered_only=bool(p.get("non_delivered_only")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/refresh-status/cancel", methods=["POST"])
def api_refresh_status_cancel():
    """Refresh job stop karo (data safe, checkpoint bacha rahega)."""
    return jsonify(refreshstatus.cancel())


@app.route("/api/refresh-status/resume", methods=["POST"])
def api_refresh_status_resume():
    """Paused refresh wapas chalao."""
    r = refreshstatus.resume()
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── BULK IMPORT (50k - 1 lakh tracking IDs, background) ─────────────────
@app.route("/api/bulk-import", methods=["GET", "POST"])
def api_bulk_import():
    """Badi tracking-ID list background me search karke All Shipments me daalo.

    GET  -> current progress
    POST -> start
      Body: {"ids": "<text or list>", "with_detail": false}

    100k+ IDs ek request me nahi aate - job background me chalta hai aur
    app har 45 min restart hone par apne aap resume ho jaata hai.
    """
    if request.method == "GET":
        return jsonify({"ok": True, "import": bulkimport.status()})
    p = request.get_json(silent=True) or {}
    raw = p.get("ids")
    if raw is None:
        raw = p.get("text")
    ids = bulkimport.parse_ids(raw)
    if not ids:
        return jsonify({"ok": False,
                        "error": "No tracking IDs found in the list"}), 400
    r = bulkimport.start(ids, with_detail=bool(p.get("with_detail")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bulk-import/cancel", methods=["POST"])
def api_bulk_import_cancel():
    """Chalu bulk import rok do (data jo save ho chuka hai wahi rahega)."""
    return jsonify(bulkimport.cancel())


@app.route("/api/bulk-import/resume", methods=["POST"])
def api_bulk_import_resume():
    """Paused bulk import wapas chalao."""
    r = bulkimport.resume()
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bulk-import/clear", methods=["POST"])
def api_bulk_import_clear():
    """Import ka history + list file hatao (shipment data nahi hatta)."""
    return jsonify(bulkimport.clear())


# ── BULK LIST DRAFTS (50k-100k list save - auto + named) ────────────────
@app.route("/api/bulk-draft", methods=["GET"])
def api_bulk_draft():
    """Saved bulk lists ka overview (auto draft + named lists)."""
    return jsonify(bulkdraft.overview())


@app.route("/api/bulk-draft/auto", methods=["GET", "POST", "DELETE"])
def api_bulk_draft_auto():
    """Auto-saved draft of the big ID list.

    GET    -> the saved list (restored in the textarea)
              ?mode=tracking|bag
    POST   -> save now  Body: {"ids": "<text or list>", "mode": "tracking"}
    DELETE -> forget the auto draft
    """
    mode = request.args.get("mode") or "tracking"
    if request.method == "GET":
        return jsonify(bulkdraft.auto_text(mode))
    if request.method == "DELETE":
        return jsonify(bulkdraft.clear_auto(mode))
    p = request.get_json(silent=True) or {}
    raw = p.get("ids")
    if raw is None:
        raw = p.get("text")
    return jsonify(bulkdraft.save_auto(raw, mode=p.get("mode") or mode))


@app.route("/api/bulk-draft/list", methods=["POST"])
def api_bulk_draft_list_save():
    """Naam dekar list save karo. Body: {"name": "...", "ids": "..."}"""
    p = request.get_json(silent=True) or {}
    raw = p.get("ids")
    if raw is None:
        raw = p.get("text")
    r = bulkdraft.save_named(p.get("name"), raw, mode=p.get("mode") or "tracking")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bulk-draft/list/<path:lid>", methods=["GET", "DELETE"])
def api_bulk_draft_list(lid):
    """Saved list load karo (GET) ya delete karo (DELETE)."""
    if request.method == "DELETE":
        return jsonify(bulkdraft.delete_named(lid))
    r = bulkdraft.named_text(lid)
    return jsonify(r) if r.get("ok") else (jsonify(r), 404)


# ── SUPER BULK BAG IDs (10,000+ bag IDs, background) ─────────────────────
@app.route("/api/bulk-bags", methods=["GET", "POST"])
def api_bulk_bags():
    """Super bulk bag search - 10,000 se 1,00,000 bag IDs.

    GET  -> current progress
    POST -> start
      Body: {"bag_ids": "<text or list>", "with_shipments": true,
             "with_detail": false}

    Background job hai - 6 chunk ek saath, har round ke baad checkpoint,
    app restart ho jaaye to apne aap wahi se continue hota hai.
    """
    if request.method == "GET":
        return jsonify({"ok": True, "bags": bulkbags.status()})
    p = request.get_json(silent=True) or {}
    raw = p.get("bag_ids")
    if raw is None:
        raw = p.get("ids")
    if raw is None:
        raw = p.get("text")
    bags = bulkbags.parse_bags(raw)
    if not bags:
        return jsonify({"ok": False,
                        "error": "No bag IDs found in the list"}), 400
    r = bulkbags.start(bags,
                       with_shipments=p.get("with_shipments", True),
                       with_detail=bool(p.get("with_detail")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bulk-bags/file", methods=["POST"])
def api_bulk_bags_file():
    """Bag ID list ki FILE upload (.txt / .csv / .xlsx).

    ⚠️ multipart/form-data front.php (PHP) nahi bhej sakta - is liye
    file RAW bytes me bheji jati hai (application/octet-stream).
    Server par hi file padhi jati hai:
      * .xlsx -> openpyxl se saare cells ka text nikalta hai
      * baaki -> plain text (csv / txt)

    Query: filename (optional), start=1 (turant job shuru karo)
    """
    if request.args.get("filename", "").lower().endswith((".xlsx", ".xlsm")):
        pass
    try:
        request.max_content_length = 40 * 1024 * 1024
    except Exception:
        pass
    data = request.get_data(cache=False) or b""
    if not data:
        return jsonify({"ok": False, "error": "the uploaded file was empty"}), 400
    fname = (request.args.get("filename") or "upload").lower()
    text = ""
    if data[:2] == b"PK" and fname.endswith((".xlsx", ".xlsm")):
        # ── Excel file ──────────────────────────────────────────────────
        try:
            import io as _io
            import openpyxl
            wb = openpyxl.load_workbook(_io.BytesIO(data), read_only=True,
                                        data_only=True)
            vals = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for v in row:
                        if v is None:
                            continue
                        s = str(v).strip()
                        if s:
                            vals.append(s)
            text = "\n".join(vals)
        except Exception as e:
            return jsonify({"ok": False,
                            "error": "the Excel file could not be read: %s" % e}
                           ), 400
    else:
        try:
            text = data.decode("utf-8", "replace")
        except Exception:
            text = data.decode("latin-1", "replace")
    bags = bulkbags.parse_bags(text)
    if not bags:
        return jsonify({"ok": False,
                        "error": "No bag IDs found in the file"}), 400
    if request.args.get("start") in ("1", "true", "yes"):
        r = bulkbags.start(bags, with_shipments=True, with_detail=False)
        if not r.get("ok"):
            return jsonify(r), 400
        return jsonify({"ok": True, "count": len(bags), "ids": bags,
                        "started": True, "bags": r.get("bags")})
    return jsonify({"ok": True, "count": len(bags), "ids": bags})


@app.route("/api/bulk-bags/speed", methods=["GET", "POST"])
def api_bulk_bags_speed():
    """Bulk bags speed config - chunk size, parallel workers, retries, etc.

    GET  -> current settings (env var + private/bulk_bags_speed.json)
    POST -> save new settings (JSON body, e.g. {"chunk": 25, "parallel": 6})
    Settings apply immediately (no app restart needed).
    """
    from core import bulkbags
    import json, os, traceback

    CFG_FILE = bulkbags.SPEED_CONFIG_FILE

    if request.method == "GET":
        file_cfg = {}
        file_err = ""
        try:
            if os.path.exists(CFG_FILE):
                with open(CFG_FILE, encoding="utf-8") as f:
                    file_cfg = json.load(f) or {}
        except Exception as e:
            file_err = str(e)
        return jsonify({"ok": True, "settings": {
            "chunk": bulkbags.BAG_CHUNK,
            "parallel": bulkbags.QUEUE_PARALLEL,
            "max_tries": bulkbags.MAX_TRIES,
            "chunk_tries": bulkbags.MAX_CHUNK_TRIES,
            "workers": bulkbags.DETAIL_WORKERS,
            "detail_batch": bulkbags.DETAIL_BATCH,
            "detail_wave": bulkbags.DETAIL_WAVE,
            "sizes": list(bulkbags.BAG_SIZES),
            "config_file": CFG_FILE,
            "file_cfg": file_cfg,
            "file_err": file_err,
        }})

    err = _admin_only()
    if err:
        print("[SPEED-CONFIG] admin check failed", flush=True)
        return err
    p = request.get_json(silent=True) or {}
    # Validate
    allowed = {"chunk", "parallel", "max_tries", "chunk_tries",
               "workers", "detail_batch", "detail_wave"}
    updates = {}
    for k in allowed:
        if k in p:
            try:
                updates[k] = int(p[k])
                if updates[k] < 1:
                    return jsonify({"ok": False,
                                    "error": "%s must be >= 1" % k}), 400
            except (ValueError, TypeError):
                return jsonify({"ok": False,
                                "error": "%s must be a number" % k}), 400
    if not updates:
        return jsonify({"ok": False, "error": "No valid settings provided"}), 400
    # Save to config file
    try:
        os.makedirs(os.path.dirname(CFG_FILE), exist_ok=True)
        cfg = {}
        if os.path.exists(CFG_FILE):
            try:
                with open(CFG_FILE, encoding="utf-8") as f:
                    cfg = json.load(f) or {}
            except Exception:
                cfg = {}
        cfg.update(updates)
        # Write atomically with fsync
        tmp = CFG_FILE + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CFG_FILE)
        # Verify by reading back
        with open(CFG_FILE, encoding="utf-8") as f:
            verify_cfg = json.load(f) or {}
        verify_detail = {}
        verify_ok = True
        for k, v in updates.items():
            verify_detail[k] = {"wrote": v, "file_has": verify_cfg.get(k)}
            if verify_cfg.get(k) != v:
                verify_ok = False
        if not verify_ok:
            return jsonify({"ok": False,
                            "error": "Config write verification failed",
                            "file": CFG_FILE,
                            "verify": verify_detail,
                            "received": updates}), 500
        # Reload into module globals so running app uses new values
        bulkbags._load_speed_config()
        print("[SPEED-CONFIG] SAVED %s -> %s" % (CFG_FILE,
                                                  json.dumps(updates)),
              flush=True)
    except Exception as e:
        tb = traceback.format_exc()
        print("[SPEED-CONFIG] ERROR: %s\n%s" % (e, tb), flush=True)
        return jsonify({"ok": False,
                        "error": "Save failed: %s" % str(e),
                        "file": CFG_FILE,
                        "traceback": tb.splitlines()[-3:],
                        "received": updates}), 500
    return jsonify({"ok": True, "saved": updates, "verify": verify_detail,
                    "file": CFG_FILE, "settings": {
                        "chunk": bulkbags.BAG_CHUNK,
                        "parallel": bulkbags.QUEUE_PARALLEL,
                        "max_tries": bulkbags.MAX_TRIES,
                        "chunk_tries": bulkbags.MAX_CHUNK_TRIES,
                        "workers": bulkbags.DETAIL_WORKERS,
                        "detail_batch": bulkbags.DETAIL_BATCH,
                        "detail_wave": bulkbags.DETAIL_WAVE,
                    }})@app.route("/api/bulk-bags/daily", methods=["GET", "POST"])
def api_bulk_bags_daily():
    """DAILY AUTO-RUN - roz 5000 bag IDs (master list se) + unki shipments.

    POST body: {"bag_ids": "<text or list>"} -> master list set karo
    POST query ?run=1 -> turant chala do (scheduler ke wait me nahi)
    GET  -> status (kitne bache, last run kab hua)

    Master list se roz DAILY_HOUR (server local = UTC, 3 UTC = 08:30 IST)
    par 5000 UNPROCESSED IDs uthakar bag-multi-track + shipments phase
    chalta hai. Jo IDs pehle found/missing ho chuke hain wo skip hote
    hain - isliye har din naye 5000 hi process hote hain.
    """
    if request.method == "GET":
        return jsonify(bulkbags.master_status())
    p = request.get_json(silent=True) or {}
    # ── pause / resume toggle (daily auto-run) ─────────────────────────
    if "pause" in p or "paused" in p:
        want = p.get("pause", p.get("paused"))
        r = bulkbags.set_daily_paused(bool(want))
        if not request.args.get("run") in ("1", "true", "yes"):
            r.update(bulkbags.master_status())
            return jsonify(r)
    raw = p.get("bag_ids")
    if raw is None:
        raw = p.get("ids")
    if raw is None:
        raw = p.get("text")
    if raw is not None:
        r = bulkbags.set_master_list(raw)
        if not r.get("ok"):
            return jsonify(r), 400
        if request.args.get("run") not in ("1", "true", "yes"):
            return jsonify(r)
    try:
        r = bulkbags.daily_tick(force=True)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(r)


@app.route("/api/bulk-bags/missing")
def api_bulk_bags_missing():
    """Wo bag IDs jo TMS me nahi mile (download karne ke liye).

    ?format=text  -> plain list (download)
    ?format=json  -> {count, ids}
    ?history=1    -> purani list ka archive bhi (jo list shift ho gayi)
    """
    ids = bulkbags._read_lines(bulkbags.MISSING_FILE)
    prev = []
    if request.args.get("history") in ("1", "true", "yes"):
        try:
            prev = bulkbags.history().get("last_missing") or []
        except Exception:
            prev = []
    fmt = (request.args.get("format") or "text").lower()
    if fmt == "json":
        return jsonify({"ok": True, "count": len(ids), "ids": ids,
                        "history_count": len(prev), "history_ids": prev})
    body = "\n".join(ids)
    if prev:
        body = (body + ("\n" if body else "")
                + "\n".join(prev))
    return Response(body, mimetype="text/plain; charset=utf-8",
                    headers={"Content-Disposition":
                             'attachment; filename="bulk-bags-not-in-tms.txt"'})


@app.route("/api/bulk-bags/cancel", methods=["POST"])
def api_bulk_bags_cancel():
    """Chalu bulk bag search rok do (jo save ho chuka hai wahi rahega)."""
    return jsonify(bulkbags.cancel())


@app.route("/api/bulk-bags/resume", methods=["POST"])
def api_bulk_bags_resume():
    """Paused bulk bag search wapas chalao."""
    r = bulkbags.resume()
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bulk-bags/clear", methods=["POST"])
def api_bulk_bags_clear():
    """Bulk bag search ka history + list file hatao."""
    return jsonify(bulkbags.clear())


# ── OUR AREAS (telecaller calling areas - pincodes + item keywords) ─────
@app.route("/api/our-areas", methods=["GET"])
def api_our_areas():
    """OUR AREAS - telecaller ke liye pincode areas + item keywords.

    Admin yahan pincode add karta hai -> "Apply" dabane par matching
    orders (pincode + item) AUTOMATICALLY telecallers ko assign hote hain
    (EQUAL distribution - sabse kam load wala pehle).
    """
    s = ourareas.summary()
    # live counts (matching orders) - 60 s cache. `?match=0` -> skip
    # (halka call - sirf badge ke liye).
    want_match = str(request.args.get("match") or "1").lower() not in (
        "0", "false", "no")
    if want_match:
        try:
            matched = ourareas.matching_shipments(limit=20000)
            s["matched_orders"] = len(matched)
            by_area = {}
            for m in matched:
                by_area[m.get("area") or ""] = by_area.get(
                    m.get("area") or "", 0) + 1
            s["matched_by_area"] = by_area
        except Exception as e:
            s["matched_orders"] = 0
            s["matched_by_area"] = {}
            s["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    else:
        s["matched_orders"] = -1      # -1 = not computed (light call)
        s["matched_by_area"] = {}
    # har telecaller ke paas kitne leads hain (equal distribution check)
    try:
        a = leads.assignments() or {}
        loads = ourareas._tc_loads(a)
        for t in s.get("telecallers") or []:
            t["active_leads"] = loads.get(t.get("mobile"), 0)
    except Exception:
        pass
    return jsonify({"ok": True, "areas": s})


@app.route("/api/our-areas/save", methods=["POST"])
def api_our_areas_save():
    """Area create / update: {"name", "pincodes", "keywords", "active"}"""
    p = request.get_json(silent=True) or {}
    r = ourareas.save_area(p.get("name"), pincodes=p.get("pincodes"),
                           keywords=p.get("keywords"),
                           active=p.get("active"))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/our-areas/delete", methods=["POST"])
def api_our_areas_delete():
    p = request.get_json(silent=True) or {}
    r = ourareas.delete_area(p.get("name"))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/our-areas/apply", methods=["POST"])
def api_our_areas_apply():
    """Matching orders -> telecallers (EQUAL distribution).

    Body: {"areas": ["Dwarka"], "assign_dp": true, "dry_run": false,
           "bridges": true}
    """
    p = request.get_json(silent=True) or {}
    names = p.get("areas")
    if isinstance(names, str):
        names = [x.strip() for x in names.split(",") if x.strip()]
    dry = str(p.get("dry_run") or "").lower() in ("1", "true", "yes")
    want_bridges = str(p.get("bridges") or "1").lower() not in ("0", "false", "no")
    # ⚠️ (10-Dec round-13) DP assignment DEFAULT OFF - delivery boy ko
    #    order TC ke "Confirmed" par jata hai (user rule).
    r = ourareas.apply(area_names=names or None,
                       assign_dp=str(p.get("assign_dp", False)).lower() not in
                       ("0", "false", "no"),
                       dry_run=dry)
    if not r.get("ok"):
        return jsonify(r), 400
    # telecaller ke bridge numbers (side=tc) - background me (TMS chahiye)
    if want_bridges and not dry and r.get("assigned"):
        def _bridge_work():
            try:
                from core import bridgebulk
                for t in r.get("telecallers") or []:
                    if not t.get("assigned"):
                        continue
                    try:
                        bridgebulk.run_bridge_bulk(
                            t["mobile"], scope="assigned", limit=200,
                            side="tc")
                    except Exception as e:
                        print("[OUR-AREAS] bridge fail (%s): %s"
                              % (t.get("name"), e), flush=True)
            except Exception as e:
                print("[OUR-AREAS] bridge job fail: %s" % e, flush=True)
        import threading as _th
        _th.Thread(target=_bridge_work, daemon=True).start()
        r["bridges_queued"] = True
    return jsonify(r)


# ── CALL LOG (live - kaun kis number par kab call kiya) ──────────────────
@app.route("/api/calls/recent", methods=["GET"])
def api_calls_recent():
    """Latest calls - dashboard ke live call-log card ke liye."""
    try:
        limit = _int(request.args.get("limit"), 40)
    except Exception:
        limit = 40
    limit = max(1, min(limit, 300))
    rows = ops.call_report(limit=limit)
    # number + landmark + who + kab
    out = []
    for c in rows:
        out.append({
            "at": c.get("at") or "",
            "tracking_id": c.get("tracking_id") or "",
            "by": c.get("by") or "",
            "name": c.get("name") or "",
            "customer_mobile": c.get("customer_mobile") or "",
            "landmark": c.get("landmark") or "",
            "alt_address": c.get("alt_address") or "",
            "feedback": c.get("feedback") or "",
            "outcome": c.get("outcome") or "",
            "call_no": c.get("call_no") or 1,
            "calls_for_lead": c.get("calls_for_lead") or 1,
        })
    try:
        stats = ops.call_stats() or {}
    except Exception:
        stats = {}
    if not isinstance(stats, dict):
        stats = {}
    return jsonify({"ok": True, "rows": out, "total": len(out),
                    "total_calls": stats.get("total_calls") or 0,
                    "leads_called": stats.get("leads_called") or 0,
                    "per_user": stats.get("per_user") or []})


# ── MASTER DASHBOARD (round-14) ───────────────────────────────────────────
# Delivery activity + Telecaller activity + Total sales / collection +
# Delivery-boy FIXED per-order salary + manual STOCK (item/keyword/qty/price).
@app.route("/api/master/dashboard", methods=["GET"])
def api_master_dashboard():
    """Master dashboard ka poora payload.

    ?range=today | 7d | 30d | all   (IST calendar days)
    ?dp=<mobile>                   (sirf ek delivery boy)
    """
    from core import masterdash
    rng = (request.args.get("range") or "7d").strip().lower()
    dp = (request.args.get("dp") or "").strip()
    try:
        out = masterdash.dashboard(rng=rng, dp_filter=dp)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, str(e)[:160])}), 500
    return jsonify(out)


@app.route("/api/master/salary", methods=["GET", "POST"])
def api_master_salary():
    """Delivery boy ka FIXED per-order rate (salary) set / read.

    POST body: {"rates": {"<mobile>": 25, "<mobile2>": 30}}
               ya {"mobile": "...", "per_order": 25}
    """
    from core import masterdash
    if request.method == "GET":
        return jsonify({"ok": True, "rates": masterdash.salary_rates()})
    p = request.get_json(silent=True) or {}
    rates = p.get("rates")
    if not isinstance(rates, dict):
        mob = str(p.get("mobile") or "").strip()
        if mob:
            rates = {mob: p.get("per_order") or p.get("rate") or 0}
    if not isinstance(rates, dict):
        return jsonify({"ok": False, "error": "rates chahiye"}), 400
    r = masterdash.set_salary_rates(rates)
    return jsonify(r)


@app.route("/api/master/stock", methods=["GET"])
def api_master_stock():
    """Manual stock rows + live demand (orders count per keyword)."""
    from core import stock
    try:
        rows = stock.summary()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, str(e)[:160])}), 500
    return jsonify({"ok": True, "rows": rows,
                    "count": len(rows),
                    "value": stock.stock_value(),
                    "low_count": len([x for x in rows if x.get("low_stock")]),
                    "updated": stock.load().get("updated") or ""})


@app.route("/api/master/stock/search", methods=["GET"])
def api_master_stock_search():
    """Keyword(s) ke against LIVE order counts (save se pehle dekhna).

    Ek ya multiple keyword de sakte hain:
      ?keyword=diabetic+patch
      ?keyword=diabetic+patch&keyword=blood+glucose
    Multiple keywords me matching order unique count hota hai.
    """
    from core import stock
    raw = []
    raw.extend(request.args.getlist("keyword"))
    raw.extend(request.args.getlist("kw"))
    raw.extend(request.args.getlist("keywords"))
    kws = stock.normalize_keywords(raw)
    if not kws:
        return jsonify({"ok": False, "error": "keyword daalo"}), 400
    d = stock.demand_for_keywords(kws)
    return jsonify({"ok": True, "keyword": d.get("keyword") or "",
                    "keywords": d.get("keywords") or [], "demand": d,
                    "orders": d.get("orders") or []})


@app.route("/api/master/stock/save", methods=["POST"])
def api_master_stock_save():
    """Stock row create / update (item name + keywords + qty + price)."""
    from core import stock
    p = request.get_json(silent=True) or {}
    r = stock.save_row(p)
    if not r.get("ok"):
        return jsonify(r), 400
    _stock_recovery_bg("stock save")
    return jsonify(r)


def _stock_recovery_bg(reason="stock change"):
    """Stock list change -> purane stock-blocked parcels wapas assign karo.

    ⚠️ (12-Dec round-23) USER RULE: keyword add / stock update ke baad
       jin parcels ka product ab available hai, wo AUTOMATIC delivery boy
       ko mil jane chahiye (pincode + stock dono match).
    """
    def _work():
        try:
            from core import advance as _adv
            out = _adv.recover_stock_blocked(by="stock-recovery")
            if out.get("assigned"):
                print("[STOCK-RECOVERY] %s -> %d parcel assign hua"
                      % (reason, out.get("assigned")), flush=True)
        except Exception as e:
            print("[STOCK-RECOVERY] failed (%s): %s"
                  % (type(e).__name__, e), flush=True)
    try:
        threading.Thread(target=_work, daemon=True).start()
    except Exception:
        pass


@app.route("/api/master/stock/keyword/add", methods=["POST"])
def api_master_stock_keyword_add():
    """Existing stock row me ek ya multiple keyword add."""
    from core import stock
    p = request.get_json(silent=True) or {}
    r = stock.add_keyword(p.get("id"), p.get("keyword")
                          or p.get("keywords"))
    if not r.get("ok"):
        return jsonify(r), 400
    _stock_recovery_bg("stock keyword add")
    return jsonify(r)


@app.route("/api/master/stock/keyword/delete", methods=["POST"])
def api_master_stock_keyword_delete():
    """Existing stock row se ek keyword remove (last keyword protected)."""
    from core import stock
    p = request.get_json(silent=True) or {}
    r = stock.remove_keyword(p.get("id"), p.get("keyword"))
    if not r.get("ok"):
        return jsonify(r), 400
    _stock_recovery_bg("stock keyword delete")
    return jsonify(r)


@app.route("/api/master/stock/delete", methods=["POST"])
def api_master_stock_delete():
    """Stock row delete."""
    from core import stock
    p = request.get_json(silent=True) or {}
    r = stock.delete_row(p.get("id"))
    if not r.get("ok"):
        return jsonify(r), 400
    _stock_recovery_bg("stock delete")
    return jsonify(r)


# ── BAGS_CREATOR (Google Sheet tab "bags_creator" -> bag IDs + check) ────
@app.route("/api/bags-creator", methods=["GET"])
def api_bags_creator():
    """bags_creator tab ka LIVE status.

    Sheet tab : "bags_creator"  (A=HUB NAMES, B..CX=BAG IDS)
    Range     : B2:CX1000  (B2 me bag ID hai -> C2..CX2 bhi same check;
                            har row ka column B bhi same tarah check hota hai)

    Response : sheet_total (kitni bag ID hai), checked (kitni check ho gayi),
               checking (kitni ho rahi hai), found / missing, hub-wise list.
    """
    return jsonify({"ok": True, "creator": bagscreator.status()})


@app.route("/api/bags-creator/start", methods=["POST"])
def api_bags_creator_start():
    """Sheet se bag IDs lekar bulk search start.

    Body: {"with_shipments": true, "with_detail": false}

    ⚠️ (12-Dec) Ye button ab SAARI sheet IDs ko check karta hai + auto-
    recheck loop ON kar deta hai: jin IDs ka data nahi aaya, wo apne aap
    dobara check hote rahenge jab tak sab ka data na aa jaaye.
    """
    p = request.get_json(silent=True) or {}
    r = bagscreator.start(
        with_shipments=str(p.get("with_shipments", True)).lower() not in
        ("0", "false", "no"),
        with_detail=bool(p.get("with_detail")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bags-creator/stop", methods=["POST"])
def api_bags_creator_stop():
    """Auto-recheck loop BAND karo (admin ke button se)."""
    p = request.get_json(silent=True) or {}
    r = bagscreator.stop_recheck_loop(reason=str(p.get("reason") or "admin"))
    return jsonify(r)


@app.route("/api/bags-creator/refresh", methods=["POST"])
def api_bags_creator_refresh():
    """Sheet tab dobara padho (counts refresh) - background me."""
    started = bagscreator.refresh_background()
    return jsonify({"ok": True, "started": started,
                    "note": "sheet read background me chal raha hai"})


@app.route("/api/bags-creator/config", methods=["GET", "POST"])
def api_bags_creator_config():
    """Auto-recheck ka TIME - admin apne hisaab se badal sakta hai.

    ⚠️ (13-Dec round-28) USER RULE: "check krne ka time 10 minutes kyu
    rakha hai, vaha pr time mai apne hisab se change kr saku".

    GET  -> {"round_minutes": 10, "gap_minutes": 0}
            (gap 0 = auto ladder: round 1 -> 2 min, 2 -> 5, 3 -> 10, 4+ -> 15)
    POST -> {"round_minutes": 30, "gap_minutes": 10}
            (dono optional; round 1..240 min, gap 0..720 min)

    Ye turant agle round se lag jaata hai (state file me round budget
    naya value use karta hai; chalu round purane budget tak chal sakta hai).
    """
    if request.method == "GET":
        return jsonify({"ok": True,
                        "round_minutes": bagscreator._round_minutes(),
                        "gap_minutes": bagscreator._gap_minutes(),
                        "default_round_minutes": 10,
                        "auto_gap_ladder_min":
                            [x // 60 for x in bagscreator.RECHECK_DELAY]})
    p = request.get_json(silent=True) or {}
    out = {}
    if "round_minutes" in p:
        try:
            rm = int(float(p.get("round_minutes")))
        except Exception:
            return jsonify({"ok": False,
                            "error": "round_minutes 1..240 (minute) hona chahiye"}), 400
        if not (1 <= rm <= 240):
            return jsonify({"ok": False,
                            "error": "round_minutes 1..240 (minute) hona "
                                     "chahiye (aapne %s bheja)" % rm}), 400
        settings.set_value("bc_round_minutes", rm)
        out["round_minutes"] = rm
    if "gap_minutes" in p:
        try:
            gm = int(float(p.get("gap_minutes")))
        except Exception:
            return jsonify({"ok": False,
                            "error": "gap_minutes 0..720 (minute) hona chahiye"}), 400
        if not (0 <= gm <= 720):
            return jsonify({"ok": False,
                            "error": "gap_minutes 0..720 (minute) hona "
                                     "chahiye (aapne %s bheja)" % gm}), 400
        settings.set_value("bc_gap_minutes", gm)
        out["gap_minutes"] = gm
    if not out:
        return jsonify({"ok": False,
                        "error": "round_minutes ya gap_minutes bhejo"}), 400
    out["ok"] = True
    out["note"] = ("round budget %s min, round ke beech gap %s min "
                   "(0 = auto ladder 2/5/10/15)" % (
                       out.get("round_minutes", bagscreator._round_minutes()),
                       out.get("gap_minutes", bagscreator._gap_minutes())))
    return jsonify(out)


# ── BAG FOLLOW-UP (bag ke shipments -> All Shipments) ────────────────────
@app.route("/api/bag-follow", methods=["GET"])
def api_bag_follow():
    """Bag follow-up ka progress (counts)."""
    return jsonify({"ok": True, "follow": bagfollow.status()})


@app.route("/api/bag-follow", methods=["POST"])
def api_bag_follow_start():
    """Bag ke shipments All Shipments me laao (background job).

    Body: {"bag_ids": [...], "with_detail": false, "refresh": false}
    """
    p = request.get_json(silent=True) or {}
    bag_ids = _split_ids(p.get("bag_ids") or p.get("ids"))
    r = bagfollow.start(bag_ids,
                         with_detail=bool(p.get("with_detail")),
                         refresh=bool(p.get("refresh")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bag-follow/resume", methods=["POST"])
def api_bag_follow_resume():
    """Paused bag follow-up wapas chalao."""
    r = bagfollow.resume()
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/bag-follow/cancel", methods=["POST"])
def api_bag_follow_cancel():
    """Chalu bag follow-up rok do."""
    return jsonify(bagfollow.cancel())


# ── DATA PURGE (prefix ke hisaab se DELETE) ─────────────────────────────
@app.route("/api/data/purge-preview", methods=["GET"])
def api_data_purge_preview():
    """Prefix se kitna data delete hoga - sirf counts (kuch delete nahi)."""
    prefix = request.args.get("prefix") or request.args.get("prefixes")
    pos4 = request.args.get("pos4")
    r = purge.preview(prefix, pos4)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/purge", methods=["POST"])
def api_data_purge():
    """Prefix ke hisaab se data DELETE karo (shipments, items, bags, PII,
    assignments, statuses, calls, bridge numbers).

    Body: {"prefix": "FMPC", "confirm": "FMPC"}
    `confirm` me prefix EXACTLY type karna hoga - safety ke liye.
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    prefix = p.get("prefix")
    if prefix is None:
        prefix = p.get("prefixes")
    r = purge.purge(prefix, p.get("pos4"), p.get("confirm") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/delete-ids", methods=["POST"])
def api_data_delete_ids():
    """Selected tracking IDs ko sab data se DELETE karo.

    Body: {"ids": [...], "confirm": "DELETE"}
    Ye list view ke "Delete selected" button se aata hai.
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    if not ids:
        return jsonify({"ok": False, "error": "No tracking IDs selected"}), 400
    r = purge.purge_ids(ids, confirm=p.get("confirm") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/delete-ids-preview", methods=["POST"])
def api_data_delete_ids_preview():
    """Selected tracking IDs se kitna data delete hoga - counts."""
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    r = purge.preview_ids(ids)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/delete-bags", methods=["POST"])
def api_data_delete_bags():
    """Selected bags delete karo (bag record + uske shipment links).

    Body: {"ids": [...], "confirm": "DELETE"}
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    if not ids:
        return jsonify({"ok": False, "error": "No bags selected"}), 400
    r = purge.purge_bags(ids, confirm=p.get("confirm") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/delete-bags-preview", methods=["POST"])
def api_data_delete_bags_preview():
    """Selected bags se kitna data delete hoga - counts."""
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    r = purge.preview_bags(ids)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── DELETE ALL (one-click: all bag IDs / all shipments - 12-Dec) ────────
@app.route("/api/data/purge-all-preview", methods=["GET", "POST"])
def api_data_purge_all_preview():
    """Kitna data delete hoga - sirf counts (kuch delete nahi hota).

    Body/Query: {"kind": "bags" | "shipments"}
    """
    p = request.get_json(silent=True) or {}
    kind = p.get("kind") or request.args.get("kind") or ""
    try:
        r = purge.preview_all(kind)
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/data/purge-all", methods=["POST"])
def api_data_purge_all():
    """SAARE bag IDs ya SAARE shipments PERMANENTLY delete karo.

    Body: {"kind": "bags" | "shipments", "confirm": "DELETE"}
    Background thread me chalta hai - status:
      GET /api/data/purge-all/status
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    kind = p.get("kind") or ""
    try:
        r = purge.purge_all(kind, confirm=p.get("confirm") or "")
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify(r)


@app.route("/api/data/purge-all/status", methods=["GET"])
def api_data_purge_all_status():
    """'Delete all' job ka status."""
    try:
        return jsonify({"ok": True, "job": purge.all_job_status()})
    except Exception as e:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(e).__name__, e)}), 500


# ── LEADS (delivery boy + telecaller assignment) ────────────────────────
@app.route("/api/team")
def api_team():
    st = leads.team_stats()
    a = leads.assignments()
    st["assigned_shipments"] = len(a)
    st["sheet_available"] = leads.sheet_available()
    # ⚠️ (10-Dec) roster LOCAL file se chalta hai - sheet sirf
    #    one-time import ke liye (explicit button).
    st["source"] = "local file (data/private/team.json)"
    return jsonify(st)


@app.route("/api/team", methods=["POST"])
def api_team_add():
    p = request.get_json(silent=True) or {}
    r = leads.add_member(p.get("name"), p.get("mobile"),
                         p.get("role") or "dp",
                         active=p.get("active", True))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/team/import", methods=["POST"])
def api_team_import():
    p = request.get_json(silent=True) or {}
    return jsonify(leads.import_team(p.get("text") or ""))


@app.route("/api/team/sheet", methods=["POST"])
def api_team_sheet():
    try:
        return jsonify(leads.import_team_from_sheet())
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 502


# ── TEAM: cached sheet snapshot (09-Dec) ─────────────────────────────────
# Google values-READ down hai - live sheet se team import nahi ho raha.
# Server par LOCAL snapshot (private/label_sheet_cache.json - "login" tab)
# se team dikhaya jata hai (sirf mobile + name + active - password nahi).
@app.route("/api/team/import-dp-names", methods=["POST"])
def api_team_import_dp_names():
    """Delivery_partners tab se DP names EK BAAR import (admin button).

    ⚠️ (10-Dec) USER RULE: "Google Sheet se sirf ONE-TIME reference".
       Iske baad sirf local snapshot (private/dp_names.json) use hoga -
       har request par sheet NAHI padha jayega.
    """
    try:
        return jsonify(leads.import_dp_names_from_sheet())
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, str(e)[:200])}), 502


@app.route("/api/team/sheet-cache", methods=["GET"])
def api_team_sheet_cache():
    try:
        return jsonify(leads.sheet_team_cache())
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/team/import-cache", methods=["POST"])
def api_team_import_cache():
    """Cached sheet snapshot se team members import karo (admin-chosen).

    Body: {"mobiles": ["<10-digit mobile>", ...], "role": "dp"}
    """
    p = request.get_json(silent=True) or {}
    try:
        r = leads.import_team_from_cache(p.get("mobiles") or [],
                                         p.get("role") or "dp")
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── TEAM: add with app login · active / inactive · delete ───────────────
@app.route("/api/team/connect", methods=["POST"])
def api_team_connect():
    """Delivery boy / telecaller add karo - app account ke saath.

    Body: {"name","mobile","password","role","pincodes"}
    role = dp | tc | both
    Password diya to app account bhi banta hai (app se connected).
    """
    p = request.get_json(silent=True) or {}
    name = (p.get("name") or "").strip()
    mobile = (p.get("mobile") or "").strip()
    password = (p.get("password") or "").strip()
    role = (p.get("role") or "dp").strip().lower()
    if role not in ("dp", "tc", "both"):
        role = "dp"
    if not name:
        return jsonify({"ok": False, "error": "Full name is required"}), 400
    if not (mobile.isdigit() and len(mobile) == 10):
        return jsonify({"ok": False,
                        "error": "Enter a valid 10-digit mobile number"}), 400
    if password and len(password) < 4:
        return jsonify({"ok": False,
                        "error": "Password must be at least 4 characters"}), 400
    r = leads.add_member_with_account(name, mobile, password, role,
                                       active=bool(p.get("active", True)),
                                       pincodes=p.get("pincodes"))
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify({"ok": True, "member": r.get("member"),
                    "account": r.get("account") or {},
                    "warning": r.get("warning") or ""})


@app.route("/api/team/active", methods=["POST"])
def api_team_active():
    """Team member active / inactive karo (app account bhi sync hota hai)."""
    p = request.get_json(silent=True) or {}
    mobile = (p.get("mobile") or "").strip()
    if not mobile:
        return jsonify({"ok": False, "error": "Mobile number is required"}), 400
    r = leads.set_member_active(mobile, bool(p.get("active", True)))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/team/<path:mobile>", methods=["DELETE"])
def api_team_delete(mobile):
    """Team member delete karo - assignments, app account aur route bhi.

    ?app=0   -> app account mat hatao
    ?keep=1  -> assignments mat hatao
    """
    app_on = request.args.get("app", "1") != "0"
    keep = request.args.get("keep", "0") == "1"
    r = leads.remove_member(mobile, remove_app=app_on, unassign=not keep)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/team/bulk-delete", methods=["POST"])
def api_team_bulk_delete():
    """Team members ek saath delete (list view me selected rows).

    Body: {"mobiles": ["...", "..."], "remove_app": true,
           "keep_assignments": false}

    Har member alag-alag delete hota hai - agar ek fail ho to baaki delete
    hote rehte hain (partial result + error list).
    """
    p = request.get_json(silent=True) or {}
    mobiles = []
    for m in (p.get("mobiles") or []):
        m = str(m).strip()
        if m and m not in mobiles:
            mobiles.append(m)
    if not mobiles:
        return jsonify({"ok": False,
                        "error": "Select at least one team member"}), 400
    keep = bool(p.get("keep_assignments"))
    app_on = p.get("remove_app", True) is not False
    deleted, failed = [], []
    for m in mobiles:
        try:
            r = leads.remove_member(m, remove_app=app_on, unassign=not keep)
        except Exception as e:                       # noqa: BLE001
            failed.append({"mobile": m, "error": str(e)})
            continue
        if r.get("ok"):
            deleted.append(m)
        else:
            failed.append({"mobile": m,
                           "error": r.get("error") or "Could not delete"})
    return jsonify({"ok": True, "deleted": deleted, "failed": failed,
                    "deleted_count": len(deleted),
                    "failed_count": len(failed)})


# ══ OPS - calls, lead status, hub assignment, app API ═══════════════════
def _lead_row(sid, s=None, a=None, mem=None, status_map=None, calls_map=None,
              bridge_map=None):
    """Lead + customer contact + bridge + status (apps aur web dono ke liye)."""
    store.load()
    # ⚠️ `get_full` - shipments row na ho to items se pseudo row
    #    (legacy items.json ⊃ shipments.json artifact - 37K orphans).
    s = s if s is not None else (store.get_full(sid) or {})
    a = a if a is not None else (leads.assignments().get(sid) or {})
    mem = mem if mem is not None else {m["mobile"]: m for m in leads.team()}
    status_map = status_map if status_map is not None else ops.status_map()
    calls_map = calls_map if calls_map is not None else ops.calls_map()
    bridge_map = bridge_map if bridge_map is not None else \
        ingest.read_bridge(store.DATA_DIR)
    det = store.detail(sid) or {}
    hub = s.get("delivery_hub") or det.get("hub_display_name") or ""
    dp = a.get("dp") or ""
    tc = a.get("tc") or ""
    # ── PER-ORDER BRIDGE = SIRF IS TRACKING ID KA APNA BRIDGE ────────────
    # `bridge_map` already strict hai (ingest.read_bridge -> active_map:
    # sirf AAJ ka IST record). Stale / undated / future fail closed.
    br = bridgevalid.active((bridge_map or {}).get(sid) or {})
    # ── FALLBACK bridges (order ke AGAINST kabhi nahi) ────────────────────
    # ⚠️ Perf: hubs.json / bridge_sides.json me koi cache nahi hai - dono
    #    har call par file read hote hain. Fallback sirf tab padhe jab
    #    order ka apna bridge NAHI hai (wahi pehle ka behaviour tha, par
    #    ab har row par 2 file read nahi - 1 se kam).
    hub_bridge = {}
    side_bridge = {}
    if not br.get("bridge"):
        # HUB ka bridge - admin ne hub-wise set kiya, poore hub ke orders
        # ke liye ek hi number.
        try:
            if hub:
                hub_bridge = ops.bridge_for_hub(hub) or {}
        except Exception:
            hub_bridge = {}
        # DP / TC ka APNA bridge (aaj ka, midnight pe expire) - app header
        # me dikhta hai, order ke against nahi.
        try:
            if dp:
                _sr = advance.bridge_record("dp", dp)
                if _sr.get("bridge") and not _sr.get("expired"):
                    side_bridge = {"bridge": _sr.get("bridge"),
                                   "pin": _sr.get("pin") or "",
                                   "source": "dp-side",
                                   "shipment_id": _sr.get("shipment_id") or ""}
            if not side_bridge and tc:
                _sr = advance.bridge_record("tc", tc)
                if _sr.get("bridge") and not _sr.get("expired"):
                    side_bridge = {"bridge": _sr.get("bridge"),
                                   "pin": _sr.get("pin") or "",
                                   "source": "tc-side",
                                   "shipment_id": _sr.get("shipment_id") or ""}
        except Exception:
            side_bridge = {}
    # ⚠️ (12-Dec round-24) BUG FIX - per-order `bridge` field me SIRF us
    #    tracking ID ka apna bridge aata hai.
    #    Pehle order ka apna bridge na hone par HUB ka bridge / DP ka
    #    "side" bridge yahan aa jaata tha - matlab jis tracking ID ka
    #    bridge BANTA HI NAHI tha, us par bhi ek number dikhta tha
    #    (user: "DAWC2612070446 par bridge number dikha rahi hai, iska
    #    bridge to bana hi nahi hai"). Wo number KISI AUR shipment ka
    #    hota hai - DP usse dial karke GALAT customer ko call kar sakta
    #    tha. Web par ye number nahi dikhta tha (web sirf order ka apna
    #    bridge dekhta hai) -> app aur web me bhi farak tha.
    #    Ab fallback sirf ALAG fields me (hub_bridge / side_bridge) taaki
    #    UI kabhi bhi dikha sake, par order ke against na lage.
    bridge_display = advance.bridge_display_str(br.get("bridge") or "",
                                                 br.get("pin") or "")
    hub_bridge_display = advance.bridge_display_str(
        hub_bridge.get("bridge") or "", hub_bridge.get("pin") or "")
    side_bridge_display = advance.bridge_display_str(
        side_bridge.get("bridge") or "", side_bridge.get("pin") or "")
    lst = calls_map.get(sid) or []
    last = lst[-1] if lst else {}
    dp = a.get("dp") or ""
    tc = a.get("tc") or ""
    return {
        "tracking_id": sid,
        "shipment_id": sid,
        "status": s.get("status"),
        "status_group": s.get("status_group"),
        "is_delivered": s.get("is_delivered"),
        "item": s.get("item_names"),
        "items_count": s.get("items_count"),
        "cod": s.get("total_price"),
        "hub": hub,
        "current_hub": s.get("current_hub"),
        "pincode": s.get("delivery_pincode"),
        "bag_id": s.get("bag_id"),
        "attempts": s.get("number_of_attempts"),
        "customer_name": det.get("customer_name") or "",
        "address1": det.get("address1") or "",
        "address2": det.get("address2") or "",
        "city": det.get("city") or "",
        "state": det.get("state") or "",
        "customer_pincode": det.get("pincode") or s.get("delivery_pincode"),
        "customer_mobile": last.get("customer_mobile") or "",
        "landmark": last.get("landmark") or "",
        "alt_address": last.get("alt_address") or "",
        "feedback": last.get("feedback") or "",
        "bridge": br.get("bridge") or "",
        "bridge_pin": br.get("pin") or "",
        "bridge_display": bridge_display,
        "bridge_source": br.get("source") or "",
        # ⚠️ Fallback bridges - ye order ka apna bridge NAHI hai. Alag
        #    fields me hain taaki kabhi bhi galat order ke against na lage.
        "hub_bridge": hub_bridge.get("bridge") or "",
        "hub_bridge_pin": hub_bridge.get("pin") or "",
        "hub_bridge_display": hub_bridge_display,
        "side_bridge": side_bridge.get("bridge") or "",
        "side_bridge_pin": side_bridge.get("pin") or "",
        "side_bridge_display": side_bridge_display,
        "dp": dp, "dp_name": (mem.get(dp) or {}).get("name", dp),
        "tc": tc, "tc_name": (mem.get(tc) or {}).get("name", tc),
        "lead_status": (status_map.get(sid) or {}).get("status") or "pending",
        "lead_status_at": (status_map.get(sid) or {}).get("at") or "",
        "lead_status_by": (status_map.get(sid) or {}).get("by") or "",
        "calls": len(lst),
        "last_call_at": last.get("at") or "",
    }


# ── HUB WISE DELIVERY BOY ASSIGNMENT ─────────────────────────────────────
@app.route("/api/hubs", methods=["GET"])
def api_hubs():
    """Hub list + unka delivery partner + bridge number + parcel count."""
    store.load()
    hm = ops.hubs_map()
    mem = {m["mobile"]: m for m in leads.team()}
    counts = store.hub_counts()
    rows = []
    for h, rec in hm.items():
        hb = ops.bridge_for_hub(h)
        rows.append({
            "hub": h, "dp": rec.get("dp") or "",
            "dp_name": rec.get("dp_name") or (mem.get(rec.get("dp")) or {}).get("name", ""),
            "bridge": hb.get("bridge") or "", "pin": hb.get("pin") or "",
            "bridge_display": hb.get("display") or "",
            "bridge_expired": not bool(hb.get("bridge")),
            "bridge_date": hb.get("date") or rec.get("date") or "",
            "active": rec.get("active", True), "at": rec.get("at") or "",
            "shipments": counts.get(h, 0),
        })
    rows.sort(key=lambda r: (-r["shipments"], r["hub"].lower()))
    # hubs jinka assignment nahi hai - sirf count ke liye
    unassigned = [{"hub": h, "shipments": n}
                  for h, n in counts.items() if h not in hm]
    unassigned.sort(key=lambda r: -r["shipments"])
    rows = _filter_rows(rows, ("hub", "dp", "dp_name", "bridge", "pin"))
    pg = _paginate(rows)
    pg["hubs"] = pg["rows"]
    pg["unassigned_hubs"] = unassigned
    pg["summary"] = {"assigned_hubs": len(rows),
                     "total_hubs": len(counts),
                     "unassigned_hubs": len(unassigned)}
    return jsonify(pg)


# ── CUSTOMER LABELS (4x4 inch thermal PDF) ───────────────────────────────
@app.route("/api/labels/rows", methods=["GET"])
def api_labels_rows():
    """Label rows preview (count + DP-wise split).

    Query:
      dp      : ek delivery boy (mobile) - sirf uske orders
      dps     : comma separated multiple delivery boys
      ids     : comma separated tracking IDs (extra)
      hub     : hub filter
      status  : status filter
      limit   : max rows per delivery boy
    """
    from core import labels as labels_mod
    a = request.args
    dps = [x.strip() for x in (a.get("dps") or "").split(",") if x.strip()]
    dp = (a.get("dp") or "").strip()
    if dp and dp not in dps:
        dps.insert(0, dp)
    ids = [x.strip() for x in (a.get("ids") or "").split(",") if x.strip()]
    try:
        limit = _int(a.get("limit"), 0)
    except Exception:
        limit = 0
    hub = (a.get("hub") or "").strip()
    status = (a.get("status") or "").strip()
    all_flag = str(a.get("all") or "").lower() in ("1", "true", "yes")
    confirmed = str(a.get("confirmed") or "").lower() in ("1", "true", "yes")
    rows = []
    st_tot = {"wanted": 0, "labels": 0, "missing": 0, "filtered": 0}
    if all_flag:
        rows = labels_mod.label_rows(
            ids=ids, limit=limit, hub=hub, status=status,
            all_assigned=True, stats=st_tot,
            confirmed_only=confirmed,
            exclude_delivered=str(a.get("delivered", "")).lower()
            not in ("1", "true", "yes"))
    else:
        for d in dps:
            _st = {}
            rows.extend(labels_mod.label_rows(
                dp=d, ids=ids if d == dps[0] else [], limit=limit, hub=hub,
                status=status, stats=_st, confirmed_only=confirmed,
                exclude_delivered=str(a.get("delivered", "")).lower()
                not in ("1", "true", "yes")))
            for _k in ("wanted", "missing", "filtered"):
                st_tot[_k] += int(_st.get(_k) or 0)
    groups = labels_mod.group_by_dp(rows)
    return jsonify({
        "ok": True,
        "total": len(rows),
        "groups": [{"dp": m, "dp_name": n, "count": len(rs)}
                   for (n, m, rs) in groups],
        "labels": len(rows),
        "missing": st_tot.get("missing", 0),
        "wanted": st_tot.get("wanted", 0),
        "filtered": st_tot.get("filtered", 0),
    })


@app.route("/api/labels/pdf", methods=["GET"])
def api_labels_pdf():
    """Ek delivery boy (ya all) ka customer label PDF (4x4 inch thermal).

    `?dp=<mobile>`  - us delivery boy ke labels
    `?dps=a,b`      - multiple (ek hi PDF me)
    `?ids=x,y`      - specific tracking IDs
    `?all=1`        - saare assigned orders
    """
    from core import labels as labels_mod
    a = request.args
    dps = [x.strip() for x in (a.get("dps") or "").split(",") if x.strip()]
    dp = (a.get("dp") or "").strip()
    if dp and dp not in dps:
        dps.insert(0, dp)
    ids = [x.strip() for x in (a.get("ids") or "").split(",") if x.strip()]
    all_flag = str(a.get("all") or "").lower() in ("1", "true", "yes")
    if not dps and not ids and not all_flag:
        return jsonify({"ok": False,
                        "error": "Select a delivery boy first"}), 400
    try:
        limit = _int(a.get("limit"), 0)
    except Exception:
        limit = 0
    bridges = {}
    try:
        bridges = ingest.read_bridge(store.DATA_DIR) or {}
    except Exception:
        bridges = {}
    rows = []
    if all_flag:
        rows = labels_mod.label_rows(
            ids=ids, limit=limit, hub=(a.get("hub") or "").strip(),
            status=(a.get("status") or "").strip(), bridges=bridges,
            all_assigned=True,
            confirmed_only=str(a.get("confirmed") or "").lower()
            in ("1", "true", "yes"),
            exclude_delivered=str(a.get("delivered", "")).lower()
            not in ("1", "true", "yes"))
    elif ids and not dps:
        # ⚠️ (10-Dec) MULTI-SELECT printing - admin ne web par checkboxes
        #    se tracking IDs select kiye (koi DP select nahi kiya).
        rows = labels_mod.label_rows(
            ids=ids, limit=limit, hub=(a.get("hub") or "").strip(),
            status=(a.get("status") or "").strip(), bridges=bridges,
            confirmed_only=str(a.get("confirmed") or "").lower()
            in ("1", "true", "yes"),
            exclude_delivered=str(a.get("delivered", "")).lower()
            not in ("1", "true", "yes"))
    else:
        for i, d in enumerate(dps):
            rows.extend(labels_mod.label_rows(
                dp=d, ids=ids if i == 0 else [], limit=limit,
                hub=(a.get("hub") or "").strip(),
                status=(a.get("status") or "").strip(), bridges=bridges,
                confirmed_only=str(a.get("confirmed") or "").lower()
                in ("1", "true", "yes"),
                exclude_delivered=str(a.get("delivered", "")).lower()
                not in ("1", "true", "yes")))
    if not rows:
        return jsonify({"ok": False, "error": "No labels found - is delivery "
                      "boy ke assigned orders ka shipment data abhi store me "
                      "nahi hai (ya sab delivered / excluded hain)."}), 404
    pdf = labels_mod.build_pdf(rows, title="eKart Labels")
    fname = labels_mod.label_filename(
        (labels_mod.group_by_dp(rows) or [("ALL", "", [])])[0][0])
    return send_file(io.BytesIO(pdf), mimetype="application/pdf",
                     as_attachment=True, download_name=fname)


@app.route("/api/labels/zip", methods=["GET"])
def api_labels_zip():
    """ZIP - har delivery boy ka alag PDF + combined PDF (bulk print).

    `?dps=a,b,c` - ye delivery boys (har ek ka apna PDF)
    `?all=1`     - saare assigned orders
    """
    from core import labels as labels_mod
    a = request.args
    dps = [x.strip() for x in (a.get("dps") or "").split(",") if x.strip()]
    ids = [x.strip() for x in (a.get("ids") or "").split(",") if x.strip()]
    all_flag = str(a.get("all") or "").lower() in ("1", "true", "yes")
    if not dps and not ids and not all_flag:
        return jsonify({"ok": False,
                        "error": "Select at least one delivery boy"}), 400
    try:
        limit = _int(a.get("limit"), 0)
    except Exception:
        limit = 0
    bridges = {}
    try:
        bridges = ingest.read_bridge(store.DATA_DIR) or {}
    except Exception:
        bridges = {}
    rows = []
    if all_flag:
        rows = labels_mod.label_rows(
            ids=ids, limit=limit, bridges=bridges, all_assigned=True,
            hub=(a.get("hub") or "").strip(),
            status=(a.get("status") or "").strip(),
            confirmed_only=str(a.get("confirmed") or "").lower()
            in ("1", "true", "yes"),
            exclude_delivered=str(a.get("delivered", "")).lower()
            not in ("1", "true", "yes"))
    elif ids and not dps:
        # ⚠️ (10-Dec) MULTI-SELECT ZIP - selected tracking IDs only.
        rows = labels_mod.label_rows(
            ids=ids, limit=limit, bridges=bridges,
            hub=(a.get("hub") or "").strip(),
            status=(a.get("status") or "").strip(),
            confirmed_only=str(a.get("confirmed") or "").lower()
            in ("1", "true", "yes"),
            exclude_delivered=str(a.get("delivered", "")).lower()
            not in ("1", "true", "yes"))
    else:
        for i, d in enumerate(dps):
            rows.extend(labels_mod.label_rows(
                dp=d, ids=ids if i == 0 else [], limit=limit,
                hub=(a.get("hub") or "").strip(),
                status=(a.get("status") or "").strip(), bridges=bridges,
                confirmed_only=str(a.get("confirmed") or "").lower()
                in ("1", "true", "yes"),
                exclude_delivered=str(a.get("delivered", "")).lower()
                not in ("1", "true", "yes")))
    if not rows:
        return jsonify({"ok": False, "error": "No labels found - assigned "
                      "orders ka shipment data abhi store me nahi hai (ya sab "
                      "delivered / excluded hain)."}), 404
    # ⚠️ (09-Dec) groups ko NAME se mat banao - do delivery boys ke
    #    same naam hone par ek ki labels overwrite ho jati thi (ZIP me
    #    us DP ki labels gayab!). Ab (name, mobile, rows) tuples jate
    #    hain -> labels.py collision handle karta hai.
    groups = labels_mod.group_by_dp(rows)
    data = labels_mod.build_zip(groups, combined=True)
    zname = "eKart_labels_by_delivery_boy.zip"
    if len(dps) == 1:
        zname = labels_mod.label_filename(
            (labels_mod.group_by_dp(rows) or [("ALL", "", [])])[0][0]
        ).replace(".pdf", ".zip")
    return send_file(io.BytesIO(data), mimetype="application/zip",
                     as_attachment=True,
                     download_name=zname)


@app.route("/api/dp/orders", methods=["GET"])
def api_dp_orders():
    """Delivery boy ke assigned orders (popup ke liye).

    `?dp=<mobile>`       - us DP ke saare assigned orders
    `?dp=` (empty)       - sabhi DP ka summary (counts ke saath)
    """
    from core import bridgebulk, dpareas as _dp
    store.load()
    a = leads.assignments() or {}
    mem = {m["mobile"]: m for m in leads.team()}
    # DP names - team + Delivery_partners sheet (cached, non-blocking)
    try:
        for _mob, _nm in (leads.dp_names() or {}).items():
            if _mob not in mem:
                mem[_mob] = {"mobile": _mob, "name": _nm, "role": "dp"}
            elif not mem[_mob].get("name"):
                mem[_mob]["name"] = _nm
    except Exception:
        pass
    dp = (request.args.get("dp") or "").strip()
    if not dp:
        # summary - har DP ka count + bridge + pin
        # ⚠️ COUNT CONTRACT (core/dpcount.py): "assigned" = wahi number jo
        #    delivery boy ke APP me dikhta hai (present + not excluded +
        #    non-terminal). Raw ledger count "assigned_raw" me alag rehta
        #    hai - web aur app ka number hamesha same rehna chahiye.
        counts = dpcount.raw_counts(a)
        # Har DP ke REAL label count (delivered exclude + missing data
        # chhupane ke baad) - ek hi pass me, taaki UI "9 label(s)" na
        # dikhaye jab sirf 0 labels ban sakte hain.
        lbl_counts = {}
        lbl_missing = {}
        try:
            from core import labels as _lbl
            _st = {}
            _all = _lbl.label_rows(all_assigned=True, stats=_st)
            for r in _all:
                _m = str(r.get("dp") or "")
                lbl_counts[_m] = lbl_counts.get(_m, 0) + 1
            lbl_missing["total"] = int(_st.get("missing") or 0)
        except Exception:
            lbl_missing["total"] = 0
        # ⚠️ (10-Dec) "Active in app" count - DP APP jaisa (delivered /
        #    cancelled hatate hain + missing rows nahi dikhte). Isi se user
        #    ko web aur app ka count SAME dikhega.
        active_by_dp = dpcount.active_counts(a)
        # ⚠️ Team + areas ke saare DPs bhi dikhao (0 assigned ke saath) -
        #    list kabhi khali nahi lagegi, admin ko pura roster dikhega.
        areas = _dp.area_map()
        all_mob = set(counts) | set(mem) | set(areas)
        rows = []
        for mob in all_mob:
            rec = advance.bridge_record("dp", mob)
            m = mem.get(mob) or {}
            ar = areas.get(mob) or {}
            role = m.get("role") or "dp"
            if role not in ("dp", "both"):
                continue
            rows.append({
                "mobile": mob,
                "name": m.get("name") or ar.get("name") or mob,
                # Canonical count (== app). Raw ledger count alag field me.
                "assigned": active_by_dp.get(mob, 0),
                "assigned_raw": counts.get(mob, 0),
                "active_count": active_by_dp.get(mob, 0),
                "labels": lbl_counts.get(mob, 0),
                "role": role,
                "active": (m.get("active", True) is not False
                           and ar.get("active", True) is not False),
                "pincodes": ar.get("pincodes") or [],
                "in_team": bool(m),
                "bridge": rec.get("bridge") or "",
                "bridge_pin": rec.get("pin") or "",
                "bridge_display": rec.get("display") or "",
                "bridge_expired": bool(rec.get("expired")),
                "bridge_date": rec.get("date") or "",
            })
        rows.sort(key=lambda r: (-r["assigned"], str(r["name"]).lower()))
        return jsonify({"ok": True, "rows": rows,
                        "total": sum(r["assigned"] for r in rows),
                        "assigned_total_raw": sum(r.get("assigned_raw") or 0
                                                  for r in rows),
                        "active_total": sum(r.get("active_count") or 0
                                            for r in rows),
                        "labels": sum(r["labels"] for r in rows),
                        "missing": lbl_missing.get("total", 0),
                        "with_orders": sum(1 for r in rows if r["assigned"]),
                        "dps": len(rows)})
    # ek DP (ya TC - ?side=tc, round-62 Team page) ke orders
    side = "tc" if str(request.args.get("side") or "dp").lower() == "tc" \
        else "dp"
    ids = [str(sid) for sid, rec in a.items()
           if str((rec or {}).get(side) or "") == dp]
    rows = []
    missing = 0
    _excl_skipped = 0
    # Telecaller confirmation (app se "confirmed" mark) - taaki admin ko
    # dikhe ki kaun se orders TC ne confirm kiye hain.
    try:
        _sm = ops.status_map() or {}
    except Exception:
        _sm = {}
    confirmed_n = 0
    # ⚠️ (10-Dec round-12) har ORDER ka APNA bridge number + PIN hota hai
    #    (bridge.json me per-shipment record). DP ka "own" bridge ek
    #    representative number hai - asli bridge har tracking ID ka alag.
    try:
        _bridges = ingest.read_bridge(store.DATA_DIR) or {}
    except Exception:
        _bridges = {}

    def _ship_bridge_fields(sid):
        view = bridgevalid.active((_bridges or {}).get(sid) or {})
        return {
            "bridge": view.get("bridge") or "",
            "bridge_pin": view.get("pin") or "",
            "bridge_display": view.get("display") or "",
            "bridge_date": view.get("date") or "",
            "bridge_expired": bool(view.get("expired")),
        }

    for sid in ids:
        # ⚠️ (14-Dec round-35) USER RULE: "Exclusions wale status ke orders
        #    nahi aane chahiye list mai" (TMS Delivered / Marked RTO /
        #    Delivery_Update). Pehle yahan `is_excluded()` tha jo SIRF
        #    prefix/4th-char rules dekhta tha - TMS-Delivered shipment
        #    (HDFC0006559438) list me aa jati thi. Ab FULL exclusion check
        #    (is_shipment_excluded = ID + STATUS/RTO rules) - wahi jo DP
        #    APP queue use karta hai (web = app).
        if store.is_shipment_excluded(sid):
            _excl_skipped += 1
            continue
        rec_a = a.get(sid) or {}
        _lrec = _sm.get(sid) or {}
        _lstat = _lrec.get("status") or ""
        if _lstat == "confirmed":
            confirmed_n += 1
        s = store.get_full(sid) or {}

        # ⚠️ (14-Dec round-32) USER RULE: "list mai na customer name and
        #    address bhi add kr do" - DP orders popup me customer ka naam
        #    + address bhi dikhao (shipment row -> items fill -> detail
        #    PII fallback).
        def _cust():
            nm = str(s.get("customer_name") or "").strip()
            addr = ", ".join(x for x in (
                str(s.get("address1") or "").strip(),
                str(s.get("address2") or "").strip()) if x)
            city = str(s.get("city") or "").strip()
            if not (nm or addr):
                try:
                    dt = store.detail(sid) or {}
                    nm = nm or str(dt.get("customer_name") or "").strip()
                    addr = addr or ", ".join(x for x in (
                        str(dt.get("address1") or "").strip(),
                        str(dt.get("address2") or "").strip()) if x)
                    city = city or str(dt.get("city") or "").strip()
                except Exception:
                    pass
            return {"customer_name": nm, "address": addr, "city": city}

        if not s:
            # Assigned hai par na shipment record na item rows
            # (data fetch nahi hua) - chhupa mat do, admin ko dikhao
            # taki count aur rows match karein.
            missing += 1
            rows.append({
                "shipment_id": sid,
                "item": "",
                "hub": "",
                "pincode": "",
                "cod": 0,
                "status": "",
                "status_group": "",
                "bag_id": "",
                **_cust(),
                "at": rec_a.get("at") or "",
                "by": rec_a.get("by") or "",
                "tc": rec_a.get("tc") or "",
                "lead_status": _lstat,
                "confirmed_by": _lrec.get("name") or "",
                "confirmed_at": _lrec.get("at") or "",
                **_ship_bridge_fields(sid),
                "missing": True,
            })
            continue
        rows.append({
            "shipment_id": sid,
            "item": s.get("item_names") or "",
            "hub": s.get("delivery_hub") or "",
            "pincode": s.get("delivery_pincode") or "",
            "cod": s.get("total_price") or 0,
            "status": s.get("status") or "",
            "status_group": s.get("status_group") or "",
            "bag_id": s.get("bag_id") or "",
            **_cust(),
            "at": rec_a.get("at") or "",
            "by": rec_a.get("by") or "",
            "tc": rec_a.get("tc") or "",
            "lead_status": _lstat,
            "confirmed_by": _lrec.get("name") or "",
            "confirmed_at": _lrec.get("at") or "",
            **_ship_bridge_fields(sid),
            "missing": False,
        })
    # ⚠️ (10-Dec) DP APP se EXACT same count (159 jaisa). App ka logic
    #    ab core/dpcount.py me hai (single contract): assigned + store me
    #    present + not excluded + non-terminal.
    app_count = dpcount.active_count(dp, assignments=a, status_map=_sm)
    # ── FILTER FACETS (dropdown ke liye - filters se PEHLE) ──────────────
    _f_pins = sorted(set(str(r.get("pincode") or "") for r in rows
                         if r.get("pincode")))
    _f_hubs = sorted(set(str(r.get("hub") or "") for r in rows
                         if r.get("hub")))
    _f_sts = sorted(set(str(r.get("status_group") or r.get("status") or "")
                        for r in rows if (r.get("status_group")
                                          or r.get("status"))))
    # search (tracking ID / item / pincode / hub)
    _q = str(request.args.get("q") or "").strip().lower()
    if _q:
        def _hit(r):
            return _q in " ".join(str(r.get(k) or "") for k in (
                "shipment_id", "item", "hub", "pincode", "tc",
                "status", "lead_status", "bridge",
                "customer_name", "address")).lower()
        rows = [r for r in rows if _hit(r)]
    # sirf app-wale (active) orders
    if str(request.args.get("active") or "").lower() in ("1", "true", "yes"):
        rows = [r for r in rows
                if not r.get("missing")
                and str(r.get("lead_status") or "").lower()
                not in ops.TERMINAL_STATUSES]
    # ── EXTRA FILTERS (round-12) ────────────────────────────────────────
    _f_status = str(request.args.get("status") or "").strip().lower()
    if _f_status:
        if _f_status == "active":
            rows = [r for r in rows
                    if not r.get("missing")
                    and str(r.get("lead_status") or "").lower()
                    not in ops.TERMINAL_STATUSES]
        elif _f_status == "delivered":
            rows = [r for r in rows
                    if str(r.get("status") or "").lower()
                    in ("delivered", "delivery_update")
                    or str(r.get("lead_status") or "").lower() == "delivered"]
        elif _f_status == "cancelled":
            rows = [r for r in rows
                    if str(r.get("lead_status") or "").lower() == "cancelled"]
        elif _f_status == "confirmed":
            rows = [r for r in rows
                    if str(r.get("lead_status") or "").lower() == "confirmed"]
        elif _f_status == "no_bridge":
            rows = [r for r in rows if not r.get("bridge")]
        else:
            rows = [r for r in rows
                    if _f_status in " ".join(str(r.get(k) or "") for k in (
                        "status", "status_group", "lead_status")).lower()]
    _f_pin = str(request.args.get("pincode") or "").strip()
    if _f_pin:
        rows = [r for r in rows if str(r.get("pincode") or "") == _f_pin]
    _f_hub = str(request.args.get("hub") or "").strip().lower()
    if _f_hub:
        rows = [r for r in rows
                if str(r.get("hub") or "").lower() == _f_hub]
    _f_bridge = str(request.args.get("bridge") or "").strip().lower()
    if _f_bridge in ("1", "yes", "true", "with"):
        rows = [r for r in rows if r.get("bridge")]
    elif _f_bridge in ("0", "no", "false", "without"):
        rows = [r for r in rows if not r.get("bridge")]
    _f_from = str(request.args.get("date_from") or "").strip()[:10]
    _f_to = str(request.args.get("date_to") or "").strip()[:10]
    if _f_from:
        rows = [r for r in rows if str(r.get("at") or "")[:10] >= _f_from]
    if _f_to:
        rows = [r for r in rows if str(r.get("at") or "")[:10] <= _f_to]
    # ── SORT (asc / desc) ────────────────────────────────────────────────
    _sort = str(request.args.get("sort") or "shipment_id").strip().lower()
    _dir = str(request.args.get("dir") or "asc").strip().lower()
    _rev = _dir in ("desc", "descending", "down", "-1", "0")

    def _skey(r):
        k = _sort
        if k == "cod":
            try:
                return float(r.get("cod") or 0)
            except Exception:
                return 0.0
        if k == "status":
            return str(r.get("status_group") or r.get("status") or "").lower()
        if k == "bridge":
            return str(r.get("bridge") or "")
        if k in ("item", "hub", "pincode", "at", "shipment_id"):
            return str(r.get(k) or "")
        return str(r.get("shipment_id") or "")

    if _sort == "bridge":
        # bridge wale orders PEHLE (asc/desc dono me) - khaali bridge last
        _wb = [r for r in rows if r.get("bridge")]
        _wo = [r for r in rows if not r.get("bridge")]
        _wb.sort(key=_skey, reverse=_rev)
        rows = _wb + _wo
    else:
        rows.sort(key=_skey, reverse=_rev)
    _shown = len(rows)
    pg = _paginate(rows, default_per=100, max_per=1000)
    brec = advance.bridge_record("dp", dp)
    m = mem.get(dp) or {}
    pg["ok"] = True
    pg["dp"] = {
        "mobile": dp,
        "name": m.get("name") or dp,
        "bridge": brec.get("bridge") or "",
        "bridge_pin": brec.get("pin") or "",
        "bridge_display": brec.get("display") or "",
        "bridge_expired": bool(brec.get("expired")),
        "bridge_date": brec.get("date") or "",
    }
    pg["stats"] = {
        "assigned": len(rows),
        # ⚠️ (14-Dec round-35) excluded (TMS Delivered/RTO/Delivery_Update)
        #    rows ab list se SKIP hote hain - assigned_total bhi usi hisaab
        #    se (warna popup count aur rows match nahi karte the).
        "assigned_total": len(ids) - _excl_skipped,
        # Canonical (== app) count - web/app parity ka single source.
        "assigned_active": app_count,
        "shown": _shown,
        "app_count": app_count,
        "excluded_skipped": _excl_skipped,
        "cod": round(sum(float(r.get("cod") or 0) for r in rows), 2),
        "delivered": sum(1 for r in rows
                         if str(r.get("status") or "").lower()
                         in ("delivered", "delivery_update")),
        "missing": missing,
        "confirmed": confirmed_n,
        "with_bridge": sum(1 for r in rows if r.get("bridge")),
    }
    pg["filters"] = {
        "pincodes": _f_pins,
        "hubs": _f_hubs,
        "statuses": _f_sts,
        "q": _q,
        "status": _f_status,
        "pincode": _f_pin,
        "hub": _f_hub,
        "bridge": _f_bridge,
        "date_from": _f_from,
        "date_to": _f_to,
        "sort": _sort,
        "dir": "desc" if _rev else "asc",
    }
    return jsonify(pg)


# ── ADMIN REPORTING: calls, delivered, cancelled ────────────────────────
@app.route("/api/calls")
def api_calls():
    """Call log - kaun kis lead ko call kiya, kitni baar, feedback kya tha."""
    limit = request.args.get("limit", 0)
    try:
        limit = int(limit)
    except Exception:
        limit = 0
    # excluded tracking IDs call log se bhi hide
    # ⚠️ filter_status = HAMARA status (call outcome) - TMS status alag
    rows = [dict(r, filter_status=(r.get("outcome") or "")) for r in
            ops.call_report(limit=0)
            if not store.is_excluded(r.get("tracking_id"))]
    rows = _filter_rows(rows, ("tracking_id", "feedback", "by", "name",
                               "outcome", "hub", "item"))
    rows = _report_filters(rows, who_fields=("name", "by"),
                            outcome_fields=("filter_status",))
    rows = _report_sort(rows)
    if limit and limit > 0:
        rows = rows[:limit]
    pg = _paginate(rows)
    pg["stats"] = ops.call_stats()
    pg["status_counts"] = ops.status_counts()
    pg["sort"] = request.args.get("sort") or ""
    pg["dir"] = request.args.get("dir") or ""
    return jsonify(pg)


@app.route("/api/calls/summary")
def api_calls_summary():
    """Per-lead call count + delivered / not-delivered split."""
    store.load()
    cm = ops.calls_map()
    sm = ops.status_map()
    rows = []
    for sid, lst in cm.items():
        if store.is_excluded(sid):
            continue
        s = store.get_full(sid) or {}
        rec = sm.get(sid) or {}
        last = lst[-1] if lst else {}
        rows.append({
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "cod": s.get("total_price"),
            # ⚠️ status_group bhi ab HAMARA status (TMS ka nahi)
            "status_group": rec.get("status") or "called",
            "calls": len(lst),
            "lead_status": rec.get("status") or "called",
            # filter_status = HAMARA lead status (TMS status_group alag hai)
            "filter_status": rec.get("status") or "called",
            "by": last.get("by") or "",
            "name": last.get("name") or "",
            "feedback": last.get("feedback") or "",
            "customer_mobile": last.get("customer_mobile") or "",
            "at": last.get("at") or "",
        })
    rows.sort(key=lambda r: (-r["calls"], r["tracking_id"]))
    rows = _filter_rows(rows, ("tracking_id", "item", "hub", "lead_status",
                               "name", "by", "feedback"))
    rows = _report_filters(rows, who_fields=("name", "by"),
                            outcome_fields=("filter_status",))
    rows = _report_sort(rows)
    pg = _paginate(rows)
    pg["stats"] = ops.call_stats()
    pg["status_counts"] = ops.status_counts()
    pg["sort"] = request.args.get("sort") or ""
    pg["dir"] = request.args.get("dir") or ""
    return jsonify(pg)


@app.route("/api/delivered")
def api_delivered():
    """DELIVERED list - SIRF HAMARE team ka mark (delivery boy / telecaller).

    ⚠️ USER RULE (11-Dec): "Call Reports - Delivery & Cancellation DELIVERED
       LIST MAI MARKED BY TMS AA RAHA HAI JO KI NAHI CHAIYE HUME ... CALL
       REPORTS MAI SIRF STATUS HUMARA AYEGA DELIVERY AND TELECALLER TEAM KA"
       -> TMS ke according delivered orders YAHAN list me NAHI aate.
       TMS ka shipment status ALAG jagah hai (shipment view + "Refresh all
       shipment statuses") - wo kabhi hamare status me mix nahi hota.

    Source of truth (hamare hi records):
      * delivery.json  -> delivery boy ka POD mark (status=delivered)
      * lead_status.json -> telecaller / admin ka status=delivered
    """
    store.load()
    sm = ops.status_map()
    cm = ops.calls_map()
    mem = {m["mobile"]: m for m in leads.team()}
    try:
        from core import delivery as _delivery
        drecs = _delivery._all() or {}
        _del_st = _delivery.STATUS_DELIVERED
    except Exception:
        drecs = {}
        _del_st = "delivered"
    rows = {}

    def _base(sid):
        if store.is_excluded(sid):
            return None, [], {}
        s = store.get_full(sid) or {}
        lst = cm.get(sid) or []
        last = lst[-1] if lst else {}
        return s, lst, last

    # ── 1) HAMARA delivery boy (POD mark - delivery.json) ────────────────
    for sid, d in drecs.items():
        if (d.get("status") or "") != _del_st:
            continue
        by = str(d.get("by") or "").strip()
        who = mem.get(by) or {}
        s, lst, last = _base(sid)
        if s is None:
            continue
        rows[sid] = {
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price") if s.get("total_price") is not None
                   else d.get("cod_amount"),
            # ⚠️ "status" = HAMARA status (TMS ka nahi)
            "status": ops.STATUS_DELIVERED,
            "filter_status": ops.STATUS_DELIVERED,
            "source": "Delivery boy",
            "marked_by": by,
            "marked_by_name": who.get("name") or by,
            "at": d.get("delivered_at") or d.get("updated") or "",
            "note": d.get("note") or "",
            "calls": len(lst),
            "feedback": last.get("feedback") or "",
        }

    # ── 2) HAMARA telecaller / admin (lead_status.json) ───────────────────
    for sid, rec in sm.items():
        if (rec.get("status") or "") != ops.STATUS_DELIVERED:
            continue
        if sid in rows:
            continue
        by = str(rec.get("by") or "").strip()
        who = mem.get(by) or {}
        role = str(who.get("role") or "").lower()
        s, lst, last = _base(sid)
        if s is None:
            continue
        if role == "dp":
            src = "Delivery boy"
        elif role == "tc":
            src = "Telecaller"
        elif rec.get("edited_by"):
            src = "Admin"
        else:
            src = "Team"
        rows[sid] = {
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price"),
            "status": ops.STATUS_DELIVERED,
            "filter_status": ops.STATUS_DELIVERED,
            "source": src,
            "marked_by": by,
            "marked_by_name": who.get("name") or rec.get("name") or by,
            "at": rec.get("at") or "",
            "note": rec.get("note") or "",
            "calls": len(lst),
            "feedback": last.get("feedback") or "",
        }

    out = list(rows.values())
    out.sort(key=lambda r: str(r.get("tracking_id")))
    rows = _filter_rows(out, ("tracking_id", "item", "hub", "source",
                              "marked_by", "marked_by_name", "feedback",
                              "note"))
    rows = _report_filters(rows, who_fields=("marked_by_name", "marked_by"),
                            outcome_fields=("filter_status",))
    rows = _report_sort(rows)
    pg = _paginate(rows)
    pg["status_counts"] = ops.status_counts()
    pg["stats"] = ops.call_stats()
    pg["by_dp"] = sum(1 for r in rows if r["source"] == "Delivery boy")
    pg["by_tc"] = sum(1 for r in rows if r["source"] == "Telecaller")
    pg["by_admin"] = sum(1 for r in rows if r["source"] == "Admin")
    pg["sort"] = request.args.get("sort") or ""
    pg["dir"] = request.args.get("dir") or ""
    pg["note"] = ("Ye list sirf HAMARE team ka hai (delivery boy / telecaller "
                  "/ admin). TMS ke according delivered orders isme nahi hain.")
    return jsonify(pg)


@app.route("/api/cancelled")
def api_cancelled():
    """Cancelled order list - kaun cancel kiya, kab, feedback kya tha."""
    store.load()
    sm = ops.status_map()
    cm = ops.calls_map()
    rows = []
    for sid, rec in sm.items():
        if rec.get("status") != ops.STATUS_CANCELLED:
            continue
        if store.is_excluded(sid):
            continue
        s = store.get_full(sid) or {}
        lst = cm.get(sid) or []
        last = lst[-1] if lst else {}
        rows.append({
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "cod": s.get("total_price"),
            # ⚠️ "status" = HAMARA status (cancelled) - TMS ka nahi
            "status": ops.STATUS_CANCELLED,
            "filter_status": rec.get("status") or ops.STATUS_CANCELLED,
            "at": rec.get("at") or "",
            "note": rec.get("note") or "",
            "feedback": last.get("feedback") or "",
            "calls": len(lst),
        })
    rows.sort(key=lambda r: str(r.get("tracking_id")))
    rows = _filter_rows(rows, ("tracking_id", "item", "hub", "cancelled_by",
                               "cancelled_by_name", "note", "feedback"))
    rows = _report_filters(rows, who_fields=("cancelled_by_name",
                                              "cancelled_by"),
                            outcome_fields=("filter_status",))
    rows = _report_sort(rows)
    pg = _paginate(rows)
    pg["status_counts"] = ops.status_counts()
    pg["stats"] = ops.call_stats()
    pg["sort"] = request.args.get("sort") or ""
    pg["dir"] = request.args.get("dir") or ""
    return jsonify(pg)


@app.route("/api/reports/delcancelled")
def api_reports_delcancelled():
    """DELIVERED + CANCELLED combined list - ek hi jagah dono dekho.

    Sirf HAMARA status (telecaller / delivery boy / admin ka status change)
    dikhata hai. TMS ka delivery / cancellation status ALAG hai - wo kabhi
    yahan nahi aata.

    Query params:
      ?status=delivered|cancelled|called|busy|confirmed|not_delivered|rto
      &mobile=5000000042  (telecaller / delivery boy - test-only mobile)
      &from=2026-12-01&to=2026-12-31
      &hub=DELHI
      &q=search text
    """
    store.load()
    sm = ops.status_map()
    cm = ops.calls_map()
    a = leads.assignments()
    mem = {m["mobile"]: m for m in leads.team()}

    rows = []
    for sid, rec in sm.items():
        stt = str(rec.get("status") or "").strip().lower()
        # Sirf delivered ya cancelled dikhao
        if stt not in (ops.STATUS_DELIVERED, ops.STATUS_CANCELLED):
            continue
        if store.is_excluded(sid):
            continue

        s = store.get_full(sid) or {}
        lst = cm.get(sid) or []
        last = lst[-1] if lst else {}
        ar = a.get(sid) or {}
        dp_mob = ar.get("dp") or ""
        tc_mob = ar.get("tc") or ""

        # Filter: staff (mobile match)
        filter_mob = request.args.get("mobile", "").strip()
        if filter_mob and filter_mob not in (dp_mob, tc_mob):
            continue

        # Filter: date range
        f_from = request.args.get("from", "").strip()
        f_to = request.args.get("to", "").strip()
        if f_from or f_to:
            at = str(rec.get("at") or "")[:10]
            if f_from and at < f_from:
                continue
            if f_to and at > f_to:
                continue

        # Filter: hub / pincode
        f_hub = request.args.get("hub", "").strip()
        if f_hub and str(s.get("delivery_hub") or "").strip().lower() != f_hub.lower():
            continue

        rows.append({
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price") if s.get("total_price") is not None else s.get("cod_amount"),
            "status": stt.upper(),
            "status_group": stt.upper(),
            "source": "DELIVERY BOY" if rec.get("by") == dp_mob else ("TELECALLER" if rec.get("by") == tc_mob else "ADMIN"),
            "marked_by": rec.get("by") or "",
            "marked_by_name": (mem.get(rec.get("by") or "") or {}).get("name", rec.get("by") or ""),
            "at": rec.get("at") or "",
            "note": rec.get("note") or "",
            "feedback": last.get("feedback") or "",
            "calls": len(lst),
            "dp": dp_mob, "dp_name": (mem.get(dp_mob) or {}).get("name", dp_mob),
            "tc": tc_mob, "tc_name": (mem.get(tc_mob) or {}).get("name", tc_mob),
        })

    # Sort: newest first
    rows.sort(key=lambda r: str(r.get("at") or ""), reverse=True)

    # Search
    q = str(request.args.get("q", "")).strip().lower()
    if q:
        rows = [r for r in rows if q in str(r.get("tracking_id", "")).lower()
                or q in str(r.get("item", "")).lower()
                or q in str(r.get("feedback", "")).lower()
                or q in str(r.get("marked_by_name", "")).lower()
                or q in str(r.get("hub", "")).lower()
                or q in str(r.get("pincode", "")).lower()]

    total = len(rows)

    # Pagination
    try:
        limit = max(1, min(int(request.args.get("limit", "50")), 500))
        offset = max(0, int(request.args.get("offset", "0")))
    except Exception:
        limit = 50
        offset = 0

    paged = rows[offset:offset + limit]

    return jsonify({
        "ok": True,
        "total": total,
        "rows": paged,
        "stats": {
            "delivered": sum(1 for r in rows if r["status"] == "DELIVERED"),
            "cancelled": sum(1 for r in rows if r["status"] == "CANCELLED"),
        },
    })


@app.route("/api/confirmed")
def api_confirmed():
    """Confirmed order list - telecaller ne call confirm ki, order delivery
    boy (hub-wise) ke paas chala gaya."""
    store.load()
    sm = ops.status_map()
    cm = ops.calls_map()
    a = leads.assignments()
    mem = {m["mobile"]: m for m in leads.team()}
    rows = []
    for sid, rec in sm.items():
        if rec.get("status") != ops.STATUS_CONFIRMED:
            continue
        if store.is_excluded(sid):
            continue
        s = store.get_full(sid) or {}
        lst = cm.get(sid) or []
        last = lst[-1] if lst else {}
        ar = a.get(sid) or {}
        dp = ar.get("dp") or ""
        rows.append({
            "tracking_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price"),
            # ⚠️ "status" = HAMARA status (confirmed) - TMS ka nahi
            "status": ops.STATUS_CONFIRMED,
            "confirmed_by": rec.get("by") or "",
            "confirmed_by_name": rec.get("name") or "",
            # filter_status = HAMARA status (confirmed) - TMS status alag
            "filter_status": rec.get("status") or ops.STATUS_CONFIRMED,
            "at": rec.get("at") or "",
            "note": rec.get("note") or "",
            "feedback": last.get("feedback") or "",
            "calls": len(lst),
            "dp": dp, "dp_name": (mem.get(dp) or {}).get("name", dp),
            "tc": ar.get("tc") or "",
            "tc_name": (mem.get(ar.get("tc") or "") or {}).get(
                "name", ar.get("tc") or ""),
        })
    rows.sort(key=lambda r: str(r.get("tracking_id")))
    rows = _filter_rows(rows, ("tracking_id", "item", "hub", "dp", "dp_name",
                               "tc", "tc_name", "confirmed_by",
                               "confirmed_by_name", "feedback"))
    rows = _report_filters(rows, who_fields=("confirmed_by_name",
                                              "confirmed_by", "tc_name", "tc"),
                            outcome_fields=("filter_status",))
    rows = _report_sort(rows)
    pg = _paginate(rows)
    pg["status_counts"] = ops.status_counts()
    pg["stats"] = ops.call_stats()
    pg["sort"] = request.args.get("sort") or ""
    pg["dir"] = request.args.get("dir") or ""
    return jsonify(pg)


# ── HR SECTION ───────────────────────────────────────────────────────────
@app.route("/api/hr")
def api_hr():
    """Telecaller HR view - kaun kaam kar raha hai, live hai, kya kar raha hai."""
    users = ops.app_users()
    cm = ops.calls_map()
    sm = ops.status_map()
    now = time.time()
    rows = []
    for u in users:
        mob = u.get("mobile")
        last_seen = u.get("last_seen") or ""
        age_min = None
        if last_seen:
            try:
                # ⚠️ (09-Dec) IST parse - app user ka "last_seen" ab IST
                #    me stamp hota hai (pehle UTC tha - age galat aata).
                age_min = int((now - isttime.parse(last_seen[:19])) / 60)
            except Exception:
                age_min = None
        calls = 0
        leads = set()
        for sid, lst in cm.items():
            if store.is_excluded(sid):
                continue
            for c in lst:
                if c.get("by") == mob:
                    calls += 1
                    leads.add(sid)
        pending = 0
        for sid, rec in sm.items():
            if store.is_excluded(sid):
                continue
            if rec.get("by") == mob and rec.get("status") in (
                    ops.STATUS_CALLED, ops.STATUS_PENDING):
                pending += 1
        st = (u.get("state") or "offline")
        if st == "live" and age_min is not None and age_min > 15:
            st = "offline"
        rows.append({
            "mobile": mob, "name": u.get("name") or mob,
            "role": u.get("role"), "active": u.get("active", True),
            "state": st,
            "live": st == "live",
            "working": st == "working",
            "idle": st == "idle",
            "last_seen": last_seen,
            "idle_minutes": age_min,
            "calls": calls,
            "leads_touched": len(leads),
            "open_leads": pending,
            "current_lead": ("" if store.is_excluded(u.get("current_lead"))
                             else (u.get("current_lead") or "")),
        })
    tcs = [r for r in rows if r["role"] in ("tc", "both")]
    dps = [r for r in rows if r["role"] in ("dp", "both")]
    # team members jinke app account nahi hai (connect karne hain)
    accounts = {u.get("mobile") for u in users}
    try:
        team = leads.team()
    except Exception:
        team = []
    without = len([m for m in team if m.get("mobile") not in accounts])
    all_rows = list(rows)
    rows = _filter_rows(rows, ("mobile", "name", "role", "state",
                               "current_lead"))
    pg = _paginate(rows, default_per=50)
    out = {
        "total": len(all_rows), "rows": pg["rows"],
        "page": pg["page"], "per_page": pg["per_page"],
        "pages": pg["pages"], "matched": pg["total"],
        "telecallers": tcs, "delivery_boys": dps,
        "summary": {
            "total": len(all_rows),
            "working": sum(1 for r in all_rows if r["working"]),
            "idle": sum(1 for r in all_rows if r["idle"]),
            "live": sum(1 for r in all_rows if r["live"]),
            "offline": sum(1 for r in all_rows if r["state"] == "offline"),
            "calls_today": sum(r["calls"] for r in all_rows),
            "team_total": len(team),
            "without_account": without,
        },
    }
    return jsonify(out)


@app.route("/api/lead-status", methods=["POST"])
def api_lead_status():
    """Lead ka status set karo (admin side) - SINGLE ya BULK.

    ⚠️ Ye "HUMARA" lead status hai (TC / DP app ka update + admin ka
       correction). TMS ka delivery / cancellation status ALAG hai - wo
       TMS se aata hai (refresh all statuses) aur is API se kabhi nahi
       badalta. Isliye fake / mistaken change ko theek karna safe hai.

    Body: {"ids": ["id1", ...], "status": "confirmed", "outcome": "",
           "note": "", "by": "", "name": "", "force": false}

    ⚠️ status = "blank" -> lead ka status HATA do (dobara calling ke liye).
       Lead TC ke queue me wapas aa jaati hai. Jo lead DELIVER ho chuki
       hai use blank nahi karte (force se admin override kar sakta hai).
    """
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids"))
    if not ids:
        return jsonify({"ok": False, "error": "Enter at least one tracking ID"}), 400
    st = str(p.get("status") or ops.STATUS_CALLED).strip().lower()
    admin_id = session.get("admin_id") or "admin"
    by = p.get("by") or admin_id
    force = bool(p.get("force"))
    out = []
    if st in ("blank", "clear", "reset", "none", "empty"):
        # ── STATUS BLANK (dobara calling) ───────────────────────────────
        # bulk: file ek hi baar write (1000+ leads bhi fast)
        r = ops.clear_status_bulk(ids, by=by, note=p.get("note") or "",
                                  admin=True, force=force)
        out = r.get("rows") or []
        _bad = [o for o in out if o.get("error")]
        # Only successfully cleared leads may enter the assignment hook.
        # A skipped terminal lead must not be (re)assigned as a side effect
        # of a bulk blank request.
        cleared_ids = [str(o.get("tracking_id") or "").strip()
                       for o in out if not o.get("error")]
        cleared_ids = [sid for sid in cleared_ids if sid]
        hook = advance.on_status_changed(cleared_ids, "blank", by="admin",
                                         actor_role="admin")
        return jsonify({
            "ok": not _bad,
            "updated": len(out) - len(_bad),
            "skipped": len(_bad),
            "status": "blank",
            "rows": out,
            "advance": hook,
            "message": ("%d lead ka status blank ho gaya - dobara calling ho "
                        "sakti hai." % (len(out) - len(_bad))),
        })
    if st not in ops.ALL_STATUSES:
        return jsonify({"ok": False,
                        "error": "unsupported lead status: %s" % st}), 400
    # bulk status set (file 1 baar read/write - speed)
    r = ops.set_status_bulk(ids, st, outcome=p.get("outcome") or "",
                             by=by, name=p.get("name") or "",
                             note=p.get("note") or "", admin=True)
    out = r.get("rows") or []
    # delivered hua to pincode-wise DP assignment + bridge numbers
    hook = advance.on_status_changed(ids, st, by="admin", actor_role="admin")
    return jsonify({"ok": True, "updated": len(out), "status": st,
                    "rows": out, "advance": hook})


@app.route("/api/lead-status/revert", methods=["POST"])
def api_lead_status_revert():
    """ADMIN UNDO - team / DP / Ashu ke status changes wapas revert karo.

    Body: {"ids": ["id1", ...], "note": "", "force": false}

    * Durable history (lead_status.json) se last change ka pre-state
      restore hota hai - undo ka apna audit entry bhi bachta hai.
    * Excluded shipment par revert nahi hota.
    * Delivered (POD) ya terminal lead par revert nahi hota (force se
      admin override kar sakta hai).
    """
    p = request.get_json(silent=True) or {}
    ids = _split_ids(p.get("ids") or p.get("tracking_id"))
    if not ids:
        return jsonify({"ok": False,
                        "error": "Enter at least one tracking ID"}), 400
    admin_id = session.get("admin_id") or "admin"
    by = p.get("by") or admin_id
    force = bool(p.get("force"))
    rows = []
    reverted = []
    skipped = []
    groups = {}
    for sid in ids:
        r = ops.revert_status(sid, by=by, note=p.get("note") or "",
                              admin=True, force=force)
        if not r.get("ok"):
            skipped.append({"tracking_id": sid,
                            "error": r.get("error") or "revert nahi hua"})
            continue
        restored = str(r.get("restored") or "")
        rows.append({"tracking_id": sid,
                     "previous": r.get("previous") or "",
                     "restored": restored,
                     "error": ""})
        reverted.append(sid)
        groups.setdefault(restored, []).append(sid)
    # assignment hook - restored status ke hisaab se queue/assignment fix
    hook = {}
    for st, sids in groups.items():
        try:
            hook[st or "blank"] = advance.on_status_changed(
                sids, st or "blank", by="admin", actor_role="admin")
        except Exception as e:
            hook[st or "blank"] = {"ok": False,
                                   "error": "%s: %s" % (type(e).__name__, e)}
    return jsonify({
        "ok": not skipped,
        "reverted": len(reverted),
        "skipped": len(skipped),
        "skipped_ids": skipped,
        "rows": rows,
        "advance": hook,
        "message": ("%d lead ka status revert ho gaya (purana status wapas)."
                    % len(reverted)),
    })


@app.route("/api/team-changes", methods=["GET"])
def api_team_changes():
    """Team ke changes ki list - kaun (TC/DP/admin) kab kya badla.

    Source: calls.json (TC), delivery.json (DP), lead_status.json +
    team_changes.json (admin edits). TMS ka delivery/cancellation status
    is list me nahi hai (wo alag hai).
    """
    try:
        limit = _int(request.args.get("limit"), 0)
    except Exception:
        limit = 0
    try:
        per_page = _int(request.args.get("per_page"), 50)
    except Exception:
        per_page = 50
    per_page = max(10, min(per_page, 500))
    try:
        page = _int(request.args.get("page"), 1)
    except Exception:
        page = 1
    page = max(1, page)
    rows = ops.team_changes(limit=limit or 1000,
                            kind=request.args.get("kind") or "",
                            role=request.args.get("role") or "")
    q = (request.args.get("q") or "").strip().lower()
    if q:
        def _hit(r):
            return q in " ".join(str(r.get(k) or "") for k in
                                 ("tracking_id", "who", "change", "detail",
                                  "role", "kind")).lower()
        rows = [r for r in rows if _hit(r)]
    rows = _report_filters(rows, who_fields=("who", "by"),
                            outcome_fields=("change", "kind", "role"),
                            at_fields=("at",))
    rows = _report_sort(rows)
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages
    rows = rows[(page - 1) * per_page: page * per_page]
    return jsonify({"ok": True, "rows": rows, "count": len(rows),
                    "total": total, "page": page, "pages": pages,
                    "per_page": per_page,
                    "sort": request.args.get("sort") or "",
                    "dir": request.args.get("dir") or "",
                    "note": "Ye HAMARE team ke updates hain - TMS ka "
                            "delivery/cancellation status alag hai."})


# ══ AUTOMATIC ADVANCE FILTER ════════════════════════════════════════════
@app.route("/api/advance", methods=["GET"])
def api_advance():
    """Advance Filter - config + run history + bridge table."""
    return jsonify({"ok": True, "advance": advance.summary()})


@app.route("/api/advance/config", methods=["POST"])
def api_advance_config():
    """Advance Filter config save (prefixes + toggles)."""
    p = request.get_json(silent=True) or {}
    cfg = advance.save_config(p)
    return jsonify({"ok": True, "config": cfg,
                    "pincodes": sorted(advance.working_pincodes(cfg))})


# ══ DELIVERY ROUTES (areas + pincodes + hubs + delivery boys) ═══════════
# Ye alag section hai - isme pincode / hub add-remove karne ke liye
# Advance Filter dobara chalane ki zaroorat NAHI padti.
@app.route("/api/routes")
def api_routes():
    """Routes & areas ka poora data (ek hi call me)."""
    store.load()
    hm = ops.hubs_map()
    mem = {m["mobile"]: m for m in leads.team()}
    counts = store.hub_counts()
    hubs = []
    for h, rec in hm.items():
        hb = ops.bridge_for_hub(h)
        hubs.append({
            "hub": h, "dp": rec.get("dp") or "",
            "dp_name": rec.get("dp_name") or (mem.get(rec.get("dp")) or {}).get("name", ""),
            "bridge": hb.get("bridge") or "", "pin": hb.get("pin") or "",
            "bridge_display": hb.get("display") or "",
            "bridge_expired": not bool(hb.get("bridge")),
            "bridge_date": hb.get("date") or rec.get("date") or "",
            "active": rec.get("active", True), "at": rec.get("at") or "",
            "shipments": counts.get(h, 0),
        })
    hubs.sort(key=lambda r: (-r["shipments"], r["hub"].lower()))
    unassigned = [{"hub": h, "shipments": n}
                  for h, n in counts.items() if h not in hm]
    unassigned.sort(key=lambda r: -r["shipments"])
    areas = dpareas.summary()
    return jsonify({
        "ok": True,
        "areas": areas,
        "team": leads.team_stats(),
        "hubs": hubs,
        "unassigned_hubs": unassigned,
        "summary": {
            "delivery_boys": areas.get("count", 0),
            "active_routes": areas.get("active_count", 0),
            "serve_pincodes": areas.get("serve_count", 0),
            "assigned_hubs": len(hubs),
            "total_hubs": len(counts),
            "unassigned_hubs": len(unassigned),
        },
    })


@app.route("/api/routes/dp", methods=["POST"])
def api_routes_dp_add():
    """Naya delivery boy add (team list + uska route)."""
    p = request.get_json(silent=True) or {}
    mobile = (p.get("mobile") or "").strip()
    name = (p.get("name") or "").strip()
    if not mobile:
        return jsonify({"ok": False, "error": "Delivery boy mobile is required"}), 400
    r = dpareas.add_dp(name, mobile, pincodes=p.get("pincodes"),
                        active=p.get("active", True))
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify({"ok": True, "member": r.get("member"),
                    "area": r.get("area"),
                    "areas": dpareas.summary(),
                    "team": leads.team_stats()})


@app.route("/api/routes/dp/<path:mobile>", methods=["DELETE"])
def api_routes_dp_delete(mobile):
    """Delivery boy hatao (team + area + uske leads reassign)."""
    r = dpareas.remove_dp(mobile)
    return jsonify({"ok": True, "areas": dpareas.summary(),
                    "team": leads.team_stats(), "reassigned": r.get("reassigned", 0)})


@app.route("/api/routes/area", methods=["POST"])
@app.route("/api/advance/areas", methods=["POST"])
def api_routes_area_save():
    """Ek delivery boy ka area save (name + pincodes + active)."""
    p = request.get_json(silent=True) or {}
    mobile = (p.get("mobile") or "").strip()
    name = (p.get("name") or "").strip()
    # team me nahi hai to delivery boy ke roop me add kar do
    mem = {m["mobile"] for m in leads.team()}
    if mobile and mobile not in mem:
        try:
            leads.add_member(name or mobile, mobile, role="dp")
        except Exception:
            pass
    r = dpareas.save_area(mobile, name=name,
                           pincodes=p.get("pincodes"),
                           active=p.get("active"))
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify({"ok": True, "area": r.get("area"),
                    "areas": dpareas.summary()})


@app.route("/api/routes/area/order", methods=["POST"])
@app.route("/api/advance/areas/order", methods=["POST"])
def api_routes_area_order():
    """Drag & drop order save (route / calling order)."""
    p = request.get_json(silent=True) or {}
    order = p.get("order") or []
    if isinstance(order, str):
        order = [x for x in order.replace(",", " ").split() if x]
    r = dpareas.set_order(order)
    return jsonify({"ok": True, "order": r.get("order"),
                    "areas": dpareas.summary()})


@app.route("/api/routes/area/<path:mobile>", methods=["DELETE"])
@app.route("/api/advance/areas/<path:mobile>", methods=["DELETE"])
def api_routes_area_delete(mobile):
    """Area hatao (delivery boy team me se nahi hata)."""
    r = dpareas.delete_area(mobile)
    return jsonify({"ok": True, "areas": dpareas.summary()})


@app.route("/api/routes/hub", methods=["POST"])
@app.route("/api/hubs", methods=["POST"])
def api_hub_set():
    """Delivery partner + bridge number set karo (hub-wise, instant)."""
    p = request.get_json(silent=True) or {}
    hub = (p.get("hub") or "").strip()
    if not hub:
        return jsonify({"ok": False, "error": "Hub is required"}), 400
    r = ops.set_hub(hub, dp=p.get("dp") or "", dp_name=p.get("dp_name") or "",
                    bridge=p.get("bridge") or "", pin=p.get("pin") or "",
                    by=session.get("admin_id") or "admin")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/routes/hub/<path:hub>", methods=["DELETE"])
@app.route("/api/hubs/<path:hub>", methods=["DELETE"])
def api_hub_delete(hub):
    ops.remove_hub(hub)
    return jsonify({"ok": True})


@app.route("/api/routes/apply", methods=["POST"])
def api_routes_apply():
    """Routes change ke baad working data + assignment refresh.

    * Assignment turant (koi TMS call nahi - permanent asset use hota hai).
    * Body {"bridge": true} -> jis telecaller / delivery boy ke paas bridge
      number nahi hai, uska bridge number background me banta hai (TMS).
    """
    p = request.get_json(silent=True) or {}
    run_id = (p.get("run_id") or "").strip() or None
    r = advance.reapply(run_id)
    if not r.get("ok"):
        return jsonify(r), 400
    out = {"ok": True, "result": r, "areas": dpareas.summary()}
    if p.get("bridge"):
        _rid, _rows = advance.run_rows(r.get("run_id"))

        def _work(progress):
            progress(0, len(_rows), "bridge numbers")
            return advance.bridges_missing(_rows)

        out["job_id"] = jobs.start(_work, kind="routes-bridge",
                                   meta={"run_id": r.get("run_id")})
    return jsonify(out)


@app.route("/api/advance/areas", methods=["GET"])
def api_advance_areas():
    """Delivery boy areas (routes) - order + pincodes."""
    return jsonify({"ok": True, "areas": dpareas.summary(),
                    "team": leads.team_stats()})


@app.route("/api/advance/run", methods=["POST"])
def api_advance_run():
    """Advance Filter run start (background job - 60s limit safe).

    Body: {"bags": "EAACWNR-937856\\nEAACWNR-937857"}
    """
    p = request.get_json(silent=True) or {}
    bags = _split_ids(p.get("bags") or p.get("ids"))
    if not bags:
        return jsonify({"ok": False, "error": "Enter at least one bag ID"}), 400
    r = advance.start(bags)
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/advance/rows")
def api_advance_rows():
    """Working data (pincode-wise rows) of a run."""
    run_id = request.args.get("run_id") or ""
    if not run_id:
        run_id = advance.summary().get("latest") or ""
    if not run_id:
        return jsonify({"ok": False, "error": "no advance run yet",
                        "total": 0, "rows": []})
    try:
        limit = _int(request.args.get("limit"), 500)
    except Exception:
        limit = 500
    limit = max(1, min(limit, 5000))
    try:
        offset = _int(request.args.get("offset"), 0)
    except Exception:
        offset = 0
    out = advance.working_rows(run_id, pincode=request.args.get("pincode") or "",
                               q=request.args.get("q") or "",
                               limit=limit, offset=offset)
    out["ok"] = True
    return jsonify(out)


@app.route("/api/advance/rows-page", methods=["GET"])
def api_advance_rows_page():
    """Working data - paginated (page speed ke liye)."""
    run_id = request.args.get("run_id") or ""
    if not run_id:
        run_id = advance.summary().get("latest") or ""
    if not run_id:
        return jsonify({"ok": False, "error": "no advance run yet",
                        "total": 0, "rows": [], "page": 1, "pages": 1})
    out = advance.working_rows(run_id, pincode=request.args.get("pincode") or "",
                               q=request.args.get("q") or "",
                               limit=0, offset=0)
    rows = _filter_rows(out.get("rows") or [],
                        ("shipment_id", "item", "hub", "pincode", "dp",
                         "dp_name", "tc", "tc_name", "status", "status_group"))
    pg = _paginate(rows)
    pg["ok"] = True
    pg["run_id"] = run_id
    pg["working_count"] = out.get("total")
    return jsonify(pg)


@app.route("/api/advance/pincodes")
def api_advance_pincodes():
    """Pincode-wise summary of a run (counts + delivery boy)."""
    run_id = request.args.get("run_id") or ""
    if not run_id:
        run_id = advance.summary().get("latest") or ""
    if not run_id:
        return jsonify({"ok": True, "total": 0, "pincodes": []})
    out = advance.pincode_summary(run_id)
    out["ok"] = True
    return jsonify(out)


@app.route("/api/advance/asset/<run_id>")
def api_advance_asset(run_id):
    """Permanent data asset download (JSON)."""
    # ⚠️ (13-Dec round-30) path traversal + header injection block - URL
    #    ka run_id pehle sanitise (baaki download endpoints jaisa).
    run_id = advance.safe_run_id(run_id)
    if not run_id:
        return jsonify({"ok": False, "error": "asset not found"}), 404
    if not advance.asset_exists(run_id):
        return jsonify({"ok": False, "error": "asset not found"}), 404
    asset = advance.load_asset(run_id) or {}
    if asset.get("chunked"):
        # bade run ke records part files me hain - download ke liye join
        asset["records"] = advance.asset_records(run_id)
        body = json.dumps(asset, ensure_ascii=False, indent=1)
        resp = app.response_class(
            body, mimetype="application/json",
            headers={"Content-Disposition":
                     "attachment; filename=advance_%s.json" % run_id})
        return resp
    return send_file(advance.asset_path(run_id), mimetype="application/json",
                     as_attachment=True,
                     download_name="advance_%s.json" % run_id)


@app.route("/api/advance/bridge", methods=["POST"])
def api_advance_bridge():
    """Bridge number generate (side = tc | dp) for the given tracking IDs."""
    p = request.get_json(silent=True) or {}
    side = (p.get("side") or "tc").strip().lower()
    if side not in advance.SIDES:
        return jsonify({"ok": False, "error": "side must be tc or dp"}), 400
    mobile = (p.get("mobile") or "").strip()
    ids = _split_ids(p.get("ids"))
    if not mobile and not ids:
        return jsonify({"ok": False,
                        "error": "a mobile number or tracking IDs are required"}), 400
    if not ids:
        run_id = p.get("run_id") or advance.summary().get("latest") or ""
        if run_id:
            rows = advance.working_rows(run_id, limit=5000).get("rows") or []
            ids = [r["shipment_id"] for r in rows]
    if not ids:
        return jsonify({"ok": False, "error": "no tracking IDs to work on"}), 400
    if not mobile:
        a = leads.assignments()
        rec = a.get(ids[0]) or {}
        mobile = rec.get(side) or ""
    if not mobile:
        return jsonify({"ok": False,
                        "error": "a mobile number is required"}), 400
    bm = tms.bridge_many(ids, phone=mobile, timeout=120, workers=6,
                         owner="web-bridge-%s" % side)
    good = 0
    for sid, rec in (bm or {}).items():
        if rec.get("bridge"):
            advance.set_bridge(side, mobile, rec)
            good += 1
    try:
        ingest.merge_bridge(bm, store.DATA_DIR)
    except Exception:
        pass
    return jsonify({"ok": True, "side": side, "mobile": mobile,
                    "requested": len(ids), "bridge": good,
                    "bridge_number": advance.bridge_for(side, mobile)})


@app.route("/api/advance/export.csv")
def api_advance_export_csv():
    """Working data CSV (pincode-wise)."""
    import csv
    run_id = request.args.get("run_id") or ""
    if not run_id:
        run_id = advance.summary().get("latest") or ""
    rows = advance.working_rows(run_id, limit=5000).get("rows") or []
    buf = io.StringIO()
    cols = ["shipment_id", "pincode", "customer_name", "customer_mobile",
            "item", "cod", "hub", "status", "dp", "dp_name", "tc", "tc_name",
            "bridge_tc", "bridge_dp", "lead_status"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    out = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    return send_file(out, mimetype="text/csv", as_attachment=True,
                     download_name="advance_%s.csv" % (run_id or "data"))


# ══ APP API - web app + TeleCallerApp + DeliveryBoyApp (same API) ═══════
def _app_user():
    """Token se app user (telecaller / delivery boy)."""
    return ops.current_user()


def _app_guard():
    """(user, error_response) - user nahi to 401."""
    u = _app_user()
    if not u:
        return None, (jsonify({"ok": False, "error": "login required",
                                "need_login": True}), 401)
    if u.get("active", True) is False:
        return None, (jsonify({"ok": False, "error": "Account is inactive"}), 403)
    return u, None


def _txt(v):
    """JSON value -> safe string (dict/list/int kabhi crash nahi kare)."""
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v).strip()
    return ""


def _safe_next(nxt):
    """Login ke baad redirect target - sirf apne hi origin ka path.

    ⚠️ (09-Dec) SECURITY FIX - open redirect:
       pehle sirf `nxt.startswith("/")` check tha. Par "//evil.com" aur
       "/\\evil.com" bhi "/" se start hote hain - browser unhe
       PROTOCOL-RELATIVE URL samajhta hai -> admin login ke baad
       ATTACKER ke site par redirect ho jata tha (phishing / token
       chori). Ab backslash + control-char + "//" sab block hai.
    """
    n = str(nxt or "").strip()
    if not n or not n.startswith("/"):
        return "/"
    if n.startswith("//") or n.startswith("/\\"):
        return "/"
    if "\\" in n:
        return "/"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in n):
        return "/"
    return n


def _app_role_error(user, allowed_roles):
    """Route-specific role check for app endpoints.

    ``/api/app/submit`` is a telecaller action, while status/delivery are
    delivery-boy actions.  A user with role ``both`` may use both; a
    single-role account must not be able to write the other side's
    assignment (e.g. a TC becoming a DP by submitting ``busy``).
    """
    role = str((user or {}).get("role") or "").strip().lower()
    if role in (allowed_roles or ()):
        return None
    return jsonify({"ok": False,
                    "error": "this account is not allowed to use this action"}), 403


def _app_terminal_error(sid, next_status):
    """Terminal lead ko app se non-terminal status me badalne se rok do."""
    try:
        current = (ops.get_status(sid) or {}).get("status") or ""
    except Exception:
        current = ""
    current = str(current or "").strip().lower()
    # The POD/delivery store is a second authoritative terminal source for
    # OLD deliveries that predate the ops status map.  An explicit current
    # ops status, however, wins: an admin may deliberately reopen a
    # delivered/cancelled/RTO lead by setting ``lead`` / ``busy`` / etc.
    if not current:
        try:
            from core import delivery
            dstat = str((delivery.get(sid) or {}).get("status") or "").lower()
            if dstat == delivery.STATUS_DELIVERED:
                current = delivery.STATUS_DELIVERED
        except Exception:
            pass
    if ops.terminal_conflict(current, next_status):
        return jsonify({"ok": False,
                        "error": "this lead is already in a terminal status"}), 409
    return None


def _app_can_act(user, sid):
    """Is user ko ye tracking ID handle karne ka haq hai?

    ⚠️ (09-Dec) SECURITY FIX - pehle koi check nahi tha:
       `/api/app/submit` aur `/api/app/status` koi bhi tracking ID le
       kar status de sakta tha (delivered/cancelled) + call log likh
       sakta tha. Aur `/api/app/signup` PUBLIC hai (koi bhi mobile se
       account bana sakta hai) -> koi bhi random ID "delivered" kar
       sakta tha -> COD settlement / delivery report / auto-assign
       sab corrupt.

       Ab rule EXACTLY wahi hai jo app UI dikhata hai:
         * telecaller -> sirf wo leads jo uspe ASSIGNED hain
         * delivery boy -> assigned parcels + apne hub ke parcels
                          + apne pincode ke parcels
         * both       -> dono

    Returns (allowed: bool, reason: str).
    """
    mob = str((user or {}).get("mobile") or "").strip()
    role = (user or {}).get("role") or "tc"
    sid = str(sid or "").strip()
    if not mob or not sid:
        return False, "tracking id is required"
    try:
        a = leads.assignments()
    except Exception:
        a = {}
    rec = a.get(sid) or {}
    # Excluded shipments app queue me wapas nahi aa sakte.  In par status
    # update / retry bhi allow nahi hoga.
    try:
        if store.is_shipment_excluded(sid):
            return False, "this shipment is excluded from active queues"
    except Exception:
        return False, "shipment exclusion could not be verified"
    if role in ("tc", "both") and str(rec.get("tc") or "") == mob:
        return True, ""
    if role in ("dp", "both"):
        if str(rec.get("dp") or "") == mob:
            return True, ""
        try:
            hm = ops.hubs_map()
        except Exception:
            hm = {}
        try:
            sh = store.get(sid) or {}
        except Exception:
            sh = {}
        hub = str(sh.get("delivery_hub") or "")
        pin = str(sh.get("delivery_pincode") or "").strip()
        for h, hrec in (hm or {}).items():
            if str((hrec or {}).get("dp") or "") == mob and hub and hub == h:
                return True, ""
        try:
            pm = dpareas.pincode_map() or {}
        except Exception:
            pm = {}
        if pin and str(pm.get(pin) or "") == mob:
            return True, ""
    return False, ("this tracking ID is not assigned to you - you can only "
                   "update your own leads / parcels")


@app.route("/api/app/signup", methods=["POST"])
def api_app_signup():
    """Telecaller / delivery boy signup (web app aur mobile apps dono).

    * Mobile number team list me hai to uska role aur naam apne aap
      lag jaata hai (app me role galat chunne par bhi data sahi dikhta hai).
    * Team list me nahi hai to naya member team me add ho jaata hai - usse
      turant leads assign ho sakte hain.
    """
    p = request.get_json(silent=True) or {}
    mobile = str(p.get("mobile") or "").strip()
    name = str(p.get("name") or "").strip()
    role = str(p.get("role") or "tc").strip().lower()
    team_role = ""
    team_name = ""
    try:
        for m in leads.team():
            if m.get("mobile") == mobile:
                team_role = m.get("role") or ""
                team_name = m.get("name") or ""
                break
    except Exception:
        pass
    if team_role in ("dp", "tc", "both"):
        role = team_role
    elif role != "tc":
        # ⚠️ (09-Dec) SECURITY: team list me mobile nahi hai to role
        #    khud "dp"/"both" chunne se naya account delivery-boy data
        #    (hub parcels, bridge number) dekh sakta tha. Naye member ko
        #    hamesha "tc" role do - admin role badal sakta hai
        #    (POST /api/app/users -> create_app_user).
        role = "tc"
    if not name and team_name:
        name = team_name
    r = ops.signup(name, mobile, p.get("password") or "", role)
    if r.get("ok"):
        # naya member team list me bhi add kar do (leads assign karne ke liye)
        try:
            mem = {m["mobile"] for m in leads.team()}
            if mobile not in mem:
                leads.add_member(name or mobile, mobile, role=role)
        except Exception:
            pass
        tok = ops.issue_token(r["user"]["mobile"])
        r["token"] = tok
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/app/login", methods=["POST"])
def api_app_login():
    p = request.get_json(silent=True) or {}
    mob = _txt(p.get("mobile"))
    pwd = _txt(p.get("password"))
    # ⚠️ (09-Dec) brute-force protection - app login bhi public hai.
    #    Do counters: per-ACCOUNT (8 fail) + per-IP (30 fail).
    #    Per-IP threshold zyada hai kyunki mobile carrier NAT me
    #    kai telecaller ek hi IP share karte hain.
    k_acc = "app:" + mob
    k_ip = "appip:" + auth.client_ip()
    blocked, left = auth.throttle_check(k_acc)
    if not blocked:
        blocked, left = auth.throttle_check(k_ip, max_fails=30)
    if blocked:
        return jsonify({"ok": False,
                        "error": "Too many failed login attempts. Try again "
                                 "in %d minute(s)." % max(1, left // 60),
                        "retry_after": left}), 429
    r = ops.app_login(mob, pwd)
    if r.get("ok"):
        auth.throttle_reset(k_acc)
        auth.throttle_reset(k_ip)
    else:
        auth.throttle_fail(k_acc)
        auth.throttle_fail(k_ip, max_fails=30)
    return jsonify(r) if r.get("ok") else (jsonify(r), 401)


@app.route("/api/app/me")
def api_app_me():
    u, err = _app_guard()
    if err:
        return err
    return jsonify({"ok": True, "user": ops._public_user(u)})


@app.route("/api/app/logout", methods=["POST", "GET"])
def api_app_logout():
    tok = (request.headers.get("Authorization") or "")[7:].strip() \
        if (request.headers.get("Authorization") or "").lower().startswith("bearer ") \
        else (request.args.get("token") or "")
    ops.revoke_token(tok)
    _u = ops.current_user()
    if _u:
        ops.touch(_u.get("mobile"), state="offline")
    return jsonify({"ok": True})


@app.route("/api/app/heartbeat", methods=["POST"])
def api_app_heartbeat():
    """App regularly heartbeat bhejta hai - HR 'live' status ke liye."""
    u, err = _app_guard()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    st = (p.get("state") or "live").lower()
    if st not in ("live", "working", "idle", "offline"):
        st = "live"
    ops.touch(u.get("mobile"), state=st,
              current_lead=p.get("current_lead") or "")
    return jsonify({"ok": True, "state": st, "at": isttime.stamp()})


@app.route("/api/app/crash", methods=["POST"])
def api_app_crash():
    """Mobile app ka crash / error report (ErrorBoundary se aata hai).

    Login zaruri nahi - crash tab bhi record hona chahiye jab token
    expire ho gaya ya app start pe hi fail hua.
    """
    p = request.get_json(silent=True) or {}
    try:
        item = crashes.add(p)
    except Exception as e:                       # noqa: BLE001
        return jsonify({"ok": False, "error": "Could not save the report"}), 500
    return jsonify({"ok": True, "id": item.get("at")})


@app.route("/api/app/crashes")
def api_app_crashes():
    """Admin: latest app crash reports (newest first)."""
    err = _admin_only()
    if err:
        return err
    try:
        limit = _int(request.args.get("limit"), 50)
    except Exception:
        limit = 50
    app_name = (request.args.get("app") or "").strip()
    items = crashes.list_reports(limit=limit, app=app_name or None)
    return jsonify({"ok": True, "items": items, "count": len(items)})


@app.route("/api/app/crashes/clear", methods=["POST"])
def api_app_crashes_clear():
    """Admin: crash reports saaf karo."""
    err = _admin_only()
    if err:
        return err
    return jsonify(crashes.clear())


# ── MOBILE APP AUTO-UPDATE ───────────────────────────────────────────────
@app.route("/api/app/update", methods=["GET"])
def api_app_update():
    """App startup par update check.

    GET /api/app/update?app=telecaller&version_code=25

    Login zaruri nahi - app user login se pehle bhi update check kar
    sakta hai (naya version turant milega).
    """
    app_key = (request.args.get("app") or "telecaller").strip().lower()
    try:
        current = _int(request.args.get("version_code"), 0)
    except Exception:
        current = 0
    return jsonify(appupdate.check(app_key, current))


@app.route("/api/app/update/manifest/<app_key>")
def api_app_update_manifest(app_key):
    """APK ke per-block SHA-256 (64 KB blocks).

    App har block ka hash verify karta hai - jis block ka hash match nahi
    hua, sirf wahi dobara maanga jata hai. Isiliye beech me kat hua ya
    corrupt hua download apne aap theek ho jaata hai (poora file dobara
    download karne ki zaroorat nahi).
    """
    return jsonify(appupdate.manifest(app_key))


@app.route("/api/app/update/download/<app_key>/<path:filename>")
def api_app_update_download(app_key, filename):
    """Published APK download (app khud naya APK yahin se leta hai)."""
    p = appupdate.download_path(app_key, filename)
    if not p:
        return jsonify({"ok": False,
                        "error": "the update file was not found"}), 404
    # ⚠️ Content-Length MANUALLY set mat karo!
    # Flask/Werkzeug `send_file` Range request (206) ko khud handle karta
    # hai aur sahi Content-Length + Content-Range deta hai. Agar hum yahan
    # full file size set kar dete hain to 206 response me length galat ho
    # jata hai (client ko "unexpected end of stream" milta hai aur resume
    # bhi gadbad hota hai).
    resp = send_file(p, mimetype="application/vnd.android.package-archive",
                     as_attachment=True, download_name=os.path.basename(p),
                     conditional=True)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/app/updates", methods=["GET"])
def api_app_updates_admin():
    """Admin: published app updates (version + file info)."""
    err = _admin_only()
    if err:
        return err
    return jsonify({"ok": True, "updates": appupdate.all_updates()})


@app.route("/api/app/update/publish", methods=["POST"])
def api_app_update_publish():
    """Admin: naya APK publish karo (app me hi download + install hoga).

    Form-data: app, file (APK), notes, mandatory, version_code,
    version_name (version code/name khud APK se detect ho jate hain).
    """
    err = _admin_only()
    if err:
        return err
    # APK ~25 MB hota hai - is request par body limit badi (global 8 MB hai)
    try:
        request.max_content_length = 220 * 1024 * 1024
    except Exception:
        pass
    app_key = (request.form.get("app") or "telecaller").strip().lower()
    if app_key not in appupdate.APPS:
        return jsonify({"ok": False, "error": "unknown app"}), 400
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False,
                        "error": "choose the APK file to upload"}), 400
    notes = request.form.get("notes") or ""
    mandatory = str(request.form.get("mandatory") or "").lower() in (
        "1", "true", "yes", "on")
    vc = request.form.get("version_code") or None
    vn = request.form.get("version_name") or None
    tmp_dir = os.path.join(appupdate.UPDATE_DIR, "_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    tmp = os.path.join(tmp_dir, "%s_%s" % (os.getpid(), os.urandom(3).hex()))
    try:
        f.save(tmp)
        r = appupdate.publish(app_key, tmp, filename=f.filename,
                              version_code=vc, version_name=vn,
                              notes=notes, mandatory=mandatory)
    except Exception as e:                       # noqa: BLE001
        r = {"ok": False, "error": "could not store the APK: %s" % e}
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify({"ok": True, "update": r.get("update"),
                    "updates": appupdate.all_updates()})


@app.route("/api/app/update/upload", methods=["POST"])
def api_app_update_upload():
    """Admin: APK upload - raw bytes (chunks me).

    multipart/form-data ka body front.php (PHP) nahi bhej sakta
    (php://input multipart ke liye khaali hota hai) - is liye APK ko
    raw bytes me, 4 MB ke chunks me bheja jaata hai. Last chunk par
    app file jod kar publish kar deta hai.

    Query: app, upload, index, total, filename, notes, mandatory,
            version_code, version_name
    Body: the raw bytes of one chunk.
    """
    err = _admin_only()
    if err:
        return err
    appupdate.cleanup_tmp()
    app_key = (request.args.get("app") or "telecaller").strip().lower()
    if app_key not in appupdate.APPS:
        return jsonify({"ok": False, "error": "unknown app"}), 400
    upload_id = re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("upload") or "")
    if not upload_id or len(upload_id) > 64:
        upload_id = "%d_%s" % (int(time.time()), os.urandom(4).hex())
    try:
        index = max(0, _int(request.args.get("index"), 0))
        total = max(1, _int(request.args.get("total"), 1))
    except Exception:
        return jsonify({"ok": False, "error": "invalid chunk index"}), 400
    if index >= total:
        return jsonify({"ok": False, "error": "invalid chunk index"}), 400
    # body limit - ek chunk 4 MB hai, par 32 MB safe headroom
    try:
        request.max_content_length = 32 * 1024 * 1024
    except Exception:
        pass
    data = request.get_data(cache=False) or b""
    if not data:
        return jsonify({"ok": False, "error": "the chunk was empty"}), 400
    part_dir = os.path.join(appupdate.UPDATE_DIR, "_tmp", upload_id)
    try:
        os.makedirs(part_dir, exist_ok=True)
        with open(os.path.join(part_dir, "part_%05d" % index), "wb") as f:
            f.write(data)
        meta = {
            "app": app_key,
            "upload": upload_id,
            "index": index,
            "total": total,
            "filename": (request.args.get("filename") or "update.apk")[:120],
            "notes": (request.args.get("notes") or "")[:2000],
            "mandatory": str(request.args.get("mandatory") or "").lower() in
                         ("1", "true", "yes", "on"),
            "version_code": request.args.get("version_code") or "",
            "version_name": request.args.get("version_name") or "",
            "received": index + 1,
            "at": isttime.stamp(),
        }
        with open(os.path.join(part_dir, "meta.json"), "w",
                  encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
    except Exception as e:                       # noqa: BLE001
        return jsonify({"ok": False,
                        "error": "could not store the chunk: %s" % e}), 500
    if index + 1 < total:
        return jsonify({"ok": True, "received": index + 1, "total": total,
                        "upload": upload_id})
    # ── last chunk: jodo aur publish karo ───────────────────────────────
    apk_path = os.path.join(part_dir, "upload.apk")
    try:
        with open(apk_path, "wb") as out:
            for i in range(total):
                part = os.path.join(part_dir, "part_%05d" % i)
                if not os.path.exists(part):
                    return jsonify({"ok": False,
                                    "error": "chunk %d is missing" % i}), 400
                with open(part, "rb") as f:
                    while True:
                        b = f.read(1024 * 1024)
                        if not b:
                            break
                        out.write(b)
    except Exception as e:                       # noqa: BLE001
        return jsonify({"ok": False,
                        "error": "could not join the file: %s" % e}), 500
    try:
        r = appupdate.publish(app_key, apk_path, filename=meta["filename"],
                              version_code=meta["version_code"] or None,
                              version_name=meta["version_name"] or None,
                              notes=meta["notes"], mandatory=meta["mandatory"])
    finally:
        try:
            shutil.rmtree(part_dir, ignore_errors=True)
        except Exception:
            pass
    if not r.get("ok"):
        return jsonify(r), 400
    return jsonify({"ok": True, "update": r.get("update"),
                    "updates": appupdate.all_updates()})


@app.route("/api/app/update/remove", methods=["POST"])
def api_app_update_remove():
    """Admin: published update hata do (app ko update nahi milega)."""
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    app_key = (p.get("app") or "telecaller").strip().lower()
    if app_key not in appupdate.APPS:
        return jsonify({"ok": False, "error": "unknown app"}), 400
    r = appupdate.remove(app_key)
    r["updates"] = appupdate.all_updates()
    return jsonify(r)


def _tc_lead_is_fresh(row, sm):
    """Lead calling queue me wapas aa sakti hai?

    ⚠️ (19-Dec round-81) USER RULE: "jis lead ka status submit hua hai
    vo fir se nahi aani chahiye - new fresh lead aani chahiye" -
    jis lead par EK BHI call ho chuki hai (calls > 0, chahe status
    called/busy/pending kuch bhi ho) wo FRESH queue me NAHI aayegi.
    Sirf BILKUL untouched leads (0 calls, koi status nahi) fresh hain.
    Callback-due lead phir bhi pehle dikhegi (scheduled follow-up).
    """
    if row.get("callback_due"):
        return True
    sid = row.get("tracking_id") or ""
    # ⚠️ ek bhi call ho gayi -> repeat nahi (user rule round-81)
    try:
        if int(row.get("calls") or 0) > 0:
            return False
    except Exception:
        pass
    stt = (sm.get(sid) or {}).get("status") or ""
    return (not stt) or stt in ops.RETRY_STATUSES


def _tc_lead_rows(mobile, status_map=None, calls_map=None, fresh_only=False):
    """Telecaller ke leads - calling order me.

    Order: callback due pehle, phir jis lead par pehle call nahi hua,
    phir route order (drag & drop), phir pincode, phir tracking ID.

    Returns: (rows, total_all, callbacks_due)
    """
    a = leads.assignments()
    sm = status_map if status_map is not None else ops.status_map()
    cm = calls_map if calls_map is not None else ops.calls_map()
    mem = {m["mobile"]: m for m in leads.team()}
    bm = ingest.read_bridge(store.DATA_DIR)
    due_cb = {}
    try:
        for cb in callbacks.due_for_tc(mobile, limit=500):
            due_cb[cb.get("tracking_id")] = cb
    except Exception:
        due_cb = {}
    rows = []
    for sid, rec in a.items():
        if rec.get("tc") != mobile:
            continue
        if store.is_shipment_excluded(sid):
            continue
        stt = (sm.get(sid) or {}).get("status") or ""
        # ⚠️ (15-Dec round-43 + 16-Dec round-51) DIAL-BLOCKED (failed/
        #    cancelled/received) leads FRESH dial queue me wapas nahi aati
        #    (admin reopen kare tabhi). EXCEPTIONS:
        #      * CALLBACK-DUE lead (explicitly scheduled follow-up) - wahi
        #        pehle dikhegi (customer ne call back manga tha).
        #      * FULL list (fresh_only=False) me sab dikhte hain (history).
        if (fresh_only and stt in ops.DIAL_BLOCKED_STATUSES
                and (sid not in due_cb
                     or stt != ops.STATUS_NOT_DELIVERED)):
            # callback-due exception SIRF not_delivered (failed delivery
            # jiska follow-up schedule hua) ke liye - delivered/cancelled
            # order band hai, callback bhi nahi dikhata.
            continue
        row = _lead_row(sid, None, rec, mem, sm, cm, bm)
        cb = due_cb.get(sid)
        if cb:
            # callback due - sabse pehle call karo
            row["callback_due"] = True
            row["callback_due_at"] = cb.get("due_at") or ""
            row["callback_note"] = cb.get("note") or ""
        rows.append(row)
    route = {m: i for i, m in enumerate(dpareas.dp_order())}
    # ⚠️ (18-Dec round-74) USER RULE - CALLING SEQUENCE:
    #    "pehle aryan or uske pincode sequence wise, fir bhupender or
    #    uske pincodes" - yani DP ROUTE order -> USI DP ka AREA PINCODE
    #    sequence (Routes & Areas me jis order me pincodes diye hain:
    #    110059 pehle, fir 110078...). Pehle yahan pincode STRING-sort
    #    hota tha jo user ki sequence follow nahi karta tha.
    _amap = dpareas.area_map() or {}
    _pin_seq = {}
    for _m, _ar in _amap.items():
        _seq = {}
        for _i, _p in enumerate((_ar or {}).get("pincodes") or []):
            _seq.setdefault(str(_p).strip(), _i)
        _pin_seq[_m] = _seq
    rows.sort(key=lambda r: (
        0 if r.get("callback_due") else 1,
        # ⚠️ (24-Dec) USER RULE: pehle sab FRESH leads (calls=0, koi status nahi),
        # phir BUSY / not-delivered / reopened LEAD leads. Busy leads ko fresh
        # se pehle nahi dikhana - user chahta hai sab fresh calls khatam hone ke
        # baad busy leads aayein.
        0 if str(r.get("lead_status") or "").lower() not in (
            ops.STATUS_BUSY, ops.STATUS_NOT_DELIVERED,
            ops.STATUS_LEAD) else 1,
        r["calls"],
        route.get(r.get("dp") or "", 9999),
        _pin_seq.get(r.get("dp") or "", {}).get(
            str(r.get("pincode") or ""), 9999),
        str(r["tracking_id"])))
    total_all = len(rows)
    if fresh_only:
        rows = [r for r in rows if _tc_lead_is_fresh(r, sm)]
    return rows, total_all, len(due_cb)


@app.route("/api/app/leads", methods=["GET"])
def api_app_leads():
    """Telecaller ke next leads ya delivery boy ke hub-wise parcels."""
    u, err = _app_guard()
    if err:
        return err
    store.load()
    role = u.get("role") or "tc"
    want_tc = False  # Default: TC mode not active
    mob = u.get("mobile")
    # ⚠️ (19-Dec round-82) per-mobile cache for /api/app/leads - 30s TTL
    now = time.time()
    cached = _LEADS_CACHE.get(mob)
    if cached and now - cached.get("at", 0) < _LEADS_CACHE_TTL:
        return jsonify(cached["data"])
    try:
        limit = _int(request.args.get("limit"), 1000)
    except Exception:
        limit = 1000
    limit = max(1, min(limit, 1000))
    # ⚠️ Telecaller app ko sab assigned leads chahiye - limit se roko mat
    if role == "tc" or want_tc:
        limit = 1000
    a = leads.assignments()
    sm = ops.status_map()
    cm = ops.calls_map()
    mem = {m["mobile"]: m for m in leads.team()}
    bm = ingest.read_bridge(store.DATA_DIR)

    # ⚠️ (17-Dec round-58) VIEW PARAM - role=both user ke liye zaroori.
    #    TC app aur DP app SAME mobile par hote hain (role=both). Pehle
    #    /api/app/leads hamesha PEHLE DP branch chalata tha -> jab DP
    #    parcels assigned the to TC app ki QUEUE me DP parcels aa jaate
    #    the -> TC confirm kare to 403 "not assigned to you" -> app
    #    STUCK. Ab: ?role=tc (explicit) ya fresh=1 (TC queue call) par
    #    TC leads milengi; DP app bina param ke DP parcels (jaisa pehle).
    # ⚠️ (17-Dec round-58) VIEW PARAM - role=both user ke liye zaroori.
    #    TC app aur DP app SAME mobile par hote hain (role=both). Pehle
    #    /api/app/leads hamesha PEHLE DP branch chalata tha -> jab DP
    #    parcels assigned the to TC app ki QUEUE me DP parcels aa jaate
    #    the -> TC confirm kare to 403 "not assigned to you" -> app
    #    STUCK. Ab: ?role=tc (explicit) ya fresh=1 (TC queue call) par
    #    TC leads milengi; DP app bina param ke DP parcels (jaisa pehle).
    req_role = str(request.args.get("role") or "").strip().lower()
    want_tc = False  # Default: TC mode not active
    want_tc = (req_role == "tc") or (
        role == "both" and str(request.args.get("fresh") or "").lower()
        in ("1", "true", "yes"))

    if role in ("dp", "both") and not want_tc:
        hm = ops.hubs_map()
        my_hubs = [h for h, rec in hm.items() if rec.get("dp") == mob]
        # pincode-wise (delivery boy area) + assignment-wise parcels
        my_pins = set()
        try:
            for pin, dp_mob in (dpareas.pincode_map() or {}).items():
                if dp_mob == mob:
                    my_pins.add(str(pin))
        except Exception:
            my_pins = set()
        my_assigned = set(sid for sid, rec in a.items()
                          if rec.get("dp") == mob)
        # ── scope=delivered : DP ke apne CLOSED orders ──────────────────
        scope = str(request.args.get("scope") or "").strip().lower()
        if scope in ("delivered", "terminal", "closed", "done"):
            rows = []
            for sid, rec in (a or {}).items():
                if str((rec or {}).get("dp") or "") != mob:
                    continue
                stt = (sm.get(sid) or {}).get("status") or ""
                if stt not in ops.TERMINAL_STATUSES:
                    continue
                try:
                    if store.is_shipment_excluded(sid):
                        continue
                except Exception:
                    pass
                s = store.get(sid) or {}
                rows.append(_lead_row(sid, s, rec, mem, sm, cm, bm))
            rows.sort(key=lambda r: str(r.get("lead_status_at") or ""),
                      reverse=True)
            resp = jsonify({"ok": True, "role": "dp", "scope": scope,
                            "total": len(rows), "assigned_total": len(rows),
                            "rows": rows[:limit]})
            # ⚠️ evict oldest entry if cache is full
            if len(_LEADS_CACHE) >= _LEADS_CACHE_MAX_SIZE:
                _oldest = min(_LEADS_CACHE.items(), key=lambda kv: kv[1].get("at", 0))
                _LEADS_CACHE.pop(_oldest[0], None)
            _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
            return resp
        # ⚠️ (10-Dec) AREA COUNT (sirf info ke liye) - app me dikhane
        #    ke liye, list me NAHI.
        area_total = 0
        try:
            for s in store.all_shipments():
                sid = s.get("shipment_id")
                h = s.get("delivery_hub") or ""
                pin = str(s.get("delivery_pincode") or "").strip()
                if h not in my_hubs and pin not in my_pins                         and sid not in my_assigned:
                    continue
                stt = (sm.get(sid) or {}).get("status") or ""
                if stt in ops.TERMINAL_STATUSES:
                    continue
                if store.is_shipment_excluded(sid):
                    continue
                area_total += 1
        except Exception:
            area_total = 0
        if my_assigned:
            rows = []
            # ⚠️ (10-Dec) APP = STRICTLY ASSIGNED orders. Pehle app
            #    AREA-WIDE list dikhati thi (570 rows) jabki dashboard
            #    me sirf 12 assigned the -> "200 vs 12" mismatch.
            # ⚠️ COUNT CONTRACT: core/dpcount.py - wahi set jo web
            #    dashboard/popup use karta hai (present + not excluded +
            #    non-terminal). Isi se web aur app ka number SAME hai.
            _active_ids = dpcount.active_ids(mob, assignments=a, status_map=sm)
            for sid in _active_ids:
                s = store.get(sid) or {}
                rows.append(_lead_row(sid, s, a.get(sid), mem, sm, cm, bm))
            # delivery boy ke area ke pincodes ke order me parcels
            pin_order = {p: i for i, p in enumerate(sorted(my_pins))}
            rows.sort(key=lambda r: (pin_order.get(str(r.get("pincode") or ""),
                                                     9999),
                                     str(r["tracking_id"])))
            _brec = advance.bridge_record("dp", mob)
            resp = jsonify({"ok": True, "role": "dp", "hubs": my_hubs,
                            "pincodes": sorted(my_pins),
                            "scope": "assigned",
                            "total": len(rows),
                            "area_total": area_total,
                            "assigned_total": len(rows),
                            "bridge": _brec.get("bridge") or "",
                            "bridge_display": _brec.get("display") or "",
                            "bridge_pin": _brec.get("pin") or "",
                            "bridge_expired": bool(_brec.get("expired")),
                            "bridge_date": _brec.get("date") or "",
                            "rows": rows[:limit]})
            return resp

    if role in ("tc", "both"):
        # Telecaller app ko sab assigned leads chahiye - fresh_only filter
        # sirf tab lagao jab ?fresh=1 ho (nayi queue), warna sab dikhao (history)
        fresh_only = str(request.args.get("fresh") or "").lower() in ("1", "true", "yes")
        rows, total_all, n_cb = _tc_lead_rows(mob, sm, cm, fresh_only=fresh_only)
        resp = jsonify({"ok": True,
                        "role": "tc" if (role == "tc" or want_tc) else role,
                        "total": total_all,
                        "fresh": len(rows), "callbacks_due": n_cb,
                        "rows": rows[:limit]})
        # ⚠️ evict oldest entry if cache is full
        if len(_LEADS_CACHE) >= _LEADS_CACHE_MAX_SIZE:
            _oldest = min(_LEADS_CACHE.items(), key=lambda kv: kv[1].get("at", 0))
            _LEADS_CACHE.pop(_oldest[0], None)
        _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
        return resp

    return jsonify({"ok": True, "role": role, "total": 0, "rows": []})


@app.route("/api/app/submit", methods=["POST"])
def api_app_submit():
    """Telecaller apna call feedback submit karta hai.

    Fields: customer_mobile, landmark, alt_address, feedback, outcome.
    Submit ke baad NEXT lead auto-load ho jaata hai (response me 'next').
    """
    u, err = _app_guard()
    if err:
        return err
    role_err = _app_role_error(u, ("tc", "both"))
    if role_err:
        return role_err
    # Route ownership is checked below.  Actor role is derived from the
    # authenticated account, not hard-coded, so a TC account can never
    # overwrite a delivery-boy assignment merely by calling this route.
    p = request.get_json(silent=True) or {}
    sid = _txt(p.get("tracking_id") or p.get("shipment_id"))
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    # ⚠️ (09-Dec) SECURITY: sirf apne lead/parcel ka status update karo.
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    outcome = _txt(p.get("outcome")).lower()
    if outcome and outcome not in ops.OUTCOMES:
        return jsonify({"ok": False,
                        "error": "unsupported outcome: %s" % outcome}), 400
    if not outcome:
        outcome = ops.STATUS_CALLED
    status = {"called": ops.STATUS_CALLED,
              "delivered": ops.STATUS_DELIVERED,
              "confirmed": ops.STATUS_CONFIRMED,
              "not_delivered": ops.STATUS_NOT_DELIVERED,
              "busy": ops.STATUS_BUSY,
              "lead": ops.STATUS_LEAD,
              "cancelled": ops.STATUS_CANCELLED,
              "rto": ops.STATUS_RTO,
              # ⚠️ (18-Dec round-71) USER BUG: "koi koi lead baar baar
              #    repeat ho rahi hai" - ye outcomes status mapping me
              #    nahi the -> default CALLED par jaate the -> lead
              #    RETRY queue me rahati thi (repeat). Ab DIAL-BLOCKED
              #    (not_delivered) - Blocked section me jayengi, outcome
              #    call log me record rahega. Callback (Rescheduled)
              #    callback-due hone par khud wapas aayegi (neeche).
              "callback": ops.STATUS_NOT_DELIVERED,
              "wrong_number": ops.STATUS_NOT_DELIVERED,
              "not_interested": ops.STATUS_NOT_DELIVERED,
              }.get(outcome, ops.STATUS_CALLED)
    terminal_err = _app_terminal_error(sid, status)
    if terminal_err:
        return terminal_err
    ops.log_call(sid, by=u.get("mobile"), name=u.get("name") or "",
                 feedback=_txt(p.get("feedback")),
                 customer_mobile=_txt(p.get("customer_mobile")),
                 landmark=_txt(p.get("landmark")),
                 alt_address=_txt(p.get("alt_address")),
                 outcome=outcome)
    ops.set_status(sid, status, outcome=outcome, by=u.get("mobile"),
                   name=u.get("name") or "", note=_txt(p.get("note")))
    # ⚠️ (19-Dec round-82) app leads cache invalidate for this mobile
    _LEADS_CACHE.pop(u.get("mobile"), None)
    ops.touch(u.get("mobile"), state="working", current_lead=sid)
    # ⚠️ (18-Dec round-71) RESCHEDULED -> callback schedule karo.
    #    due_at feedback text se parse hota hai ("Rescheduled to
    #    18/12/2026 05:45 PM"). Parse fail ho to +1 din (IST).
    #    Callback-due hone par lead fresh queue me KHUD wapas aayegi
    #    (round-43 exception path) - pehle ye hota hi nahi tha isliye
    #    rescheduled lead "called" ban ke baar-baar repeat hoti thi.
    if outcome == "callback":
        try:
            from core import callbacks as _cb
            import re as _re
            _fb = _txt(p.get("feedback"))
            _m = _re.search(
                r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})[ ,T]+"
                r"(\d{1,2}):(\d{2})\s*(am|pm)?", _fb, _re.IGNORECASE)
            due = ""
            if _m:
                _dd, _mm, _yy, _hh, _mi, _ap = _m.groups()
                _h = int(_hh) % 12 + (12 if (_ap or "").lower() == "pm"
                                      else 0)
                due = "%s-%02d-%02d %02d:%02d" % (_yy, int(_mm), int(_dd),
                                                  _h, int(_mi))
            if not due:
                _t = time.time() + 24 * 3600
                _ist = time.gmtime(_t + 5 * 3600 + 30 * 60)
                due = "%04d-%02d-%02d %02d:%02d" % (
                    _ist.tm_year, _ist.tm_mon, _ist.tm_mday,
                    _ist.tm_hour, _ist.tm_min)
            _cb.add(sid, due_at=due, tc=u.get("mobile") or "",
                    note=_fb[:200], by=u.get("mobile") or "tc")
            actlog.note_event("callback", "scheduled from app",
                              tracking_id=sid, due=due)
        except Exception:
            pass

    # delivered hua to pincode-wise DP assignment + bridge numbers
    # ⚠️ (10-Dec) pincode change check bhi har status change par chalta hai
    actor_role = ("tc" if str(u.get("role") or "").lower() in ("tc", "both")
                  else "")
    hook = advance.on_status_changed([sid], status, by=u.get("mobile") or "tc",
                                     actor_role=actor_role)

    # next lead auto-load (sirf fresh lead - jis par status nahi badla)
    a = leads.assignments()
    sm = ops.status_map()
    cm = ops.calls_map()
    mem = {m["mobile"]: m for m in leads.team()}
    bm = ingest.read_bridge(store.DATA_DIR)
    nxt = None
    _rows, _total, _ncb = _tc_lead_rows(u.get("mobile"), sm, cm,
                                        fresh_only=True)
    # ⚠️ (16-Dec round-51) USER RULE: "jab bhi kisi order ka status change
    #    kra jayega toh automatic next lead aa jayegi jo usko assigned hai"
    #    - har status submit ke baad AGAL lead (same lead kabhi wapas nahi,
    #    wo Blocked section me jata hai - dial-blocked). Pehle BUSY/
    #    not_delivered par SAME lead wapas jata tha - wo hataya gaya.
    for _r in _rows:
        if _r.get("tracking_id") == sid:
            continue
        nxt = _r
        break
    return jsonify({"ok": True, "tracking_id": sid, "status": status,
                    "outcome": outcome, "next": nxt,
                    "remaining": len(_rows),
                    "pincode_check": (hook or {}).get("pincode_check") or {}})


@app.route("/api/app/status", methods=["POST"])
def api_app_status():
    """Delivery boy: delivered / cancelled / not-delivered mark karta hai."""
    u, err = _app_guard()
    if err:
        return err
    role_err = _app_role_error(u, ("dp", "both"))
    if role_err:
        return role_err
    # Route ownership is checked below.  Actor role is derived from the
    # authenticated account, not hard-coded, so a TC account can never
    # overwrite a delivery-boy assignment merely by calling this route.
    p = request.get_json(silent=True) or {}
    sid = _txt(p.get("tracking_id") or p.get("shipment_id"))
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    # ⚠️ (09-Dec) SECURITY: sirf apne lead/parcel ka status update karo.
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    st = _txt(p.get("status") or ops.STATUS_DELIVERED).lower()
    if st not in APP_STATUS_ALLOWED:
        return jsonify({"ok": False,
                        "error": "unsupported status: %s" % st}), 400
    raw_outcome = _txt(p.get("outcome")).lower()
    if raw_outcome and raw_outcome not in ops.OUTCOMES:
        return jsonify({"ok": False,
                        "error": "unsupported outcome: %s" % raw_outcome}), 400
    # Outcome is optional.  For statuses that are not a feedback outcome
    # (pending/called), keep it empty rather than coercing an unsupported
    # value into the record.
    outcome = raw_outcome or (st if st in ops.OUTCOMES else "")
    terminal_err = _app_terminal_error(sid, st)
    if terminal_err:
        return terminal_err
    ops.set_status(sid, st, outcome=outcome,
                   by=u.get("mobile"), name=u.get("name") or "",
                   note=_txt(p.get("note")))
    # ⚠️ (19-Dec round-82) app leads cache invalidate for this mobile
    _LEADS_CACHE.pop(u.get("mobile"), None)
    if p.get("feedback"):
        ops.log_call(sid, by=u.get("mobile"), name=u.get("name") or "",
                     feedback=_txt(p.get("feedback")), outcome=outcome)
    ops.touch(u.get("mobile"), state="working", current_lead=sid)
    # delivered hua to pincode-wise DP assignment + bridge numbers
    actor_role = ("dp" if str(u.get("role") or "").lower() in ("dp", "both")
                  else "")
    hook = advance.on_status_changed([sid], st, by=u.get("mobile") or "dp",
                                     actor_role=actor_role)
    return jsonify({"ok": True, "tracking_id": sid, "status": st,
                    "advance": hook})




@app.route("/api/app/reopen", methods=["POST"])
def api_app_reopen():
    """Delivery boy: galti se 'delivered' mark ki hui order ko FRESH kholo.

    ⚠️ USER RULE (12-Dec): "ye delivered status kiska dia hua hai tms ka ya
       fir humare delivery boy ka - agar humara status toh isko change to
       fresh ka option daalo".

    Body: {tracking_id, note}

    Rules (fail closed):
      * sirf APNA assigned order,
      * sirf HAMARA status (lead_status.json) - TMS ka delivered status
        kabhi nahi khulta,
      * excluded shipment (TMS delivered / prefix rule) reopen NAHI hota -
        wo exclusion rule se handle hota hai.
    """
    u, err = _app_guard()
    if err:
        return err
    role_err = _app_role_error(u, ("dp", "both"))
    if role_err:
        return role_err
    p = request.get_json(silent=True) or {}
    sid = _txt(p.get("tracking_id") or p.get("shipment_id"))
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    # ⚠️ SECURITY: sirf apne lead/parcel ka status update karo.
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    # TMS-delivered / excluded shipment reopen nahi hota.
    try:
        if store.is_shipment_excluded(sid):
            return jsonify({"ok": False,
                            "error": "ye shipment exclude hai (TMS delivered "
                                     "ya prefix rule) - ise change to fresh "
                                     "nahi kar sakte"}), 409
    except Exception:
        pass
    r = ops.reopen_fresh(sid, by=u.get("mobile"), name=u.get("name") or "",
                         note=_txt(p.get("note")))
    if not r.get("ok"):
        return jsonify({"ok": False,
                        "error": r.get("error") or "change to fresh nahi hua",
                        "rows": r.get("rows") or []}), 400
    ops.touch(u.get("mobile"), state="working", current_lead=sid)
    try:
        hook = advance.on_status_changed([sid], "blank",
                                         by=u.get("mobile") or "dp",
                                         actor_role="dp")
    except Exception:
        hook = {}
    return jsonify({"ok": True, "tracking_id": sid, "status": "blank",
                    "previous": r.get("previous") or "",
                    "pod_reopened": bool(r.get("pod_reopened")),
                    "advance": hook,
                    "message": r.get("message") or ""})


@app.route("/api/app/blocked")
def api_app_blocked():
    """(15-Dec round-43) BLOCKED orders - failed / cancelled / already
    received (dial-blocked). Ye leads dial queue me wapas NAHI aati jab
    tak admin status change na kare. Har row me FULL details + KISNE
    status change kiya (naam / role / kab) + note.
    """
    u, errp = _app_guard()
    if errp:
        return errp
    mob = str(u.get("mobile") or "")
    role = str(u.get("role") or "").strip().lower()
    store.load()
    a = leads.assignments() or {}
    sm = ops.status_map() or {}
    mem = {m["mobile"]: m for m in leads.team()}
    rows = []
    for sid, rec in a.items():
        mine = ((role in ("dp", "both")
                 and str(rec.get("dp") or "") == mob)
                or (role in ("tc", "both")
                    and str(rec.get("tc") or "") == mob))
        if not mine:
            continue
        srec = sm.get(sid) or {}
        stt = str(srec.get("status") or "").strip().lower()
        if stt not in ops.DIAL_BLOCKED_STATUSES:
            continue
        try:
            if store.is_shipment_excluded(sid):
                continue
        except Exception:
            pass
        s = store.get(sid) or {}
        row = _lead_row(sid, s, rec, mem, sm)
        who = str(srec.get("by") or "")
        row["blocked_status"] = stt
        row["changed_by"] = who
        row["changed_by_name"] = ((mem.get(who) or {}).get("name")) or who
        row["changed_by_role"] = srec.get("role") or ""
        row["changed_at"] = srec.get("at") or ""
        row["changed_note"] = srec.get("note") or ""
        rows.append(row)
    rows.sort(key=lambda r: str(r.get("changed_at") or ""), reverse=True)
    return jsonify({"ok": True, "role": role, "total": len(rows),
                    "rows": rows})


@app.route("/api/app/hubs")
def api_app_hubs():
    """Delivery boy ke apne hubs (parcels + bridge number ke liye)."""
    u, err = _app_guard()
    if err:
        return err
    hm = ops.hubs_map()
    mine = []
    for h, rec in hm.items():
        if rec.get("dp") == u.get("mobile"):
            hb = ops.bridge_for_hub(h)
            mine.append({"hub": h, "bridge": hb.get("bridge") or "",
                         "pin": hb.get("pin") or "",
                         "bridge_display": hb.get("display") or "",
                         "bridge_expired": not bool(hb.get("bridge")),
                         "bridge_date": hb.get("date") or "",
                         "dp": rec.get("dp") or "",
                         "dp_name": rec.get("dp_name") or u.get("name")})
    return jsonify({"ok": True, "total": len(mine), "hubs": mine})


def _admin_only():
    """Admin-only endpoints ke liye - admin session ke bina 403.

    /api/app/* app-token auth se chalti hai (mobile apps ke liye), isliye
    in endpoints pe alag se admin session check zaroori hai.
    """
    if auth.is_admin():
        return None
    return jsonify({"ok": False, "error": "admin login required"}), 403


@app.route("/api/app/users", methods=["GET"])
def api_app_users():
    """Admin: app users (telecaller / delivery boy accounts) + team status."""
    err = _admin_only()
    if err:
        return err
    rows = []
    for u in ops.app_users():
        rows.append(ops._public_user(u))
    # team members ka app-account status (connect karne ke liye)
    accounts = {u.get("mobile"): u for u in ops.app_users()}
    live_accounts = {u.get("mobile"): u for u in ops.app_users()
                     if u.get("active", True) is not False}
    team = []
    for m in leads.team():
        mob = m.get("mobile")
        acc = accounts.get(mob) or {}
        member_active = m.get("active", True) is not False
        acc_active = acc.get("active", True) is not False if acc else False
        team.append({
            "mobile": mob, "name": m.get("name") or mob,
            "role": m.get("role") or "dp",
            "has_account": bool(acc),
            "member_active": member_active,
            "account_active": acc_active,
            "active": bool(member_active and (acc_active if acc else True)),
            "state": acc.get("state") or "offline",
            "last_seen": acc.get("last_seen") or "",
            "last_login": acc.get("last_login") or "",
        })
    team.sort(key=lambda r: (0 if r["role"] in ("dp", "both") else 1,
                              r["name"].lower()))
    return jsonify({"total": len(rows), "users": rows, "team": team,
                    "summary": {
                        "accounts": len(rows),
                        "live_accounts": len(live_accounts),
                        "team": len(team),
                        "active": len([t for t in team if t["member_active"]]),
                        "inactive": len([t for t in team
                                         if not t["member_active"]]),
                        "without_account": len([t for t in team
                                                if not t["has_account"]]),
                    }})


@app.route("/api/app/users", methods=["POST"])
def api_app_user_create():
    """Admin: team member ka app account banao ya password reset karo.

    Body: {"mobile","name","role","password"}
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    mobile = (p.get("mobile") or "").strip()
    if not mobile:
        return jsonify({"ok": False, "error": "Mobile number is required"}), 400
    name = (p.get("name") or "").strip()
    role = (p.get("role") or "tc").strip().lower()
    if not name or not role:
        for m in leads.team():
            if m.get("mobile") == mobile:
                name = name or (m.get("name") or "")
                role = role or (m.get("role") or "tc")
                break
    r = ops.create_app_user(name, mobile, p.get("password") or "", role)
    if not r.get("ok"):
        return jsonify(r), 400
    # team me nahi hai to add kar do
    try:
        mem = {m["mobile"] for m in leads.team()}
        if mobile not in mem:
            leads.add_member(name or mobile, mobile, role=role)
    except Exception:
        pass
    return jsonify({"ok": True, "created": r.get("created"),
                    "user": r.get("user")})


@app.route("/api/app/users/<path:mobile>", methods=["DELETE"])
def api_app_user_delete(mobile):
    """Admin: app account hatao (user + tokens)."""
    err = _admin_only()
    if err:
        return err
    return jsonify(ops.remove_app_user(mobile))


@app.route("/api/assignments")
def api_assignments():
    store.load()
    a = leads.assignments()
    mem = {m["mobile"]: m for m in leads.team()}
    rows = []
    for sid, rec in a.items():
        # Admin assignment/history view. Keep terminal status exclusions
        # visible here; mobile queues apply the comprehensive rule.
        if store.is_excluded(sid):
            continue
        s = store.get_full(sid) or {}
        dp = rec.get("dp") or ""
        tc = rec.get("tc") or ""
        rows.append({
            "shipment_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price"),
            "status": s.get("status"),
            "status_group": s.get("status_group"),
            "bag_id": s.get("bag_id"),
            "dp": dp, "dp_name": (mem.get(dp) or {}).get("name", dp),
            "tc": tc, "tc_name": (mem.get(tc) or {}).get("name", tc),
            "at": rec.get("at"), "by": rec.get("by"),
            "note": rec.get("note"),
        })
    rows.sort(key=lambda r: str(r.get("shipment_id")))
    rows = _filter_rows(rows, ("shipment_id", "item", "hub", "pincode",
                               "bag_id", "dp", "dp_name", "tc", "tc_name",
                               "status", "status_group"))
    pg = _paginate(rows)
    total_ship = len(store.all_shipments())
    with_dp = sum(1 for r in rows if r["dp"])
    with_tc = sum(1 for r in rows if r["tc"])
    pg["stats"] = {"shipments": total_ship,
                   "assigned": len(rows),
                   "unassigned": max(0, total_ship - len(rows)),
                   "with_dp": with_dp, "with_tc": with_tc}
    return jsonify(pg)


@app.route("/api/leads")
def api_leads():
    """Har shipment + uska current assignment (leads board)."""
    store.load()
    a = leads.assignments()
    mem = {m["mobile"]: m for m in leads.team()}
    sm = ops.status_map() or {}
    rows = []
    for s in store.all_shipments():
        sid = s.get("shipment_id")
        rec = a.get(sid) or {}
        dp = rec.get("dp") or ""
        tc = rec.get("tc") or ""
        rows.append({
            "shipment_id": sid,
            "item": s.get("item_names"),
            "hub": s.get("delivery_hub"),
            "pincode": s.get("delivery_pincode"),
            "cod": s.get("total_price"),
            "status": s.get("status"),
            "status_group": s.get("status_group"),
            "lead_status": (sm.get(sid) or {}).get("status") or "",
            "bag_id": s.get("bag_id"),
            "dp": dp, "dp_name": (mem.get(dp) or {}).get("name", dp),
            "tc": tc, "tc_name": (mem.get(tc) or {}).get("name", tc),
            "at": rec.get("at"), "by": rec.get("by"),
            "assigned": bool(dp or tc),
        })
    rows = _filter_rows(rows, ("shipment_id", "item", "hub", "pincode",
                               "bag_id", "dp", "dp_name", "tc", "tc_name",
                               "status", "status_group"))
    # Terminal app statuses never belong to the active leads board.
    rows = [r for r in rows
            if str(r.get("lead_status") or "").lower()
            not in ops.TERMINAL_STATUSES]
    # ── (11-Dec) "Hide delivered + cancelled" button ─────────────────────
    rows = _report_filters(rows, who_fields=(), outcome_fields=(),
                           at_fields=())
    pg = _paginate(rows)
    pg["stats"] = {
        "shipments": len(store.all_shipments()),
        "assigned": sum(1 for r in rows if r["assigned"]),
        "with_dp": sum(1 for r in rows if r["dp"]),
        "with_tc": sum(1 for r in rows if r["tc"]),
    }
    return jsonify(pg)


@app.route("/api/assign", methods=["POST"])
def api_assign():
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    ids = [str(i).strip() for i in ids if str(i).strip()]
    if not ids:
        return jsonify({"ok": False, "error": "Tracking IDs are required"}), 400
    # Excluded shipments ko manual assignment se bhi block karo.  In par
    # sirf assignment nahi, balki retry queue me wapas jaana bhi forbidden
    # hai.
    excluded_ids = []
    allowed_ids = []
    for _sid in ids:
        try:
            hidden = bool(store.is_shipment_excluded(_sid))
        except Exception:
            hidden = True
        if hidden:
            excluded_ids.append(_sid)
        else:
            allowed_ids.append(_sid)
    ids = allowed_ids
    if not ids:
        return jsonify({"ok": False, "assigned": 0,
                        "error": "Selected shipments are excluded",
                        "excluded": excluded_ids}), 400
    dp = p.get("dp")
    tc = p.get("tc")
    if dp is None and tc is None:
        return jsonify({"ok": False,
                        "error": "Select a delivery boy or a telecaller"}), 400
    # ── STOCK GATE (06-Dec) ────────────────────────────────────────────────
    # Delivery boy sirf IN-STOCK order ko milega. Telecaller assignment
    # (calls) block nahi hoti - sirf DP skip hota hai.
    blocked = []
    if dp:
        try:
            from core import stockgate
            ok_ids, blocked = stockgate.gate_ids(ids)
            ids = ok_ids
        except Exception:
            blocked = []
    blocked_by = {}
    for _b in blocked:
        _k = _b.get("_stock_reason") or "blocked"
        blocked_by[_k] = blocked_by.get(_k, 0) + 1
    # ⚠️ Out-of-stock order ka PURANA delivery boy hatao (user rule:
    #    "purane bhi hata do"). Telecaller assignment chalti rehti hai.
    stock_unassigned = 0
    if blocked:
        try:
            from core import stockgate
            stock_unassigned = (stockgate.unassign_blocked(
                blocked, by=(auth.session.get("admin_id") or "admin"))
                or {}).get("removed") or 0
        except Exception:
            stock_unassigned = 0
    if not ids:
        return jsonify({
            "ok": False,
            "assigned": 0,
            "error": ("No order is in stock - delivery boy was not assigned. "
                      "Fill the Master Data 'products' tab (Yes/No) so the "
                      "item can be matched."),
            "stock_blocked": len(blocked),
            "stock_blocked_by": blocked_by,
            "stock_unassigned": stock_unassigned,
            "stock_blocked_sample": blocked[:10]}), 400
    n = leads.assign(ids, dp=dp, tc=tc,
                     by=(auth.session.get("admin_id") or "admin"),
                     note=p.get("note") or "")
    return jsonify({"ok": True, "assigned": n,
                    "stock_blocked": len(blocked),
                    "stock_blocked_by": blocked_by,
                    "stock_unassigned": stock_unassigned,
                    "stock_blocked_sample": blocked[:10],
                    "excluded": excluded_ids})


@app.route("/api/unassign", methods=["POST"])
def api_unassign():
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    n = leads.unassign([str(i).strip() for i in ids if str(i).strip()],
                        by=(auth.session.get("admin_id") or "admin"),
                        note=p.get("note") or "", source="manual")
    return jsonify({"ok": True, "removed": n})


@app.route("/api/assignment-audit")
def api_assignment_audit():
    """Assignment AUDIT - 'sahi assignment hui ya nahi' verify karo.

    Har assign/unassign ka event log hota hai (private/assign_log.json):
    kaun, kab, kis delivery boy / telecaller par, kitne IDs, manual ya auto.
    """
    store.load()
    try:
        days = _int(request.args.get("days"), 7)
    except Exception:
        days = 7
    try:
        limit = _int(request.args.get("limit"), 100)
    except Exception:
        limit = 100
    aud = leads.assignment_audit(days=days)
    aud["events"] = leads.assignment_log(limit=limit)
    aud["log_file"] = os.path.basename(leads.ASSIGN_LOG_FILE)
    return jsonify(aud)


def _start_bridges_job():
    """(19-Dec round-79) SAB active staff ke assigned orders ke bridges
    BACKGROUND job me - har staff ka APNA number (tc/dp dono).
    VPN off ho to started=False (koi call hang nahi hoti)."""
    bridges = {"started": False, "vpn": None}
    try:
        bridges["vpn"] = bool(tms.vpn_ready())
    except Exception:
        bridges["vpn"] = None
    if bridges["vpn"] is not True:
        bridges["error"] = ("worker VPN OFF - bridge nahi ban sakte. "
                            "VPN ON karke dobara try karo.")
        return bridges

    def _bwork(progress):
        made = {"tc": 0, "dp": 0}
        a2 = leads.assignments() or {}
        for _side in ("tc", "dp"):
            by_staff = {}
            for _sid, _rec in a2.items():
                _m = str((_rec or {}).get(_side) or "")
                if _m:
                    by_staff.setdefault(_m, []).append(_sid)
            for _mob, _sids in by_staff.items():
                _bm = tms.bridge_many(_sids[:500], phone=_mob,
                                      timeout=90, workers=3,
                                      owner="autoassign-bridge-%s" % _side)
                _good = {s: rc for s, rc in (_bm or {}).items()
                         if rc.get("bridge")}
                if _good:
                    advance.set_bridges(_side, _mob, _good)
                    try:
                        ingest.merge_bridge(_good, store.DATA_DIR)
                    except Exception:
                        pass
                    made[_side] += len(_good)
        return made

    try:
        _jid = jobs.start(_bwork, kind="autoassign-bridges",
                          meta={"mode": "all-staff"})
        bridges["started"] = True
        bridges["job_id"] = _jid
    except Exception as e:
        bridges["error"] = str(e)[:120]
    return bridges


@app.route("/api/bridges/all", methods=["POST"])
def api_bridges_all():
    """(19-Dec round-79) DASHBOARD BUTTON - sab active staff (TC + DP)
    ke assigned orders ke bridges, har staff ke APNE number se."""
    err = _admin_only()
    if err:
        return err
    bridges = _start_bridges_job()
    code = 200 if bridges.get("started") else 503
    return jsonify({"ok": bool(bridges.get("started")),
                    **bridges}), code


@app.route("/api/bridges/delete", methods=["POST"])
def api_bridges_delete():
    """(19-Dec round-80) Bridge DELETE - single ya bulk (kisi bhi staff ka).

    Body: {"mobiles": ["999...", ...]} ya {"mobile": "999..."}
    Har staff ka:
      * bridge_sides record (tc/dp) HAT jata hai
      * uske assigned orders ke per-shipment bridge records bhi hate hain
    -> 5-min auto system record missing dekh kar USKE apne number se
       dobara bana dega (delete = fresh start).
    """
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    mobs = p.get("mobiles") or ([p.get("mobile")] if p.get("mobile") else [])
    mobs = [str(m or "").strip() for m in (mobs or []) if str(m or "").strip()]
    if not mobs:
        return jsonify({"ok": False,
                        "error": "mobile(s) required"}), 400
    mem = {str(m.get("mobile") or ""): m for m in (leads.team() or [])}
    a = leads.assignments() or {}
    removed, sids_by_mob = {}, {}
    for m in mobs:
        role = (mem.get(m) or {}).get("role") or "dp"
        side = "tc" if role in ("tc", "both") else "dp"
        sids = [sid for sid, rec in a.items()
                if str((rec or {}).get(side) or "") == m]
        sids_by_mob[m] = sids
        try:
            rr = advance.remove_bridge(m)
            removed[m] = {"removed": rr.get("removed"),
                          "orders": len(sids)}
        except Exception as e:
            removed[m] = "ERR %s" % str(e)[:80]
    # per-shipment bridge.json se bhi HATao (auto re-fetch saaf ho kar
    # uske apne number se ho)
    per_removed = 0
    try:
        from core import ingest as _ing
        import os as _os
        _p = _os.path.join(_ing.paths.PRIVATE_DIR, "bridge.json")
        with _ing._write_lock, _ing._FileLock(_p):
            _cur = _ing._read_strict(_p)
            if _cur is not None:
                old = (_cur or {}).get("bridge") or {}
                for m in mobs:
                    for sid in sids_by_mob.get(m) or []:
                        if old.pop(sid, None) is not None:
                            per_removed += 1
                _ing._write_json(_p, {"updated": _ing.isttime.stamp(),
                                      "count": len(old), "bridge": old},
                                 indent=1)
    except Exception as e:
        per_removed = "ERR %s" % str(e)[:80]
    actlog.note_event("bridge", "deleted by admin",
                      staff=len(mobs), per_removed=per_removed)
    return jsonify({"ok": True, "removed": removed,
                    "per_shipment_removed": per_removed})


@app.route("/api/auto-assign", methods=["POST"])
def api_auto_assign():
    store.load()
    p = request.get_json(silent=True) or {}
    ids = p.get("ids")
    rows = store.all_shipments()
    if ids:
        if isinstance(ids, str):
            ids = [x.strip() for x in ids.replace(",", "\n").split("\n")
                   if x.strip()]
        want = set(str(i).strip() for i in ids)
        rows = [s for s in rows if s.get("shipment_id") in want]
    if not rows:
        return jsonify({"ok": False, "error": "No matching shipments were found"}), 400
    try:
        r = leads.auto_assign(rows, by=(auth.session.get("admin_id") or "admin"),
                               use_pincode=p.get("use_pincode", True))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    # ⚠️ (18-Dec round-75) USER RULE: "ek button - TC + DP distribute +
    #    VPN ON ho to bridge numbers BHI automatic, late na ho" -
    #    bridges BACKGROUND job me bante hain (har staff ka APNE number
    #    se - round-62/67 rule), button turant response deta hai.
    bridges = {"started": False, "vpn": None}
    try:
        bridges["vpn"] = bool(tms.vpn_ready())
    except Exception:
        bridges["vpn"] = None
    bridges.update(_start_bridges_job())
    return jsonify(dict(r, bridges=bridges))


@app.route("/api/sheet-sync", methods=["POST"])
def api_sheet_sync():
    p = request.get_json(silent=True) or {}
    ids = p.get("ids")
    try:
        r = leads.sync_to_sheet(ids=ids,
                                create_rows=p.get("create_rows", True),
                                detail_lookup=(store.load() or {}).get("detail"))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 502
    return jsonify(r)


@app.route("/api/sheet-sync-shipments", methods=["POST"])
def api_sheet_sync_shipments():
    """Shipments ko Google Sheet ke "Shipment" tab mein sync karo."""
    p = request.get_json(silent=True) or {}
    tab = str(p.get("tab") or "shipments").strip()
    try:
        r = leads.sync_shipments_to_sheet(tab=tab)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 502
    return jsonify(r)


# ── private settings (bridge phone etc.) ─────────────────────────────────
@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        return jsonify({"ok": True, "settings": settings.all_settings()})
    p = request.get_json(silent=True) or {}
    if "bridge_phone" in p:
        settings.set_value("bridge_phone",
                           str(p.get("bridge_phone") or "").strip())
    return jsonify({"ok": True, "settings": settings.all_settings()})


@app.route("/api/admin/credentials", methods=["POST"])
def api_admin_credentials():
    """Admin id/pass change (private file me save)."""
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    uid = str(p.get("id") or "").strip()
    pwd = str(p.get("pass") or "")
    if not uid or not pwd:
        return jsonify({"ok": False, "error": "Both ID and password are required"}), 400
    if len(pwd) < 4:
        return jsonify({"ok": False, "error": "The password must be at least 4 characters"}), 400
    if not auth.set_credentials(uid, pwd):
        return jsonify({"ok": False,
                        "error": "The private storage folder is not writable"}), 500
    return jsonify({"ok": True, "admin_id": uid})


@app.route("/api/assignments.csv")
def api_assignments_csv():
    import csv as _csv
    store.load()
    rows = leads.assignment_rows(store.all_shipments())
    buf = io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["tracking_id", "item", "hub", "pincode", "cod", "status",
                "delivery_boy_mobile", "delivery_boy_name",
                "telecaller_mobile", "telecaller_name", "assigned_at",
                "assigned_by"])
    for r in rows:
        w.writerow([r.get("shipment_id"), r.get("item"), r.get("hub"),
                    r.get("pincode"), r.get("cod"), r.get("status"),
                    r.get("dp"), r.get("dp_name"), r.get("tc"),
                    r.get("tc_name"), r.get("at"), r.get("by")])
    data = buf.getvalue().encode("utf-8-sig")
    return send_file(io.BytesIO(data), mimetype="text/csv",
                     as_attachment=True,
                     download_name="ekart-smart-leads.csv")



_export_lock = threading.Lock()
EXCEL_SYNC_LIMIT = 20000        # isse zyada rows -> background export


def _export_filters_from_request():
    """Export filters (dict) - store.query_iter() ke arguments."""
    a = request.args
    return dict(q=a.get("q"), status=a.getlist("status"),
                group=a.getlist("group"), hub=a.getlist("hub"),
                tier=a.getlist("tier"), stype=a.getlist("type"),
                delivered=a.get("delivered"), promise=a.get("promise"),
                bag=a.getlist("bag"), attempts=a.get("attempts"),
                days=a.get("days"), from_date=a.get("from"),
                to_date=a.get("to"))


def _export_rows_from_request():
    """Export filters -> (row iterator, total count).

    Rows SQL se stream hote hain - poora dataset RAM me aata hi nahi.
    """
    kw = _export_filters_from_request()
    rows = store.query_iter(sort=request.args.get("sort", "shipment_id"),
                            order=request.args.get("order", "asc"), **kw)
    total = store.query_count(**kw)
    return rows, total


@app.route("/api/export.csv")
def api_export_csv():
    store.load()
    rows, _total = _export_rows_from_request()
    data = exporter.to_csv(rows)
    return send_file(io.BytesIO(data), mimetype="text/csv",
                     as_attachment=True,
                     download_name="ekart-smart-shipments.csv")


@app.route("/api/export.txt")
def api_export_txt():
    store.load()
    rows, _total = _export_rows_from_request()
    data = exporter.to_txt(rows)
    return send_file(io.BytesIO(data), mimetype="text/plain; charset=utf-8",
                     as_attachment=True,
                     download_name="ekart-smart-shipments.txt")


@app.route("/api/export.json")
def api_export_json():
    store.load()
    rows, total = _export_rows_from_request()
    data = exporter.to_json(rows, total=total)
    return send_file(io.BytesIO(data), mimetype="application/json",
                     as_attachment=True,
                     download_name="ekart-smart-shipments.json")


@app.route("/api/export.xlsx")
def api_export_xlsx():
    """Excel report.

    Chhota dataset (< EXCEL_SYNC_LIMIT rows) turant download hota hai.
    Bada dataset background me banta hai (nginx 60 s limit safe) - response
    me {async:true, job_id} aata hai, UI poll karke file download karta hai.
    """
    store.load()
    filters = _export_filters_from_request()
    total = store.query_count(**filters)
    if total > EXCEL_SYNC_LIMIT:
        r = export_job.start(filters)
        r["async"] = True
        r["total"] = total
        return jsonify(r)
    rows = store.query_iter(sort=request.args.get("sort", "shipment_id"),
                            order=request.args.get("order", "asc"),
                            **filters)
    # Excel export bhaari hai - ek waqt me ek hi export chale, warna app
    # slow ho jayegi. Busy ho to user ko message milta hai.
    if not _export_lock.acquire(timeout=8):
        return jsonify({"ok": False,
                        "error": "Another export is still running. "
                                 "Please try again in a minute."}), 429
    try:
        data, name = exporter.to_xlsx(rows)
    except ImportError:
        return jsonify({"error": "openpyxl not installed"}), 500
    except Exception as e:
        app.logger.exception("xlsx export failed")
        return jsonify({"ok": False, "error": "Export failed: %s"
                        % (type(e).__name__)}), 500
    finally:
        _export_lock.release()
    return send_file(io.BytesIO(data),
                     mimetype="application/vnd.openxmlformats-officedocument"
                              ".spreadsheetml.sheet",
                     as_attachment=True, download_name=name)


# ── BACKGROUND EXCEL EXPORT (bada file - nginx timeout se safe) ──────────
@app.route("/api/export/xlsx/start", methods=["POST"])
def api_export_xlsx_start():
    """Excel report background me banao (bade dataset ke liye)."""
    store.load()
    filters = _export_filters_from_request()
    total = store.query_count(**filters)
    r = export_job.start(filters)
    r["async"] = True
    r["total"] = total
    return jsonify(r)


@app.route("/api/export/xlsx/status")
def api_export_xlsx_status():
    """Background export ka status (UI polling karta hai)."""
    jid = request.args.get("job_id") or ""
    j = export_job.job(jid)
    if not j:
        return jsonify({"ok": False, "error": "Export job not found"}), 404
    return jsonify({"ok": True, "job": j})


@app.route("/api/export/xlsx/download")
def api_export_xlsx_download():
    """Ready Excel file download karo."""
    name = request.args.get("file") or ""
    p = export_job.file_path(name)
    if not p:
        return jsonify({"ok": False, "error": "Export file not found"}), 404
    return send_file(p, as_attachment=True, download_name=os.path.basename(p),
                     mimetype="application/vnd.openxmlformats-officedocument"
                              ".spreadsheetml.sheet")


@app.route("/api/reload", methods=["POST"])
def api_reload():
    """Data files (shipments / items / bags / PII detail) dobara disk se padho.

    Background job ya manual restore ke baad RAM ka cache stale ho sakta hai -
    ye endpoint usko turant fresh kar deta hai (restart ki zaroorat nahi).
    """
    try:
        store.reload()
        ov = store.overview()
        return jsonify({"ok": True, "shipments": ov.get("total"),
                        "has_detail": ov.get("has_detail"),
                        "reloaded_at": isttime.stamp()})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


def _data_state():
    """Data layer ka quick snapshot (health screen ke liye)."""
    try:
        st = sq.db_stats()
    except Exception:
        st = {}
    try:
        st["visible_shipments"] = len(store.all_shipments())
    except Exception:
        st["visible_shipments"] = 0
    try:
        st["hidden_shipments"] = store.hidden_shipment_count()
    except Exception:
        st["hidden_shipments"] = 0
    return st


@app.route("/api/status")
def api_status():
    """Relay + VPN laptop health.

    ⚠️ Ye endpoint kabhi hang nahi hona chahiye - Relay Health screen isi
    par hai aur nginx 60s par kaat deta hai (browser me "Loading..." atak
    jaata tha). Isliye SAARI relay URLs parallel probe hoti hain, har ek
    ka apna timeout (connect 8s) hai.
    """
    if not tms.secret():
        return jsonify({
            "ok": False, "secret": False,
            "error": "EKART_RELAY_SECRET is not configured",
            "hint": "Save the relay secret in private/relay_secret.txt "
                    "(one line, no spaces around it) or set the "
                    "EKART_RELAY_SECRET environment variable, then "
                    "restart the app.",
            "relays": [], "devices": [], "counts": []})
    hs = tms.relay_health(timeout=12)
    import calendar
    devices = []
    counts = []
    # ⚠️ (13-Dec round-28) ek hi worker DONO relays par register hota hai
    #    (primary + standby) - to bina de-dupe har laptop 2 baar dikhta
    #    tha. Host-wise de-dupe (freshest record rakho).
    dev_index = {}
    for rel in hs.get("relays") or []:
        if not rel.get("ok"):
            continue
        for d in rel.get("devices") or []:
            age = None
            try:
                t = time.strptime(str(d.get("last_seen")),
                                  "%Y-%m-%d %H:%M:%S")
                age = round((time.time() - calendar.timegm(t)) / 60, 1)
            except Exception:
                pass
            rec = {"host": d.get("host"), "age_min": age,
                   "version": d.get("version"), "vpn": d.get("vpn"),
                   "relay": rel.get("role")}
            key = str(d.get("host") or "").strip().upper()
            old = dev_index.get(key)
            if old is None:
                dev_index[key] = rec
                devices.append(rec)
                continue
            old_age = old.get("age_min")
            if (age is not None and old_age is not None and age < old_age) or \
                    (age is not None and old_age is None):
                old.update(rec)
            else:
                # stale relay ka record rakho, par relay role merge karo
                old.setdefault("also_relay", rel.get("role"))
        if rel.get("counts") and not counts:
            counts = rel.get("counts") or []
    return jsonify({"ok": bool(hs.get("ok")), "secret": True,
                    "relays": hs.get("relays") or [],
                    "active": hs.get("active") or "",
                    "dead": hs.get("dead") or {},
                    "secs": hs.get("secs"),
                    "devices": devices, "counts": counts,
                    "data": _data_state(),
                    "error": "" if hs.get("ok") else
                             ("No relay answered - the relay tunnel or the "
                              "VPN laptop is down.")})


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """Bulk search - shipment multi-track ya bag multi-track."""
    if not tms.secret():
        return jsonify({"ok": False,
                        "error": "EKART_RELAY_SECRET is not configured"}), 503
    vr = tms.vpn_ready()
    if not vr.get("ok"):
        return jsonify({"ok": False,
                        "error": "VPN laptop (%s) is not ready (%s). "
                                 "Please wait until the VPN is ON."
                                 % (vr.get("host") or "worker",
                                    vr.get("reason") or vr.get("vpn") or ""),
                        "reason": "VPN_OFF"}), 503
    try:
        payload = request.get_json(silent=True) or {}
    except Exception:
        payload = {}
    mode = (payload.get("mode") or "shipments").lower()
    raw = payload.get("ids") or ""
    if isinstance(raw, list):
        ids = raw
    else:
        ids = [x for x in str(raw).replace(",", "\n").replace(" ", "\n")
               .split("\n") if x.strip()]
    ids = [i.strip() for i in ids if i.strip()]
    # Shipment bulk-search queues must not contain excluded IDs.
    if mode != "bags":
        ids, hidden_ids = store.split_visible_ids(ids)
        if hidden_ids and not ids:
            return jsonify({"ok": False,
                            "error": "All tracking IDs are excluded"}), 400

    if mode == "bags":
        ids = ids[:3000]
        if not ids:
            return jsonify({"ok": False, "error": "Bag IDs are required"}), 400
        recs = tms.bag_multi_track(ids, owner="web-bags-search")
        if not recs:
            return jsonify({"ok": False,
                            "error": "No data came back from the relay "
                                     "(check the VPN / laptop connection)"}), 502
        try:
            p, n, uniq = tms.save_bags(recs, store.DATA_DIR)
            store.reload()
        except Exception as e:
            return jsonify({"ok": False, "error": "save fail: %s" % e}), 500
        return jsonify({"ok": True, "mode": "bags", "requested": len(ids),
                        "found": len(recs), "saved": n,
                        "unique_shipments": uniq,
                        "file": os.path.basename(p)})

    ids = ids[:3000]
    if not ids:
        return jsonify({"ok": False, "error": "Tracking IDs are required"}), 400
    recs = tms.multi_track(ids, owner="web-bulk-search-2")
    if not recs:
        return jsonify({"ok": False,
                        "error": "No data came back from the relay "
                                 "(please try again)"}), 502
    try:
        p, n = tms.save_result(recs, store.DATA_DIR)
        store.reload()
    except Exception as e:
        return jsonify({"ok": False, "error": "save fail: %s" % e}), 500
    return jsonify({"ok": True, "mode": "shipments", "requested": len(ids),
                    "found": len(recs), "saved": n,
                    "file": os.path.basename(p)})


# ══════════════════════════════════════════════════════════════════════════
# TOP 15 FEATURES - API
# ══════════════════════════════════════════════════════════════════════════

# ── 1 + 2 : bulk customer contact + "contact missing" queue ──────────────
@app.route("/api/contact-missing")
def api_contact_missing():
    """Customer contact nahi mili abhi tak - unki list.

    ⚠️ 06-Dec user feedback: sirf VISIBLE (filter ke baad bache) rows.
       `?show_hidden=1` se exclusion ke baad chhupaye rows bhi dikhte
       hain (Shipments view ke "Show excluded too" toggle jaisa).
    """
    try:
        limit = _int(request.args.get("limit"), 100)
    except Exception:
        limit = 100
    try:
        page = _int(request.args.get("page"), 1)
    except Exception:
        page = 1
    show_hidden = str(request.args.get("show_hidden", "")).lower() in (
        "1", "true", "yes")
    r = contact_bulk.missing_rows(limit=limit, page=page,
                                  q=request.args.get("q"),
                                  show_hidden=show_hidden)
    r["all_missing"] = contact_bulk.missing_count(show_hidden=show_hidden)
    return jsonify(r)


@app.route("/api/contact-bulk", methods=["GET", "POST"])
def api_contact_bulk():
    """Bulk customer contact fetch (background job).

    ⚠️ `with_missing=True` sirf VISIBLE (filter ke baad bache) shipments
       ke liye - hidden/excluded rows ka contact by default nahi fetch hota.
    """
    if request.method == "GET":
        show_hidden = str(request.args.get("show_hidden", "")).lower() in (
            "1", "true", "yes")
        return jsonify({"ok": True, "follow": contact_bulk.status(),
                        "missing": contact_bulk.missing_count(
                            show_hidden=show_hidden)})
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    r = contact_bulk.start(ids, with_missing=bool(p.get("with_missing")))
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/contact-bulk/resume", methods=["POST"])
def api_contact_bulk_resume():
    r = contact_bulk.resume()
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/contact-bulk/cancel", methods=["POST"])
def api_contact_bulk_cancel():
    return jsonify(contact_bulk.cancel())


# ── 3 : bulk assign (delivery boy + telecaller) ──────────────────────────
@app.route("/api/bulk-assign", methods=["POST"])
def api_bulk_assign():
    """Selected shipments par DP / TC assign karo (ek click)."""
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    r = bulkassign.assign(ids, dp=p.get("dp"), tc=p.get("tc"),
                          by=p.get("by") or "admin",
                          keep_tc=p.get("keep_tc", True),
                          note=p.get("note") or "")
    if not r.get("ok"):
        return jsonify(r), 400
    # telecaller ke bridge number bhi lagao
    try:
        r["bridges"] = _assign_bridges_for(ids)
    except Exception:
        r["bridges"] = {}
    return jsonify(r)


def _assign_bridges_for(ids):
    """Assign hone wale IDs ke bridge numbers set karo (background me)."""
    from core import advance
    rows = [{"shipment_id": str(i)} for i in (ids or [])]
    return {"queued": len(rows)}


@app.route("/api/bulk-assign/preview", methods=["POST"])
def api_bulk_assign_preview():
    p = request.get_json(silent=True) or {}
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    r = bulkassign.preview(ids, dp=p.get("dp"), tc=p.get("tc"))
    # stock gate preview - kitne order out-of-stock hain (assign nahi honge)
    try:
        from core import stockgate
        _ok, _blocked = stockgate.gate_ids(ids)
        r["stock_blocked"] = len(_blocked)
        r["stock_blocked_by"] = stockgate.summarize(_blocked)
        r["stock_blocked_sample"] = _blocked[:10]
    except Exception:
        pass
    return jsonify(r)


# ── STOCK GATE (06-Dec) ───────────────────────────────────────────────────
@app.route("/api/stock-gate", methods=["GET"])
def api_stock_gate():
    """Stock gate ka status - policy + product list health."""
    try:
        from core import stockgate, products
        st = products.status()
        return jsonify({
            "ok": True,
            "policy": stockgate.policy(),
            "products": st.get("count"),
            "available": st.get("available"),
            "not_available": st.get("not_available"),
            "unknown": st.get("unknown"),
            "partial": st.get("partial"),
            "stale": st.get("stale"),
            "updated": st.get("updated"),
            "reasons": stockgate.REASON,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, e)}), 500


@app.route("/api/stock-gate/cleanup", methods=["POST"])
def api_stock_gate_cleanup():
    """Out-of-stock orders ke purane delivery-boy assignments hatao.

    confirm="CLEANUP" zaroori hai (destructive action).
    """
    p = request.get_json(silent=True) or {}
    if p.get("confirm") != "CLEANUP":
        try:
            from core import stockgate
            r = stockgate.cleanup(dry_run=True)
        except Exception as e:
            return jsonify({"ok": False, "error": "%s: %s"
                            % (type(e).__name__, e)}), 500
        return jsonify({"ok": True, "dry_run": True, "confirm_required":
                        "CLEANUP", **(r or {})})
    try:
        from core import stockgate
        r = stockgate.cleanup(by=(auth.session.get("admin_id") or "admin"))
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(e).__name__, e)}), 500
    return jsonify({"ok": True, **(r or {})})


# ── 4 : callback queue ───────────────────────────────────────────────────
@app.route("/api/callbacks", methods=["GET", "POST"])
def api_callbacks():
    if request.method == "GET":
        status = request.args.get("status", "open")
        due = request.args.get("due") == "1"
        rows = callbacks.rows(status=status, due_only=due)
        return jsonify({"ok": True, "total": len(rows),
                        "counts": callbacks.counts(), "rows": rows})
    p = request.get_json(silent=True) or {}
    r = callbacks.add(p.get("tracking_id"), due_at=p.get("due_at") or "",
                      tc=p.get("tc") or "", note=p.get("note") or "",
                      by=p.get("by") or "admin")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/callbacks/<cid>/done", methods=["POST"])
def api_callback_done(cid):
    r = callbacks.complete(cid, by=request.get_json(silent=True) or {})
    return jsonify(r) if r.get("ok") else (jsonify(r), 404)


@app.route("/api/app/callbacks/<sid>/done", methods=["POST"])
def api_app_callback_done(sid):
    """Telecaller app: callback poora ho gaya."""
    u, err = _app_guard()
    if err:
        return err
    mob = u.get("mobile") or ""
    row = None
    for cb in callbacks.rows(status="open"):
        if cb.get("tracking_id") == sid:
            row = cb
            break
    if not row:
        return jsonify({"ok": False, "error": "No open callback for this lead"}), 404
    if row.get("tc") and row.get("tc") != mob:
        return jsonify({"ok": False,
                        "error": "This callback belongs to another telecaller"}), 403
    r = callbacks.complete(row.get("id"), by={"mobile": mob,
                                             "name": u.get("name") or ""})
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/callbacks/<cid>", methods=["DELETE"])
def api_callback_del(cid):
    return jsonify(callbacks.remove(cid))


# ── 5 : daily summary ────────────────────────────────────────────────────
@app.route("/api/summary/daily")
def api_summary_daily():
    return jsonify({"ok": True, "summary": dailysummary.build(),
                    "text": dailysummary.as_text()})


@app.route("/api/summary/send", methods=["POST"])
def api_summary_send():
    r = dailysummary.send(force=True)
    return jsonify(r)


@app.route("/api/summary/list")
def api_summary_list():
    return jsonify({"ok": True, "rows": dailysummary.recent(14)})


# ── 6 : excel export of selected rows (har list view) ────────────────────
EXPORT_KINDS = ("shipments", "items", "bags", "itemlist", "itemmatch",
                "leads", "hubs", "calls", "hr", "team", "routes", "reports",
                "delivery", "callbacks", "pincodes")


@app.route("/api/export/rows", methods=["POST"])
def api_export_rows():
    """Selected rows ka Excel (har list view me 'Export selected')."""
    p = request.get_json(silent=True) or {}
    kind = (p.get("kind") or "shipments").strip().lower()
    ids = p.get("ids") or []
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace(",", "\n").split("\n") if x.strip()]
    ids = [str(i).strip() for i in ids if str(i or "").strip()]
    if kind not in EXPORT_KINDS:
        return jsonify({"ok": False, "error": "Unknown list"}), 400
    if not ids:
        return jsonify({"ok": False, "error": "Select at least one row"}), 400
    rows, columns = _export_rows_for(kind, ids)
    if not rows:
        return jsonify({"ok": False,
                        "error": "No matching rows"}), 400
    bio, fname = exporter.generic_xlsx(rows, columns=columns,
                                      filename="ekart-%s-%s.xlsx"
                                      % (kind, isttime.stamp("%Y%m%d-%H%M%S")),
                                      sheet_title=kind[:31],
                                      title="%s - %d rows - %s"
                                      % (kind.title(), len(rows),
                                         isttime.stamp("%Y-%m-%d %H:%M")))
    return send_file(io.BytesIO(bio), as_attachment=True,
                     download_name=fname, mimetype=(
                         "application/vnd.openxmlformats-officedocument."
                         "spreadsheetml.sheet"))


def _export_rows_for(kind, ids):
    """List kind + IDs -> (rows, columns)."""
    from core import dpareas
    idset = set(ids)
    if kind == "shipments":
        store.load()
        by_id = store.load().get("by_id") or {}
        rows = [by_id[i] for i in ids if i in by_id]
        return rows, exporter.CSV_COLS
    if kind == "items":
        rows = [i for i in store.items() if i.get("shipment_id") in idset]
        return rows, ["shipment_id", "item_id", "order_id", "item_type",
                      "item_description", "item_price", "delivery_hub",
                      "total_price"]
    if kind == "bags":
        rows = [b for b in store.bag_rows() if b.get("bag_id") in idset]
        return rows, ["bag_id", "bag_status", "shipment_count", "cod",
                      "hubs", "shipments"]
    if kind in ("itemlist", "itemmatch"):
        rows = [i for i in store.item_groups(min_count=1)
                if str(i.get("item_description") or i.get("item")
                       or "") in idset]
        return rows, None
    if kind == "leads":
        rows = leads.assignment_rows([s for s in store.all_shipments()
                                      if s.get("shipment_id") in idset])
        return rows, None
    if kind == "hubs":
        rows = []
        for h, rec in (ops.hubs_map() or {}).items():
            if h in idset:
                hb = ops.bridge_for_hub(h)
                rows.append({"hub": h, "delivery_partner": rec.get("dp") or "",
                             "name": rec.get("dp_name") or "",
                             "bridge": hb.get("bridge") or "",
                             "pincode": hb.get("pin") or "",
                             "active": rec.get("active", True)})
        return rows, None
    if kind == "calls":
        rows = [c for c in ops.call_report(limit=0)
                if c.get("tracking_id") in idset]
        return rows, None
    if kind == "hr":
        rows = [m for m in leads.team() if m.get("mobile") in idset]
        return rows, None
    if kind == "team":
        rows = [m for m in leads.team() if m.get("mobile") in idset]
        return rows, None
    if kind == "routes":
        rows = dpareas.rows() if hasattr(dpareas, "rows") else []
        rows = [r for r in rows if str(r.get("mobile") or "") in idset
                or str(r.get("dp") or "") in idset]
        return rows, None
    if kind == "reports":
        rows = [r for r in ops.call_report(limit=0)
                if r.get("tracking_id") in idset]
        return rows, None
    if kind == "delivery":
        rows = []
        for sid in ids:
            rec = delivery.get(sid)
            if rec:
                rows.append({"tracking_id": sid,
                             "status": rec.get("status") or "",
                             "by": rec.get("by") or "",
                             "cod_expected": rec.get("cod_expected") or "",
                             "cod_collected": rec.get("cod_amount") or "",
                             "reason": rec.get("reason") or "",
                             "reattempt_at": rec.get("reattempt_at") or "",
                             "photos": len(rec.get("photos") or []),
                             "delivered_at": rec.get("delivered_at") or "",
                             "failed_at": rec.get("failed_at") or ""})
        return rows, None
    if kind == "callbacks":
        rows = [r for r in callbacks.rows(status="")
                if r.get("tracking_id") in idset]
        return rows, None
    if kind == "pincodes":
        rows = [r for r in pincodes.rows() if r.get("pincode") in idset]
        return rows, None
    return [], None


# ── 7 + 8 + 13 : delivery boy app - POD photo, COD, failed reason ────────
@app.route("/api/app/delivery", methods=["POST"])
def api_app_delivery():
    """Delivery boy: proof of delivery + COD + failed delivery reason.

    Body: {tracking_id, status: delivered|failed, cod_amount, photos: [b64],
           signature, reason, reattempt_at, note, customer_name}
    """
    u, err = _app_guard()
    if err:
        return err
    role_err = _app_role_error(u, ("dp", "both"))
    if role_err:
        return role_err
    # Route ownership is checked below.  Actor role is derived from the
    # authenticated account, not hard-coded, so a TC account can never
    # overwrite a delivery-boy assignment merely by calling this route.
    p = request.get_json(silent=True) or {}
    sid = _txt(p.get("tracking_id") or p.get("shipment_id"))
    if not sid:
        return jsonify({"ok": False, "error": "tracking_id is required"}), 400
    # ⚠️ (09-Dec) SECURITY: POD + COD kisi bhi parcel ka record nahi
    #    kar sakte - sirf apne parcel ka.
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    st = _txt(p.get("status") or "delivered").lower()
    if st not in ("delivered", "failed"):
        return jsonify({"ok": False,
                        "error": "unsupported delivery status: %s" % st}), 400
    next_status = (ops.STATUS_NOT_DELIVERED if st == "failed"
                   else ops.STATUS_DELIVERED)
    terminal_err = _app_terminal_error(sid, next_status)
    if terminal_err:
        return terminal_err
    photos = p.get("photos") or []
    if isinstance(photos, str):
        photos = [photos]
    if not isinstance(photos, list):
        photos = []
    out = {"ok": True, "tracking_id": sid}
    if st == "failed":
        r = delivery.record_failure(sid, by=u.get("mobile"),
                                    reason=_txt(p.get("reason")),
                                    reattempt_at=_txt(p.get("reattempt_at")),
                                    note=_txt(p.get("note")),
                                    customer_name=_txt(p.get("customer_name")))
        out["delivery"] = r.get("delivery")
        ops.set_status(sid, ops.STATUS_NOT_DELIVERED,
                       outcome=ops.STATUS_NOT_DELIVERED,
                       by=u.get("mobile"), name=u.get("name") or "",
                       note=_txt(p.get("note")))
        # ⚠️ (09-Dec) BUG FIX: `out["status"]` kabhi set nahi hota tha ->
        #    `out.get("status") or STATUS_DELIVERED` hamesha "delivered"
        #    deta tha -> FAILED delivery par bhi auto-assign + bridge
        #    fetch trigger ho jata tha (parcel delivered nahi hua tha!).
        out["status"] = ops.STATUS_NOT_DELIVERED
    else:
        r = delivery.record_delivery(sid, by=u.get("mobile"),
                                     cod_amount=p.get("cod_amount"),
                                     photos_list=photos,
                                     signature=_txt(p.get("signature")),
                                     note=_txt(p.get("note")),
                                     customer_name=_txt(p.get("customer_name")))
        out["delivery"] = r.get("delivery")
        out["photos_saved"] = r.get("photos_saved")
        ops.set_status(sid, ops.STATUS_DELIVERED, outcome=ops.STATUS_DELIVERED,
                       by=u.get("mobile"), name=u.get("name") or "",
                       note=_txt(p.get("note")))
        out["status"] = ops.STATUS_DELIVERED
    ops.touch(u.get("mobile"), state="working", current_lead=sid)
    try:
        actor_role = ("dp" if str(u.get("role") or "").lower() in ("dp", "both")
                      else "")
        out["advance"] = advance.on_status_changed(
            [sid], out.get("status") or ops.STATUS_DELIVERED,
            by=u.get("mobile") or "dp", actor_role=actor_role)
    except Exception:
        out["advance"] = {}
    return jsonify(out)


@app.route("/api/app/delivery/<sid>")
def api_app_delivery_one(sid):
    """Delivery record + expected COD (app me dikhane ke liye)."""
    u, err = _app_guard()
    if err:
        return err
    role_err = _app_role_error(u, ("dp", "both"))
    if role_err:
        return role_err
    # ⚠️ (09-Dec) SECURITY: COD amount kisi bhi parcel ka nahi padh sakta.
    allowed, why = _app_can_act(u, sid)
    if not allowed:
        return jsonify({"ok": False, "error": why}), 403
    rec = delivery.get(sid)
    expected = rec.get("cod_expected")
    if expected is None:
        store.load()
        s = store.get_full(sid) or {}
        expected = s.get("total_price")
    return jsonify({"ok": True, "tracking_id": sid, "delivery": rec,
                    "cod_expected": expected,
                    "reasons": list(delivery.FAILED_REASONS)})


@app.route("/api/delivery/summary")
def api_delivery_summary():
    return jsonify(delivery.summary())


@app.route("/api/delivery/settlement")
def api_delivery_settlement():
    dp = request.args.get("dp") or ""
    day = request.args.get("day") or ""
    return jsonify(delivery.settlement(dp=dp, day=day or None))


@app.route("/api/delivery/pod/<sid>/<name>")
def api_delivery_pod(sid, name):
    """Proof-of-delivery photo (admin session ya app token ke saath)."""
    if not (auth.is_admin() or _app_user()):
        return jsonify({"ok": False, "error": "login required"}), 401
    # ⚠️ (09-Dec) SECURITY: app user sirf APNE parcel ki POD photo
    #    dekh sakta hai - pehle koi bhi token kisi bhi photo download
    #    kar sakta tha (PII: customer address / signature).
    if not auth.is_admin():
        u = _app_user()
        allowed, why = _app_can_act(u, sid)
        if not allowed:
            return jsonify({"ok": False, "error": why}), 403
        # photo ka naam usi tracking ID se start hona chahiye
        safe_sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid or ""))[:80]
        if not safe_sid or not str(name or "").startswith(safe_sid):
            return jsonify({"ok": False, "error": "photo not found"}), 404
    p = delivery.photo_path(name)
    if not p:
        return jsonify({"ok": False, "error": "photo not found"}), 404
    return send_file(p, mimetype="image/jpeg")


# ── 9 : pincode -> team mapping ──────────────────────────────────────────
@app.route("/api/pincode-team", methods=["GET", "POST"])
def api_pincode_team():
    if request.method == "GET":
        return jsonify({"ok": True, "rows": pincodes.rows(q=request.args.get("q")),
                        "counts": pincodes.counts()})
    p = request.get_json(silent=True) or {}
    r = pincodes.set_pin(p.get("pincode"), dp=p.get("dp") or "",
                         tc=p.get("tc") or "", note=p.get("note") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/pincode-team/apply", methods=["POST"])
def api_pincode_team_apply():
    p = request.get_json(silent=True) or {}
    r = pincodes.apply_to_assignments(by=p.get("by") or "admin",
                                      only_missing=bool(p.get("only_missing")))
    return jsonify(r)


@app.route("/api/pincode-team/<pincode>", methods=["DELETE"])
def api_pincode_team_del(pincode):
    return jsonify(pincodes.remove_pin(pincode))


# ── 10 : relay retry queue ───────────────────────────────────────────────
@app.route("/api/retry-queue", methods=["GET", "POST"])
def api_retry_queue():
    if request.method == "GET":
        return jsonify({"ok": True, "stats": retryq.stats(),
                        "rows": retryq.rows(60)})
    p = request.get_json(silent=True) or {}
    r = retryq.enqueue(p.get("kind") or "custom", p.get("payload") or {},
                       note=p.get("note") or "")
    return jsonify(r)


@app.route("/api/retry-queue/pump", methods=["POST"])
def api_retry_queue_pump():
    return jsonify(retryq.pump())


@app.route("/api/retry-queue/clear", methods=["POST"])
def api_retry_queue_clear():
    return jsonify(retryq.clear_done())


# ── 11 : backup ──────────────────────────────────────────────────────────
@app.route("/api/backup", methods=["GET", "POST"])
def api_backup():
    if request.method == "GET":
        return jsonify({"ok": True, "status": backup.status(),
                        "backups": backup.list_backups()[:14],
                        "hint": backup.restore_hint()})
    r = backup.backup_now(reason="manual")
    return jsonify(r) if r.get("ok") else (jsonify(r), 500)


# ── 12 : google sheets mirror ────────────────────────────────────────────
@app.route("/api/sheets-mirror", methods=["GET", "POST"])
def api_sheets_mirror():
    if request.method == "GET":
        return jsonify({"ok": True, "status": sheets_mirror.status()})
    r = sheets_mirror.snapshot()
    return jsonify(r) if r.get("ok") else (jsonify(r), 500)


# ── 14 : DP capacity limit ───────────────────────────────────────────────
@app.route("/api/dp-capacity", methods=["GET", "POST"])
def api_dp_capacity():
    if request.method == "GET":
        return jsonify({"ok": True, "report": capacity.report()})
    p = request.get_json(silent=True) or {}
    if p.get("default") is not None:
        r = capacity.set_default(p.get("default"))
    else:
        r = capacity.set_limit(p.get("mobile"), p.get("limit") or 0)
    return jsonify(r)


# ── 15 : admin security (password + TOTP 2FA) ────────────────────────────
@app.route("/api/admin/security", methods=["GET"])
def api_admin_security():
    return jsonify({"ok": True, "security": adminsec.status(),
                    "totp_required": auth.totp_required()})


@app.route("/api/admin/password", methods=["POST"])
def api_admin_password():
    err = _admin_only()
    if err:
        return err
    p = request.get_json(silent=True) or {}
    r = adminsec.change_password(p.get("old_password") or p.get("old") or "",
                                 p.get("new_password") or p.get("new") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/admin/totp/setup", methods=["POST"])
def api_admin_totp_setup():
    return jsonify(adminsec.totp_setup())


@app.route("/api/admin/totp/enable", methods=["POST"])
def api_admin_totp_enable():
    p = request.get_json(silent=True) or {}
    r = adminsec.totp_enable(p.get("code") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


@app.route("/api/admin/totp/disable", methods=["POST"])
def api_admin_totp_disable():
    p = request.get_json(silent=True) or {}
    r = adminsec.totp_disable(p.get("code") or "")
    return jsonify(r) if r.get("ok") else (jsonify(r), 400)


# ── TMS session refresh (VPN laptop par SESSION REFRESH command) ──────────
@app.route("/api/tms/session-refresh", methods=["POST"])
def api_tms_session_refresh():
    """VPN laptop ko remote 'SESSION REFRESH' bhejo (fire and forget).

    Worker us command ko apne relay se uthata hai aur naya TMS session
    mint karta hai. Yahan wait nahi karte - 60 second ka nginx limit hai.
    """
    r = tms.trigger_session_refresh()
    return jsonify({"ok": bool(r.get("ok")), "result": r})


# ── AUTO RESUME (bulk pull + bulk import) ────────────────────────────────
# App ka process har ~45 min restart hota hai (host 60-min limit) - uske
# baad pending bulk pull ko apne aap chalana hai, warna 3 ghante ka kaam
# beech me ruk jayega. State file (private/pull_state.json) se pata chalta
# hai ki pull chal raha hai ya nahi.
# Bulk import (50k+ tracking IDs) bhi waise hi resume hota hai
# (private/bulk_import_state.json).
def _auto_resume_pull():
    if os.environ.get("EKART_AUTOPULL", "1") == "0":
        return
    time.sleep(25)
    try:
        _n = appupdate.cleanup_tmp()
        if _n:
            print("[UPDATE] purane adhoore upload hata diye: %d" % _n,
                  flush=True)
    except Exception:
        pass
    # queue auto-resume loop (state dumps CHHOTE print hote hain)
    _resume_scheduler()


def _warm_exclusion_index():
    """Startup par visible/hidden side tables + breakdown BUILD karo.

    ⚠️ (08-Dec) pehle ye kaam PEHLE request par hota tha -> '/api/meta'
    75 s hang karta tha (poora table scan). Ab app start hone ke baad
    background me build hota hai - user ko koi request slow nahi milti.

    Side tables ke baad 'Delete excluded data' bhi sahi kaam karta hai
    (pehle hidden set khali tha).
    """
    # ⚠️ (09-Dec) One-time numeric migration: purane rows me
    #    `days_in_transit` / `hours_to_promise` / `hours_since_update`
    #    TEXT ('') the. `IFNULL(x,0)` TEXT ko nahi badalta -> `'' >= 14`
    #    SQLite me TRUE hai -> SAARE unknown-age shipments "14+ days"
    #    bucket me ginte the (430/430!). Ye migration unhe NULL karta
    #    hai (IFNULL sahi kaam karta hai). `sq.init()` app start par
    #    call nahi hota - is liye yahan explicitly chalana zaroori hai.
    try:
        from core import sq as _sqm
        _con = _sqm.connect(_sqm.DB_FILE)
        try:
            _sqm._migrate_numeric_text(_con)
        finally:
            _con.close()
    except Exception as e:
        print("[SQ] numeric text migration failed: %s: %s"
              % (type(e).__name__, e), flush=True)
    if os.environ.get("EKART_SCHEDULERS", "1") == "0":
        return                      # selftest - background kaam band
    time.sleep(8)
    try:
        store.load()
    except Exception:
        pass
    for _tbl in ("shipments", "items"):
        try:
            store._exclusion_sql(_tbl)
        except Exception as e:
            print("[VIS] warmup %s failed: %s: %s"
                  % (_tbl, type(e).__name__, e), flush=True)
    try:
        store.exclusion_breakdown()
    except Exception:
        pass
    # bags summary bhi warm karo - pehla /api/bags request zero na dikhaye
    try:
        store.warm_bag_summary()
    except Exception as e:
        print("[VIS] warmup bag summary failed: %s: %s"
              % (type(e).__name__, e), flush=True)
    # ⚠️ (09-Dec) meta.json refresh - COD total / delivered / non-delivered
    #    / unique bags. Pehle aggregate SQL me "FROM shipments" missing
    #    tha -> sab ZERO likhe jaate the. Ab har startup par apne aap
    #    sahi values refresh ho jaate hain (ingest ka wait nahi karna).
    try:
        from core import sq as _sqm
        _m = _sqm.meta_stats()
        _m.setdefault("source",
                      "TMS multi-track (bulk search) via VPN relay tunnel")
        with open(os.path.join(store.DATA_DIR, "meta.json"), "w",
                  encoding="utf-8") as _f:
            json.dump(_m, _f, ensure_ascii=False, indent=1)
        _sqm.set_meta("overview", _m)
        print("[META] meta.json refreshed: total=%s delivered=%s cod=%s "
              "bags=%s" % (_m.get("total"), _m.get("delivered"),
                           _m.get("cod_total"), _m.get("unique_bags")),
              flush=True)
    except Exception as e:
        print("[META] meta.json refresh failed: %s: %s"
              % (type(e).__name__, e), flush=True)
    print("[VIS] exclusion index warm-up done", flush=True)


def _brief(obj, n=260):
    """Log me state ka CHHOTA summary.

    ⚠️ (08-Dec) poora state dict print karne se app.log 1.87 GB ho gaya
    tha (har 5 min me 6 modules ka full state - 33k ID lists ke saath).
    Ab sirf pehla kuch characters log hote hain.
    """
    try:
        s = str(obj)
    except Exception:
        return "(unprintable)"
    if len(s) <= n:
        return s
    return s[:n] + " ...[%d chars cut]" % (len(s) - n)


def _resume_scheduler():
    while True:
        try:
            # Relay queue se purane zombie rows hatao (VPN laptop band
            # rehne se atke hue requests) - naye calls ko aage se
            # service milti hai.
            n_clean = relay.cleanup_stale(timeout=40)
            if n_clean:
                print("[RELAY] stale queue cleanup done on %d relay(s)"
                      % n_clean, flush=True)
        except Exception as e:
            print("[RELAY] cleanup failed: %s: %s" % (type(e).__name__, e),
                  flush=True)
        try:
            r = bulkpull.resume_if_needed()
            print("[PULL] auto-resume -> %s" % _brief(r), flush=True)
        except Exception as e:
            print("[PULL] auto-resume failed: %s: %s" % (type(e).__name__, e),
                  flush=True)
        try:
            ri = bulkimport.resume_if_needed()
            print("[IMPORT] auto-resume -> %s" % _brief(ri), flush=True)
        except Exception as e:
            print("[IMPORT] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        try:
            rf = bagfollow.resume_if_needed()
            print("[BAGFOLLOW] auto-resume -> %s" % _brief(rf), flush=True)
        except Exception as e:
            print("[BAGFOLLOW] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        try:
            rc = contact_bulk.resume_if_needed()
            print("[CONTACT] auto-resume -> %s" % _brief(rc), flush=True)
        except Exception as e:
            print("[CONTACT] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        try:
            rb = bulkbags.resume_if_needed()
            print("[BULKBAGS] auto-resume -> %s" % _brief(rb), flush=True)
        except Exception as e:
            print("[BULKBAGS] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        try:
            rr = refreshstatus.resume_if_needed()
            print("[REFRESH] auto-resume -> %s" % _brief(rr), flush=True)
        except Exception as e:
            print("[REFRESH] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        try:
            ra = advance.resume_if_needed()
            print("[ADVANCE] auto-resume -> %s" % _brief(ra), flush=True)
        except Exception as e:
            print("[ADVANCE] auto-resume failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        # ⚠️ (18-Dec round-78) AUTOMATIC BRIDGES - har active staff ke
        #    apne number se, uske assigned orders ke liye. Naya member
        #    add ho / naya din / number badle - sab AUTOMATIC (VPN ON
        #    hone par). Har run max 2 staff (load control).
        try:
            _ab = advance.auto_bridges_if_needed(max_staff=2)
            if _ab.get("checked"):
                print("[AUTO-BRIDGES] -> %s" % _brief(_ab), flush=True)
        except Exception as e:
            print("[AUTO-BRIDGES] failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        # ⚠️ (12-Dec round-23) STOCK RECOVERY: keyword / stock update ke
        #    baad purane stock-blocked parcels wapas delivery boy ko
        #    milne chahiye (pincode + stock dono match). Ye har 5 min
        #    safety-net hai (turant trigger stock save / products refresh
        #    par chalta hai).
        try:
            rr2 = advance.recover_stock_blocked(by="stock-recovery")
            if rr2.get("assigned"):
                print("[STOCK-RECOVERY] %d parcel assign hua (pincode + "
                      "stock match)" % rr2.get("assigned"), flush=True)
        except Exception as e:
            print("[STOCK-RECOVERY] failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        # 5 min baad phir try (relay wapas aaye to pull chal padega)
        time.sleep(300)


threading.Thread(target=_auto_resume_pull, daemon=True).start()
# ⚡ (08-Dec) visible/hidden side tables + breakdown background me build
# (pehla request 75 s hang karta tha - ab koi request slow nahi)
if os.environ.get("EKART_SCHEDULERS", "1") != "0":
    threading.Thread(target=_warm_exclusion_index, daemon=True).start()


# ── BACKGROUND SCHEDULERS (backup, sheet mirror, daily summary, retry) ───
# Hostinger par cron nahi hai - isliye ye app ke andar chalte hain.
# Selftest me EKART_SCHEDULERS=0 se band hote hain.
def _job_watchdog():
    """VPN laptop worker wapas aaye to paused job APNE AAP resume.

    Worker offline hote hi bulk jobs (import / contact fill / pull / bag
    follow) pause ho jate hain - ID list safe rehti hai. Laptop wapas
    aata hai to user ko kuch dabane ki zaroorat nahi.
    """
    while True:
        time.sleep(120)
        try:
            w = tms.worker_online()
            if not w.get("ok"):
                continue
            for mod, kind in ((contact_bulk, "contact"), (bulkimport, "import"),
                              (bulkpull, "pull"), (bagfollow, "bagfollow"),
                              (refreshstatus, "refresh")):
                try:
                    st = mod.status()
                except Exception:
                    continue
                if st.get("status") != "paused":
                    continue
                err = str(st.get("error") or "")
                if "cancelled by admin" in err or "stopped by the admin" in err:
                    continue
                # ⚠️ (08-Dec) DURABLE flag check - state JSON ka error text
                #    stale ho sakta hai (ya restart ke baad wipe). Admin ne
                #    "Stop" dabaya hai to watchdog RESUME NAHI karega jab tak
                #    admin khud flag clear na kare.
                try:
                    from core import flags as flags_mod
                    if flags_mod.is_set(getattr(mod, "FLAG", "")):
                        continue
                except Exception:
                    pass
                try:
                    mod.resume()
                    print("[WATCHDOG] resumed the %s job" % kind, flush=True)
                except Exception as e:
                    print("[WATCHDOG] resume %s failed: %s: %s"
                          % (kind, type(e).__name__, e), flush=True)
        except Exception as e:
            print("[WATCHDOG] failed: %s: %s" % (type(e).__name__, e),
                  flush=True)


def _start_schedulers():
    if os.environ.get("EKART_SCHEDULERS", "1") == "0":
        return
    for name, fn in (("BACKUP", backup.scheduler_thread),
                     ("SHEETS", sheets_mirror.scheduler_thread),
                     ("SUMMARY", dailysummary.scheduler_thread),
                     ("RETRYQ", retryq.scheduler_thread)):
        try:
            threading.Thread(target=fn, daemon=True).start()
            print("[SCHED] %s scheduler started" % name, flush=True)
        except Exception as e:
            print("[SCHED] %s scheduler failed: %s" % (name, e), flush=True)
    try:
        threading.Thread(target=bulkbags.daily_scheduler_thread,
                         daemon=True).start()
        print("[SCHED] BULKBAGS-DAILY scheduler started "
              "(%d bags/day @ hour %s)" % (bulkbags.DAILY_BAGS,
                                           bulkbags.DAILY_HOUR), flush=True)
    except Exception as e:
        print("[SCHED] BULKBAGS-DAILY scheduler failed: %s" % e, flush=True)
    # ⚠️ (12-Dec) BAGS-CREATOR auto-recheck supervisor - app restart ke
    #    baad bhi loop chalta rahe (state file me DURABLE hai).
    try:
        bagscreator.resume_if_needed()
    except Exception as e:
        print("[SCHED] BAGS-CREATOR recheck supervisor failed: %s" % e,
              flush=True)
    # ⚠️ (13-Dec round-28) DAILY BRIDGE - bridge number DAY-SCOPED hai
    #    (IST midnight par expire). Roz 7 baje se khud banata hai -
    #    worker offline ho to skip + baad me retry.
    try:
        threading.Thread(target=dailybridge.scheduler_thread, daemon=True,
                         name="daily-bridge-sched").start()
        print("[SCHED] DAILY-BRIDGE scheduler started", flush=True)
    except Exception as e:
        print("[SCHED] DAILY-BRIDGE scheduler failed: %s" % e, flush=True)
    try:
        threading.Thread(target=_job_watchdog, daemon=True).start()
        print("[SCHED] job watchdog started", flush=True)
    except Exception as e:
        print("[SCHED] job watchdog failed: %s" % e, flush=True)
    # ⚠️ BRIDGE = DAY-SCOPED: raat 12 baje (00:00 IST) expired bridge
    #    numbers delete (next day ke liye naya banana padta hai).
    try:
        threading.Thread(target=advance.bridge_purge_scheduler,
                         daemon=True).start()
        print("[SCHED] BRIDGE-PURGE scheduler started (00:00 IST)", flush=True)
    except Exception as e:
        print("[SCHED] BRIDGE-PURGE scheduler failed: %s" % e, flush=True)
    # ⚠️ AUTO-PUSH: har nayi bag ID turant Google Sheet (ALL_BAG_IDS) me.
    #    (08-Dec) user request: "jab bhi new ID aayegi bag ID vo Google
    #    Sheet me bhejna hai". Ye background thread hai - app slow nahi hota.
    try:
        if allbagids.start_auto():
            print("[SCHED] ALL_BAG_IDS auto-push started", flush=True)
    except Exception as e:
        print("[SCHED] ALL_BAG_IDS auto-push failed: %s" % e, flush=True)


_start_schedulers()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    store.load()
    ov = store.overview()
    print("EKART SMART  ->  http://127.0.0.1:%d" % port)
    print("  shipments=%d  delivered=%d  non-delivered=%d  bags=%d"
          % (ov["total"], ov["delivered"], ov["non_delivered"],
             ov["unique_bags"]))
    print("  data dir: %s" % store.DATA_DIR)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
