"""DATA PURGE - tracking-ID prefix ke hisaab se data DELETE karna.

Prefix exclusion sirf **hide** karta hai (data disk pe rehta hai). Ye
module **delete** karta hai - admin ke confirm karne par:

    data/shipments.json          shipment rows
    data/items.json              item rows
    data/bags.json               bag ke andar se shipment IDs
    data/meta.json               counts recalculate
    private/detail_pii.json      customer contact (PII)
    private/bridge.json          bridge numbers
    private/lead_status.json     lead statuses
    private/calls.json           call log
    private/assignments.json     delivery boy / telecaller assignment

Safety:
  * prefix kam se kam 2 character ka hona chahiye
  * caller ko wo prefix exactly type karna padta hai (confirm field)
  * delete hue tracking IDs ek PRIVATE backup file me likh diye jate hain
    (private/purged_<timestamp>.txt) - wapas import kar sakte ho
"""
import json
import os
import shutil
import threading
import time

try:
    from core import ingest, leads, ops, paths, sq, store
    from core import isttime
except ImportError:                     # direct module import
    from . import ingest, leads, ops, paths, sq, store  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
DATA_DIR = paths.DATA_DIR

_lock = threading.Lock()

MIN_PREFIX = 2


# ── helpers ──────────────────────────────────────────────────────────────
def _stamp():
    return isttime.stamp()


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data, compact=False):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # unique tmp file (do writers ek hi ".tmp" par likhte to corrupt hota)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                if compact:
                    json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                else:
                    json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        return True
    except Exception:
        return False


def normalise_prefix(raw):
    """Prefix / 4th-char rule ko clean form me lao.

    Accepts:
      "FMPC"                -> exact prefix
      "FMPC, FMPP"          -> multiple prefixes
      "pos4=P"              -> 4th character rule
    """
    prefixes = []
    pos4 = []
    if raw is None:
        return prefixes, pos4
    text = str(raw)
    for part in text.replace(";", ",").replace("\n", ",").split(","):
        t = part.strip().upper()
        if not t:
            continue
        if t.startswith("POS4=") or t.startswith("4TH="):
            ch = t.split("=", 1)[1].strip()[:1]
            if ch and ch not in pos4:
                pos4.append(ch)
            continue
        if t.startswith("POS4") and len(t) > 4:
            ch = t[4:].strip()[:1]
            if ch and ch not in pos4:
                pos4.append(ch)
            continue
        if t not in prefixes:
            prefixes.append(t)
    return prefixes, pos4


def _matcher(prefixes, pos4):
    """(fn) - tracking ID match karta hai ya nahi."""
    def m(sid):
        s = str(sid or "").strip().upper()
        if not s:
            return False
        for p in prefixes:
            if p and s.startswith(p):
                return True
        for ch in pos4:
            if ch and len(s) >= 4 and s[3] == ch:
                return True
        return False
    return m


def _match_ids(prefixes, pos4, ids):
    m = _matcher(prefixes, pos4)
    return [i for i in ids if m(i)]


# ── preview ──────────────────────────────────────────────────────────────
def preview(prefix=None, pos4=None):
    """Kitna data delete hoga - counts (kuch delete nahi hota)."""
    prefixes, p4 = normalise_prefix(prefix)
    if pos4:
        for ch in str(pos4).replace(",", " ").split():
            c = ch.strip().upper()[:1]
            if c and c not in p4:
                p4.append(c)
    if not prefixes and not p4:
        return {"ok": False, "error": "Enter a prefix or a 4th-character rule"}
    m = _matcher(prefixes, p4)

    store.load()
    st = store.load()
    ship_ids = [sid for sid in sq.shipment_ids() if m(sid)]
    item_ids = [i for i in sq.item_shipment_ids() if m(i)]
    detail = [k for k in sq.detail_ids() if m(k)]
    bags_hit = 0
    bag_links = 0
    bags = st["bags"] or []
    for b in bags:
        sids = b.get("shipment_ids") or []
        hit = [x for x in sids if m(x)]
        if hit:
            bags_hit += 1
            bag_links += len(hit)
    try:
        assignments = leads.assignments()
    except Exception:
        assignments = {}
    assign_hit = [k for k in assignments if m(k)]
    try:
        statuses = ops.status_map()
    except Exception:
        statuses = {}
    status_hit = [k for k in statuses if m(k)]
    try:
        calls = ops.calls_map()
    except Exception:
        calls = {}
    call_hit = [k for k in calls if m(k)]
    call_rows = sum(len(v) for k, v in calls.items() if m(k))
    try:
        bridges = ingest.read_bridge(store.DATA_DIR)
    except Exception:
        bridges = {}
    bridge_hit = [k for k in bridges if m(k)]

    total_ship = sq.shipment_count()
    return {
        "ok": True,
        "prefixes": prefixes,
        "pos4": p4,
        "shipments": len(ship_ids),
        "shipments_total": total_ship,
        "shipments_remaining": max(0, total_ship - len(ship_ids)),
        "items": len(item_ids),
        "detail_pii": len(detail),
        "bags": bags_hit,
        "bag_links": bag_links,
        "assignments": len(assign_hit),
        "lead_status": len(status_hit),
        "calls": call_rows,
        "bridge": len(bridge_hit),
        "total_records": (len(ship_ids) + len(item_ids) + len(detail)
                          + len(assign_hit) + len(status_hit) + call_rows
                          + len(bridge_hit) + bag_links),
        "sample": sorted(ship_ids[:12]),
    }


# ── purge ────────────────────────────────────────────────────────────────
def purge(prefix=None, pos4=None, confirm="", backup=True):
    """Prefix ke hisaab se data DELETE karo.

    `confirm` me user ko wo prefix EXACTLY type karna hoga (safety).
    """
    prefixes, p4 = normalise_prefix(prefix)
    if pos4:
        for ch in str(pos4).replace(",", " ").split():
            c = ch.strip().upper()[:1]
            if c and c not in p4:
                p4.append(c)
    if not prefixes and not p4:
        return {"ok": False, "error": "Enter a prefix or a 4th-character rule"}
    if any(len(p) < MIN_PREFIX for p in prefixes):
        return {"ok": False,
                "error": "Prefix must be at least %d characters"
                         % MIN_PREFIX}
    want = str(confirm or "").strip().upper()
    expect = ",".join(prefixes) if prefixes else "POS4=" + ",".join(p4)
    if want != expect:
        return {"ok": False,
                "error": "Type %s exactly to confirm the delete" % expect}

    with _lock:
        m = _matcher(prefixes, p4)
        out = {"ok": True, "prefixes": prefixes, "pos4": p4,
               "deleted": {}, "backup": ""}

        # 1) shipments + items (SQLite se delete)
        rows = [sid for sid in sq.shipment_ids() if m(sid)]
        gone_ship = 0
        gone_items = 0
        if rows:
            r = sq.delete_shipment_ids(rows)
            gone_ship = r.get("shipments", 0)
            gone_items = r.get("items", 0)
        try:
            from core import store as _store
            _store.clear_cache()
        except Exception:
            pass

        # 2) bags - shipment IDs hatao, khaali bag hatao
        bp = os.path.join(DATA_DIR, "bags.json")
        bag_doc = _read(bp, {}) or {}
        bags = list(bag_doc.get("bags") or [])
        keep_bags = []
        gone_links = 0
        gone_bags = 0
        for b in bags:
            sids = list(b.get("shipment_ids") or [])
            keep_sids = [x for x in sids if not m(x)]
            gone_links += len(sids) - len(keep_sids)
            if len(keep_sids) == len(sids):
                keep_bags.append(b)
                continue
            if not keep_sids:
                gone_bags += 1
                continue
            b["shipment_ids"] = keep_sids
            b["shipment_count"] = len(keep_sids)
            keep_bags.append(b)
        if gone_links:
            index = {}
            for b in keep_bags:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            bag_doc["bags"] = keep_bags
            bag_doc["index"] = index
            bag_doc["count"] = len(keep_bags)
            bag_doc["unique_shipments"] = len(index)
            bag_doc["generated"] = _stamp()
            _write_json(bp, bag_doc, compact=True)

        # 3) private files
        gone_detail = 0
        det_ids = [k for k in sq.detail_ids() if m(k)]
        if det_ids:
            gone_detail = sq.delete_detail_ids(det_ids)
        # legacy JSON PII file (pehle ka format) - wahi saaf karo
        try:
            gone_detail += _purge_map(
                os.path.join(PRIVATE_DIR, "detail_pii.json"), "detail", m)
        except Exception:
            pass
        gone_bridge = _purge_map(os.path.join(PRIVATE_DIR, "bridge.json"),
                                 "bridge", m)
        gone_status = _purge_map(os.path.join(PRIVATE_DIR, "lead_status.json"),
                                 "status", m)
        gone_assign = _purge_map(os.path.join(PRIVATE_DIR, "assignments.json"),
                                  "assignments", m)
        gone_calls, gone_call_rows = _purge_calls(
            os.path.join(PRIVATE_DIR, "calls.json"), m)

        # 4) meta recalculate (SQLite se)
        meta = sq.meta_stats()
        meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
        _write_json(os.path.join(DATA_DIR, "meta.json"), meta)

        # 5) backup of deleted IDs
        deleted_ids = list(rows)
        if backup and deleted_ids:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(x for x in deleted_ids if x)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""

        out["deleted"] = {
            "shipments": gone_ship,
            "items": gone_items,
            "bags": gone_bags,
            "bag_links": gone_links,
            "detail_pii": gone_detail,
            "bridge": gone_bridge,
            "lead_status": gone_status,
            "assignments": gone_assign,
            "calls": gone_call_rows,
        }
        out["remaining_shipments"] = sq.shipment_count()

        # 6) in-memory store refresh
        try:
            store.reload()
        except Exception:
            pass
        return out


def _purge_map(path, key, m):
    """{key: {id: rec}} shape wali private file se matching IDs hatao."""
    doc = _read(path, {})
    if not isinstance(doc, dict):
        return 0
    data = doc.get(key)
    if not isinstance(data, dict):
        return 0
    gone = [k for k in data if m(k)]
    if not gone:
        return 0
    for k in gone:
        data.pop(k, None)
    doc[key] = data
    doc["count"] = len(data)
    doc["updated"] = _stamp()
    _write_json(path, doc)
    return len(gone)


def _purge_calls(path, m):
    """calls.json: {calls: {id: [call,...]}} - matching IDs hatao."""
    doc = _read(path, {})
    if not isinstance(doc, dict):
        return 0, 0
    data = doc.get("calls")
    if not isinstance(data, dict):
        return 0, 0
    gone = [k for k in data if m(k)]
    rows = sum(len(data.get(k) or []) for k in gone)
    if not gone:
        return 0, 0
    for k in gone:
        data.pop(k, None)
    doc["calls"] = data
    doc["count"] = sum(len(v) for v in data.values())
    doc["updated"] = _stamp()
    _write_json(path, doc)
    return len(gone), rows


# ── BAG DELETE (bag record + uske shipment links) ───────────────────────
def preview_bags(ids):
    """Ye kya kya delete hoga - counts (kuch delete nahi hota)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No bags selected"}
    want = set(ids)
    store.load()
    st = store.load()
    bags = st["bags"] or []
    hit = [b for b in bags if b.get("bag_tracking_id") in want]
    links = sum(len(b.get("shipment_ids") or []) for b in hit)
    return {
        "ok": True, "requested": len(ids),
        "bags": len(hit), "bags_total": len(bags),
        "bag_links": links,
        "total_records": len(hit) + links,
        "sample": sorted(b.get("bag_tracking_id") for b in hit[:12]),
    }


def purge_bags(ids, confirm=False, backup=True):
    """Ye EXACT bags delete karo (bag record + shipment links)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No bags selected"}
    if not confirm or str(confirm).strip().upper() != "DELETE":
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d bag(s)"
                         % len(ids)}
    want = set(ids)
    with _lock:
        bp = os.path.join(DATA_DIR, "bags.json")
        doc = _read(bp, {}) or {}
        bags = list(doc.get("bags") or [])
        keep = [b for b in bags if b.get("bag_tracking_id") not in want]
        gone = len(bags) - len(keep)
        links = sum(len(b.get("shipment_ids") or [])
                    for b in bags if b.get("bag_tracking_id") in want)
        if gone:
            index = {}
            for b in keep:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            doc["bags"] = keep
            doc["index"] = index
            doc["count"] = len(keep)
            doc["unique_shipments"] = len(index)
            doc["generated"] = _stamp()
            _write_json(bp, doc, compact=True)
        out = {"ok": True, "deleted": {"bags": gone, "bag_links": links},
               "remaining_bags": len(keep), "backup": ""}
        if backup and gone:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_bags_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(
                        b.get("bag_tracking_id") for b in bags
                        if b.get("bag_tracking_id") in want)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""
        try:
            store.reload()
        except Exception:
            pass
        return out


# ── HIDDEN (EXCLUDED) DATA DELETE (08-Dec) ───────────────────────────────
# Exclusions menu me jo data HIDDEN hai (prefix / 4th-char / status / RTO
# rule se) usko ab DELETE bhi kar sakte ho - permanently.
#
#   preview_hidden()   -> kitna data delete hoga (counts)
#   purge_hidden(...)  -> actual delete (confirm = "DELETE")
#
# Bade delete background thread me chalti hai (2-3 lakh rows hote hain
# to request timeout ho jata hai) - status `job_status()` se dekho.
_JOB = {"state": "idle", "started": "", "finished": "", "deleted": {},
        "error": "", "ids": 0, "running": False}


def hidden_ids():
    """Current exclusion rules se HIDDEN tracking IDs.

    ⚠️ (08-Dec) BUG FIX - bahut important:
       Pehle ye function `_legacy_exclusion_sql()` ki where-clause use
       karta tha - wo clause "VISIBLE rakhne wali" hai
       (`UPPER(shipment_id) NOT LIKE ?`). Isliye ye VISIBLE IDs return
       karta tha aur "Delete excluded data" GALAT data mita deta tha
       (user ne 5 baar try kiya -> 3 lakh+ VISIBLE shipments delete ho
       gaye - backup se recover kiya gaya).

       Ab HIDDEN-ID side table (`hid_ship`) se padhte hain - jo visible
       ka EXACT complement hai. Orphan items (jinke shipment row nahi)
       bhi cover hote hain.
    """
    from core import store as _store
    if not _store.has_exclusion():
        return []
    # side tables fresh karo (rule change par rebuild ho jata hai)
    try:
        _store._exclusion_sql("shipments")
        _store._exclusion_sql("items")
    except Exception:
        pass
    ids = set()
    try:
        for sid in sq.hidden_shipment_ids():
            if sid:
                ids.add(sid)
    except Exception:
        pass
    # orphan items - jinke shipment row hi nahi hai (unka shipment_id
    # `shipments` table me nahi hai) -> unka data bhi saaf karna hai
    try:
        conn = sq.connect(sq.DB_FILE)
        # ⚠️ (09-Dec) BUG FIX: `NOT IN (subquery)` NULL-unsafe hai -
        #    `shipments` me ek bhi NULL shipment_id ho to poora query
        #    NULL return karta hai (koi row nahi) -> orphan hidden items
        #    KABHI clean nahi hote. `NOT EXISTS` NULL-safe hai.
        for r in conn.execute(
                "SELECT DISTINCT i.shipment_id FROM hid_item h "
                "JOIN items i ON i.item_key = h.item_key "
                "WHERE i.shipment_id != '' AND NOT EXISTS "
                "(SELECT 1 FROM shipments s WHERE s.shipment_id = "
                "i.shipment_id)"):
            if r[0]:
                ids.add(r[0])
    except Exception:
        pass
    return sorted(ids)


def hidden_item_keys():
    """HIDDEN item keys (item-level rules se)."""
    try:
        return sq.hidden_item_keys()
    except Exception:
        return []


def visible_overlap(ids):
    """Ye IDs me se kitne abhi VISIBLE hain? (delete se PEHLE ka safety
    check - 08-Dec ka bada bug isse rokega).

    Returns (count, sample, error).

    ⚠️ (09-Dec) BUG FIX - FAIL-OPEN se FAIL-CLOSED:
       Pehle ye `vis_ship` SIDE TABLE par depend karta tha. Agar wo table
       missing thi / query fail ho rahi thi, to `except: continue` se
       count = 0 return ho jata tha -> safety guard KHUL gaya ->
       VISIBLE data delete ho sakta tha. Ye EXACTLY 08-Dec ke bade
       data-loss ka scenario hai (guard ke "check karne" ka kaam hi
       nahi kar paane ki wajah se delete chalu ho gaya).

       Ab har ID ka visibility ROW-LEVEL se pakda jata hai
       (`rules.shipment_visible`) - ye:
         * side table par depend NAHI karta (stale table se safe)
         * ground truth hai (SQL `legacy_where` se EXACT match - test:
           tools/_test_rules_sql_consistency.py)
         * error aaye to FAIL-CLOSED (visible maana jata hai)
       Query fail ya DB na mile to `error` return hota hai - caller
       DELETE ABORT kar deta hai.
    """
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return 0, [], ""
    try:
        from core import rules as rules_mod
    except Exception:
        rules_mod = None
    try:
        conn = sq.connect(sq.DB_FILE)
    except Exception as e:
        return 0, [], "database not reachable: %s" % e
    n = 0
    sample = []
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        qs = ",".join("?" for _ in part)
        try:
            rows = conn.execute(
                "SELECT shipment_id, status, delivery_hub, current_hub "
                "FROM shipments WHERE shipment_id IN (%s)" % qs, part).fetchall()
        except Exception as e:
            return 0, [], "visible check failed: %s: %s" % (
                type(e).__name__, e)
        for r in rows:
            row = {"shipment_id": r[0], "status": r[1],
                   "delivery_hub": r[2], "current_hub": r[3]}
            vis = True                      # fail-closed default
            if rules_mod is not None:
                try:
                    vis = bool(rules_mod.shipment_visible(row))
                except Exception:
                    vis = True
            if vis:
                n += 1
                if len(sample) < 8:
                    sample.append(r[0])
    return n, sample, ""


def preview_hidden():
    """Exclusion rules se hidden data ka preview (kuch delete nahi hota)."""
    ids = hidden_ids()
    if not ids:
        return {"ok": False,
                "error": "Nothing is excluded right now (no hidden data)"}
    r = preview_ids(ids)
    if r.get("ok"):
        r["mode"] = "hidden"
        r["rules"] = {
            "prefixes": store.excluded_prefixes(),
            "pos4": store.excluded_pos4(),
            "statuses": store.excluded_statuses(),
            "exclude_rto": store.exclude_rto()}
        try:
            r["hidden_items"] = sq.hid_count("items")
        except Exception:
            r["hidden_items"] = 0
    return r


def job_status():
    """Last hidden-delete job ka status."""
    return dict(_JOB)


def _run_hidden_job(ids):
    try:
        r = purge_ids(ids, confirm="DELETE", backup=True, guard_visible=True,
                      drop_hidden_items=True)
        _JOB.update({"state": "done" if r.get("ok") else "failed",
                     "finished": _stamp(), "deleted": r.get("deleted") or {},
                     "error": r.get("error") or "", "ids": len(ids)})
    except Exception as e:
        _JOB.update({"state": "failed", "finished": _stamp(),
                     "error": "%s: %s" % (type(e).__name__, e)})
    finally:
        _JOB["running"] = False


def purge_hidden(confirm=False, backup=True, background=None):
    """Hidden (excluded) data sab DELETE karo - confirm='DELETE'.

    Chhota delete (5,000 se kam IDs) turant ho jata hai; bada delete
    background thread me chalta hai (status: job_status()).
    """
    ids = hidden_ids()
    if not ids:
        return {"ok": False,
                "error": "Nothing is excluded right now (no hidden data)"}
    if str(confirm or "").strip().upper() != "DELETE":
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d hidden "
                         "tracking ID(s)" % len(ids)}
    if _JOB.get("running"):
        return {"ok": False, "error": "A delete job is already running",
                "job": job_status()}
    # ⚠️ SAFETY (08-Dec): ye set RULES se aaya hai - agar galti se koi
    # VISIBLE ID isme aa gaya to delete mat karo. Isi check ne aaj ka
    # bada data-loss rok diya hai.
    vis_n, vis_sample, vis_err = visible_overlap(ids)
    if vis_err:
        return {"ok": False,
                "error": "Safety stop: could not verify that the excluded "
                         "tracking IDs are really hidden (%s). Nothing was "
                         "deleted - retry in a moment." % vis_err}
    if vis_n:
        return {"ok": False,
                "error": "Safety stop: %d of the %d excluded tracking IDs are "
                         "actually VISIBLE - nothing was deleted. The "
                         "exclusion index needs a refresh (Retry)."
                         % (vis_n, len(ids)),
                "visible_overlap": vis_n, "sample": vis_sample[:8]}
    if background is None:
        background = len(ids) > 5000
    if not background:
        _JOB.update({"state": "running", "started": _stamp(), "finished": "",
                     "deleted": {}, "error": "", "ids": len(ids),
                     "running": True})
        try:
            r = purge_ids(ids, confirm="DELETE", backup=backup,
                          guard_visible=True, drop_hidden_items=True)
        finally:
            _JOB["running"] = False
        _JOB.update({"state": "done" if r.get("ok") else "failed",
                     "finished": _stamp(), "deleted": r.get("deleted") or {},
                     "error": r.get("error") or ""})
        return r
    _JOB.update({"state": "running", "started": _stamp(), "finished": "",
                 "deleted": {}, "error": "", "ids": len(ids), "running": True})
    t = threading.Thread(target=_run_hidden_job, args=(ids,), daemon=True)
    t.start()
    return {"ok": True, "started": True, "ids": len(ids),
            "hint": "Delete chal raha hai - status /api/exclusions/purge/status",
            "job": job_status()}


def _purge_hidden_item_rows():
    """HIDDEN item rows delete karo (jinke shipment VISIBLE hai).

    ⚠️ (08-Dec) shipment-level hidden shipments to `purge_ids()` me
    already delete ho jaate hain (unke saare items bhi). Ye function
    sirf BAAKI hidden items hatata hai - taaki VISIBLE shipment ka
    data delete na ho.
    """
    try:
        keys = hidden_item_keys()
    except Exception:
        return 0
    if not keys:
        return 0
    try:
        return sq.delete_item_keys(keys)
    except Exception:
        return 0


# ── DELETE ALL (one-click: ALL bag IDs / ALL shipments) - 12-Dec ─────────
# User rule: "Exclusions page par ek button chaiye - one click all bags
# delete ho jaye, aur alag ek button se one click all shipments delete
# ho jaye."
#
#   kind="bags"       -> SAARE bag IDs (bag master list + links) delete.
#                        Shipment data (All Shipments) CHHUNA nahi jata.
#   kind="shipments"  -> SAARE shipments delete (rows, items, PII,
#                        assignments, lead status, call log, bridge
#                        numbers). Bag records bachte hain par unke
#                        shipment links khaali ho jate hain.
#
# Safety:
#   * confirm field me "DELETE" exactly chahiye (UI confirm dialog bhi)
#   * delete hue IDs ek PRIVATE backup file me likh diye jate hain
#   * background thread me chalta hai (status: all_job_status())
_ALL_JOB = {"state": "idle", "started": "", "finished": "", "deleted": {},
            "error": "", "kind": "", "running": False, "backup": "",
            "stopped_jobs": [], "legacy_json_cleared": {}}


def all_job_status():
    """Last "delete all" job ka status."""
    return dict(_ALL_JOB)


def _bag_stats():
    """(bag_count, link_count) - bag master list se."""
    try:
        store.load()
        st = store.load()
        bags = st["bags"] or []
        links = sum(len(b.get("shipment_ids") or []) for b in bags)
        return len(bags), links
    except Exception:
        return 0, 0


def preview_all(kind="bags"):
    """Kitna delete hoga - sirf counts (kuch delete nahi hota)."""
    kind = str(kind or "").strip().lower()
    if kind in ("bags", "bag", "all-bags", "all_bags"):
        kind = "bags"
    elif kind in ("shipments", "shipment", "all-shipments", "all_shipments"):
        kind = "shipments"
    else:
        return {"ok": False, "error": "Unknown kind (bags / shipments)"}
    bags, links = _bag_stats()
    out = {"ok": True, "kind": kind}
    if kind == "bags":
        out.update({"bags": bags, "bag_links": links,
                    "shipments": sq.shipment_count(),
                    "items": sq.item_count(),
                    "note": "All Shipments data safe rahega - sirf bag IDs "
                            "(Bags list + All Bag IDs sheet mirror ke "
                            "web-side records) delete honge."})
    else:
        try:
            detail = sq.detail_count()
        except Exception:
            detail = 0
        out.update({"shipments": sq.shipment_count(),
                    "items": sq.item_count(),
                    "detail_pii": detail,
                    "bags": bags, "bag_links": links,
                    "note": "All Shipments + items + customer details + "
                            "assignments + status + call log + bridge "
                            "numbers delete honge. Bags records bache rahenge "
                            "(shipment links khaali ho jayenge)."})
    out["total_records"] = (out.get("shipments") or 0) + \
        (out.get("items") or 0) + (out.get("detail_pii") or 0) + \
        (out.get("bags") or 0) + (out.get("bag_links") or 0)
    return out


def _write_backup(name, ids):
    """Deleted IDs ka private backup (wapas import karne ke liye)."""
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(PRIVATE_DIR, "%s_%s.txt" % (name, ts))
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(str(x) for x in ids if x))
        return path
    except Exception:
        return ""


def _stop_data_jobs():
    """Wipe se pehle background data-fetch jobs ROK do.

    ⚠️ Agar bulk search chalu rahe to wo turant wapas data bhar deta hai
    (shipments / bags) - wipe "kaam nahi kar raha" lagta hai. Is liye ye
    jobs cancel karte hain (admin ko baad me Resume dabana padega).
    """
    stopped = []
    for mod_name in ("bulkbags", "bulkimport", "bulkpull", "bagfollow",
                     "contact_bulk", "refreshstatus"):
        try:
            mod = __import__("core.%s" % mod_name, fromlist=[mod_name])
        except Exception:
            try:
                mod = __import__("core.%s" % mod_name, fromlist=[mod_name],
                                 level=1)
            except Exception:
                continue
        try:
            st = mod.status() if hasattr(mod, "status") else {}
            if isinstance(st, dict) and st.get("running"):
                mod.cancel()
                stopped.append(mod_name)
        except Exception:
            continue
    return stopped


def _purge_all_bags_run(backup=True):
    """SAARE bag IDs delete (bag records + shipment links + Google Sheet).
    
    ⚠️ USER RULE: jo bag IDs sheet se delete hui hain, wo wapas nahi aa
    sakti - unhe deleted_from_sheet.txt me track kiya jata hai.
    """
    out = {"ok": True, "deleted": {}, "backup": ""}
    with _lock:
        bp = os.path.join(DATA_DIR, "bags.json")
        doc = _read(bp, {}) or {}
        bags = list(doc.get("bags") or [])
        ids = [b.get("bag_tracking_id") for b in bags]
        links = sum(len(b.get("shipment_ids") or []) for b in bags)
        
        # ── STEP 1: deleted_from_sheet.txt mein save karo (wapas na aane ke liye)
        try:
            with open(DELETED_FROM_SHEET_FILE, "a", encoding="utf-8") as f:
                for bid in ids:
                    if bid:
                        f.write(bid + "\n")
        except Exception as e:
            print("[ALL_BAG_IDS] deleted_from_sheet write fail: %s" % e, flush=True)
        
        # ── STEP 2: bags.json khali karo
        doc = {"bags": [], "index": {}, "count": 0, "unique_shipments": 0,
               "generated": _stamp()}
        _write_json(bp, doc, compact=True)
        out["deleted"] = {"bags": len(bags), "bag_links": links}
        out["remaining_bags"] = 0
        out["remaining_shipments"] = sq.shipment_count()
    try:
        store.reload()
    except Exception:
        pass
    try:
        store.clear_cache()
    except Exception:
        pass
    
    # ── STEP 3: Google Sheet "all_bag_ids" tab se delete karo
    try:
        from core import leads
        sh = leads._sheet(timeout=120)
        ws = sh.worksheet("all_bag_ids")
        # Sheet ka content read karo
        vals = ws.get("A:A")
        rows_to_delete = []
        for i, row in enumerate(vals or []):
            if not row:
                continue
            bid = str(row[0] or "").strip().upper()
            if bid and bid != HEADER:
                rows_to_delete.append(i + 1)  # row number (1-based)
        if rows_to_delete:
            # Pehle se sort karo descending taaki delete karne par index shift na ho
            rows_to_delete.sort(reverse=True)
            for row_num in rows_to_delete:
                try:
                    ws.delete_rows(row_num)
                except Exception:
                    pass
    except Exception as e:
        print("[ALL_BAG_IDS] sheet delete failed: %s: %s"
              % (type(e).__name__, str(e)[:140]), flush=True)
    
    return out


def _clear_legacy_json(name, key):
    """Legacy `data/<name>.json` khaali karo (backup private me).

    ⚠️ (12-Dec) Ye ZAROORI hai: `store._ensure_migrated()` -> 
       `sq.migrate_from_json()` tabhi legacy JSON re-import karta hai
       jab SQLite me 0 shipments ho. Wipe ke baad SQLite khaali hota
       hai -> server RESTART par purana data wapas aa jaata tha!
       Is liye legacy JSON ko hata kar private backup me rakh dete
       hain aur original file ko empty doc bana dete hain.
    """
    src = os.path.join(DATA_DIR, name)
    res = {"file": src, "backup": "", "cleared": False}
    if not os.path.exists(src):
        return res
    ts = time.strftime("%Y%m%d_%H%M%S")
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        bak = os.path.join(PRIVATE_DIR, "legacy_%s_%s.json" %
                           (os.path.splitext(name)[0], ts))
        shutil.copy2(src, bak)
        res["backup"] = bak
    except Exception:
        pass
    try:
        _write_json(src, {key: [], "count": 0, "updated": _stamp()})
        res["cleared"] = True
    except Exception:
        pass
    return res


def _purge_all_shipments_run(backup=True):
    """SAARE shipments delete (rows, items, PII, maps, bag links)."""
    out = {"ok": True, "deleted": {}, "backup": ""}
    with _lock:
        # 1) backup list
        if backup:
            try:
                ids = sq.shipment_ids()
            except Exception:
                ids = []
            if ids:
                out["backup"] = _write_backup("purged_shipments_all", ids)
        # 2) SQLite - shipments + items + side tables
        gone = sq.delete_all_shipments()
        # 2b) legacy JSON - warna server restart par first-time migration
        #     purane rows wapas import kar deta tha (RESURRECTION BUG).
        legacy_ship = _clear_legacy_json("shipments.json", "shipments")
        legacy_item = _clear_legacy_json("items.json", "items")
        # 3) PII (SQLite + private file)
        gone_detail = sq.delete_all_details()
        try:
            gone_detail += _purge_map(
                os.path.join(PRIVATE_DIR, "detail_pii.json"), "detail",
                lambda sid: True)
        except Exception:
            pass
        # 4) private maps - bridge / status / assignment / calls
        gone_bridge = _purge_map(os.path.join(PRIVATE_DIR, "bridge.json"),
                                 "bridge", lambda sid: True)
        gone_status = _purge_map(os.path.join(PRIVATE_DIR, "lead_status.json"),
                                 "status", lambda sid: True)
        gone_assign = _purge_map(os.path.join(PRIVATE_DIR, "assignments.json"),
                                 "assignments", lambda sid: True)
        gone_calls, gone_call_rows = _purge_calls(
            os.path.join(PRIVATE_DIR, "calls.json"), lambda sid: True)
        # 5) bags - records bache rahenge, shipment links khaali
        bp = os.path.join(DATA_DIR, "bags.json")
        bag_doc = _read(bp, {}) or {}
        bags = list(bag_doc.get("bags") or [])
        gone_links = 0
        for b in bags:
            sids = list(b.get("shipment_ids") or [])
            if sids:
                gone_links += len(sids)
                b["shipment_ids"] = []
                b["shipment_count"] = 0
        if bags:
            bag_doc["bags"] = bags
            bag_doc["index"] = {}
            bag_doc["count"] = len(bags)
            bag_doc["unique_shipments"] = 0
            bag_doc["generated"] = _stamp()
            _write_json(bp, bag_doc, compact=True)
        # 6) meta + caches
        try:
            meta = sq.meta_stats()
            meta.setdefault("source",
                            "TMS multi-track (bulk search) via VPN relay tunnel")
            _write_json(os.path.join(DATA_DIR, "meta.json"), meta)
        except Exception:
            pass
        out["deleted"] = {
            "shipments": gone.get("shipments", 0),
            "items": gone.get("items", 0),
            "detail_pii": gone_detail,
            "bridge": gone_bridge,
            "lead_status": gone_status,
            "assignments": gone_assign,
            "calls": gone_call_rows,
            "bag_links": gone_links,
            "bags": len(bags),
        }
        out["legacy_json_cleared"] = {
            "shipments": legacy_ship.get("cleared"),
            "items": legacy_item.get("cleared"),
            "shipments_backup": legacy_ship.get("backup"),
            "items_backup": legacy_item.get("backup"),
        }
        out["remaining_shipments"] = sq.shipment_count()
        out["remaining_bags"] = len(bags)
    try:
        store.reload()
    except Exception:
        pass
    try:
        store.clear_cache()
    except Exception:
        pass
    return out


def _run_all_job(kind, backup=True):
    stopped = _stop_data_jobs()
    try:
        if kind == "bags":
            r = _purge_all_bags_run(backup=backup)
        else:
            r = _purge_all_shipments_run(backup=backup)
        r["stopped_jobs"] = stopped
        _ALL_JOB.update({"state": "done" if r.get("ok") else "failed",
                          "finished": _stamp(),
                          "deleted": r.get("deleted") or {},
                          "backup": r.get("backup") or "",
                          "stopped_jobs": stopped,
                          "legacy_json_cleared":
                              r.get("legacy_json_cleared") or {},
                          "error": r.get("error") or ""})
    except Exception as e:
        _ALL_JOB.update({"state": "failed", "finished": _stamp(),
                          "error": "%s: %s" % (type(e).__name__, e)})
    finally:
        _ALL_JOB["running"] = False


def purge_all(kind="bags", confirm=False, backup=True, background=None):
    """SAARE bag IDs ya SAARE shipments delete karo - confirm='DELETE'.

    Body: {"kind": "bags" | "shipments", "confirm": "DELETE"}
    """
    kind = str(kind or "").strip().lower()
    if kind in ("bags", "bag", "all-bags", "all_bags"):
        kind = "bags"
    elif kind in ("shipments", "shipment", "all-shipments", "all_shipments"):
        kind = "shipments"
    else:
        return {"ok": False, "error": "Unknown kind (bags / shipments)"}
    if str(confirm or "").strip().upper() != "DELETE":
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of ALL %s"
                         % ("bag IDs" if kind == "bags" else "shipments")}
    if _ALL_JOB.get("running"):
        return {"ok": False, "error": "A delete job is already running",
                "job": all_job_status()}
    if background is None:
        background = True
    _ALL_JOB.update({"state": "running", "started": _stamp(), "finished": "",
                      "deleted": {}, "error": "", "kind": kind,
                      "backup": "", "stopped_jobs": [], "running": True,
                      "legacy_json_cleared": {}})
    if not background:
        _run_all_job(kind, backup=backup)
        j = all_job_status()
        return {"ok": True, "kind": kind, "job": j,
                "deleted": j.get("deleted") or {},
                "backup": j.get("backup") or "",
                "legacy_json_cleared": j.get("legacy_json_cleared") or {},
                "stopped_jobs": j.get("stopped_jobs") or []}
    t = threading.Thread(target=_run_all_job, args=(kind,), kwargs={"backup": backup},
                         daemon=True, name="purge-all-%s" % kind)
    t.start()
    return {"ok": True, "started": True, "kind": kind,
            "hint": "Delete chal raha hai - status /api/data/purge-all/status",
            "job": all_job_status()}


# ── EXACT ID DELETE (list se selected tracking IDs) ─────────────────────
def _count_in(conn, table, col, want, chunk=400):
    """Kitne rows ka `col` `want` set me hai (chunked IN - index backed)."""
    n = 0
    ids = list(want)
    try:
        for i in range(0, len(ids), chunk):
            part = ids[i:i + chunk]
            qs = ",".join("?" for _ in part)
            sql = ("SELECT COUNT(*) FROM %s WHERE %s IN (%s)"
                   % (table, col, qs))
            n += int(conn.execute(sql, part).fetchone()[0] or 0)
    except Exception:
        pass
    return n


def preview_ids(ids):
    """Ye kya kya delete hoga - counts (kuch delete nahi hota)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No tracking IDs selected"}
    want = set(ids)
    m = lambda sid: sid in want
    store.load()
    st = store.load()
    # ⚡ (08-Dec) counts SQL se (index backed) - pehle poori table ke rows
    # Python me laate the (1M+ rows -> preview 30+ s).
    try:
        conn = sq.connect(sq.DB_FILE)
        n_ship = _count_in(conn, "shipments", "shipment_id", want)
        n_item = _count_in(conn, "items", "shipment_id", want)
    except Exception:
        n_ship = len([s for s in sq.shipment_ids() if m(s)])
        n_item = len([s for s in sq.item_shipment_ids() if m(s)])
    try:
        pconn = sq.connect(sq.PII_FILE)
        n_detail = _count_in(pconn, "detail", "shipment_id", want)
    except Exception:
        n_detail = len([k for k in sq.detail_ids() if m(k)])
    sample = []
    try:
        conn = sq.connect(sq.DB_FILE)
        q = ",".join("?" for _ in list(want)[:200])
        sample = [r[0] for r in conn.execute(
            "SELECT shipment_id FROM shipments WHERE shipment_id IN (%s) "
            "LIMIT 12" % q, list(list(want)[:200]))]
    except Exception:
        pass
    bag_links = 0
    bags_hit = 0
    for b in st["bags"] or []:
        hit = [x for x in (b.get("shipment_ids") or []) if m(x)]
        if hit:
            bags_hit += 1
            bag_links += len(hit)
    try:
        assignments = leads.assignments()
    except Exception:
        assignments = {}
    assign_hit = [k for k in assignments if m(k)]
    try:
        statuses = ops.status_map()
    except Exception:
        statuses = {}
    status_hit = [k for k in statuses if m(k)]
    try:
        calls = ops.calls_map()
    except Exception:
        calls = {}
    call_rows = sum(len(v) for k, v in calls.items() if m(k))
    try:
        bridges = ingest.read_bridge(store.DATA_DIR)
    except Exception:
        bridges = {}
    bridge_hit = [k for k in bridges if m(k)]
    total_ship = sq.shipment_count()
    return {
        "ok": True, "requested": len(ids),
        "shipments": n_ship,
        "shipments_total": total_ship,
        "shipments_remaining": max(0, total_ship - n_ship),
        "items": n_item, "detail_pii": n_detail,
        "bags": bags_hit, "bag_links": bag_links,
        "assignments": len(assign_hit), "lead_status": len(status_hit),
        "calls": call_rows, "bridge": len(bridge_hit),
        "total_records": (n_ship + n_item + n_detail
                          + len(assign_hit) + len(status_hit) + call_rows
                          + len(bridge_hit) + bag_links),
        "sample": sorted(sample)[:12],
    }


def purge_ids(ids, confirm=False, backup=True, guard_visible=False,
              drop_hidden_items=False):
    """Ye EXACT tracking IDs sab data se delete karo.

    `guard_visible=True`   -> safety check: agar in IDs me se koi abhi
                               VISIBLE hai to delete BAND (kuch nahi mita).
                               Ye "Delete excluded data" path par lagta
                               hai - 08-Dec ka data-loss yahi check rokega.
    `drop_hidden_items=True` -> baaki hidden item rows bhi hatao
                               (sirf hidden-purge path me).
    """
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No tracking IDs selected"}
    if not confirm:
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d tracking ID(s)"
                         % len(ids)}
    if str(confirm).strip().upper() != "DELETE":
        return {"ok": False, "error": "Type DELETE exactly to confirm"}
    if guard_visible:
        vis_n, vis_sample, vis_err = visible_overlap(ids)
        if vis_err:
            return {"ok": False,
                    "error": "Safety stop: could not verify that the "
                             "selected tracking IDs are really hidden "
                             "(%s). Nothing was deleted." % vis_err}
        if vis_n:
            return {"ok": False,
                    "error": "Safety stop: %d of the selected tracking IDs "
                             "are VISIBLE - nothing was deleted." % vis_n,
                    "visible_overlap": vis_n, "sample": vis_sample[:8]}
    want = set(ids)
    m = lambda sid: sid in want
    with _lock:
        out = {"ok": True, "deleted": {}, "backup": "", "ids": len(ids)}
        # ⚡ index-backed fetch (poora table scan nahi - crores of rows
        # par bhi fast)
        rows = sq.shipment_ids_in(ids)
        gone_ship = 0
        gone_items = 0
        if rows:
            r = sq.delete_shipment_ids(rows)
            gone_ship = r.get("shipments", 0)
            gone_items = r.get("items", 0)
        # ⚡ (08-Dec) items jo HIDDEN hain par unke shipment VISIBLE hai
        # (e.g. shipment ke ek item 'Delivered') -> sirf wo item row hatao,
        # shipment nahi (shipment to user ko dikhta hai).
        if drop_hidden_items:
            gone_items += _purge_hidden_item_rows()
        try:
            from core import store as _store
            _store.clear_cache()
        except Exception:
            pass

        bp = os.path.join(DATA_DIR, "bags.json")
        bag_doc = _read(bp, {}) or {}
        bags = list(bag_doc.get("bags") or [])
        keep_bags = []
        gone_links = 0
        gone_bags = 0
        for b in bags:
            sids = list(b.get("shipment_ids") or [])
            keep_sids = [x for x in sids if not m(x)]
            gone_links += len(sids) - len(keep_sids)
            if len(keep_sids) == len(sids):
                keep_bags.append(b)
                continue
            if not keep_sids:
                gone_bags += 1
                continue
            b["shipment_ids"] = keep_sids
            b["shipment_count"] = len(keep_sids)
            keep_bags.append(b)
        if gone_links:
            index = {}
            for b in keep_bags:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            bag_doc["bags"] = keep_bags
            bag_doc["index"] = index
            bag_doc["count"] = len(keep_bags)
            bag_doc["unique_shipments"] = len(index)
            bag_doc["generated"] = _stamp()
            _write_json(bp, bag_doc, compact=True)

        gone_detail = 0
        det_ids = [k for k in sq.detail_ids() if m(k)]
        if det_ids:
            gone_detail = sq.delete_detail_ids(det_ids)
        try:
            gone_detail += _purge_map(
                os.path.join(PRIVATE_DIR, "detail_pii.json"), "detail", m)
        except Exception:
            pass
        gone_bridge = _purge_map(os.path.join(PRIVATE_DIR, "bridge.json"),
                                 "bridge", m)
        gone_status = _purge_map(os.path.join(PRIVATE_DIR, "lead_status.json"),
                                 "status", m)
        gone_assign = _purge_map(os.path.join(PRIVATE_DIR, "assignments.json"),
                                  "assignments", m)
        gone_calls, gone_call_rows = _purge_calls(
            os.path.join(PRIVATE_DIR, "calls.json"), m)

        meta = sq.meta_stats()
        meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
        _write_json(os.path.join(DATA_DIR, "meta.json"), meta)
        _SKIP_META_BLOCK = True

        deleted_ids = list(rows)
        if backup and deleted_ids:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(x for x in deleted_ids if x)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""

        out["deleted"] = {
            "shipments": gone_ship, "items": gone_items, "bags": gone_bags,
            "bag_links": gone_links, "detail_pii": gone_detail,
            "bridge": gone_bridge, "lead_status": gone_status,
            "assignments": gone_assign, "calls": gone_call_rows,
        }
        out["remaining_shipments"] = sq.shipment_count()
        try:
            store.reload()
        except Exception:
            pass
        return out
