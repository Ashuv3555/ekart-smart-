"""DATA STORE - shipments/items load, filter, sort, paginate.

Data files (data/):
  shipments.json  - flattened shipments (public, PII-free)
  items.json      - one row per item
  meta.json       - counts + status breakdown
  private/detail_pii.json - OPTIONAL customer detail (gitignored)
"""
import json
import os
import threading
import time

try:                                    # package import
    from core import match as matcher
    from core import paths
    from core import settings as settings_mod
except ImportError:                     # direct module import
    from . import match as matcher  # type: ignore
    from . import paths  # type: ignore
    from . import settings as settings_mod  # type: ignore

DATA_DIR = paths.DATA_DIR

_lock = threading.Lock()
_state = {"shipments": [], "items": [], "meta": {}, "detail": {},
          "bags": [], "bag_index": {}, "loaded_at": None, "by_id": {}}


def _read(name, default=None):
    p = os.path.join(DATA_DIR, name)
    if not os.path.exists(p):
        return default
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load(force=False):
    """(Re)load data files into memory."""
    with _lock:
        if _state["shipments"] and not force:
            return _state
        sh = _read("shipments.json", {}) or {}
        it = _read("items.json", {}) or {}
        mt = _read("meta.json", {}) or {}
        dt = _read(os.path.join(paths.PRIVATE_DIR, "detail_pii.json"), {}) or {}
        bg = _read("bags.json", {}) or {}
        _state["shipments"] = sh.get("shipments") or []
        _state["items"] = it.get("items") or []
        _state["meta"] = mt
        _state["detail"] = dt.get("detail") or {}
        _state["bags"] = bg.get("bags") or []
        _state["bag_index"] = bg.get("index") or {}
        _state["by_id"] = {s.get("shipment_id"): s
                           for s in _state["shipments"]}
        _state["loaded_at"] = time.time()
        try:
            paths.trim_memory()
        except Exception:
            pass
        return _state


def reload():
    return load(force=True)


def meta():
    st = load()
    return st["meta"]


# ── TRACKING-ID PREFIX EXCLUSION ─────────────────────────────────────────
# Admin dashboard se kuch tracking IDs hide kar sakta hai:
#   * exact prefix list          (jaise "FMPP")
#   * 4th-position character rule (jaise "P" -> FMPP..., MYEP..., SDLP...)
# Ye list PRIVATE settings file me rehti hai aur har view (shipments,
# items, item list, bags, leads, hubs, reports, app API) me same filter
# lagta hai - sirf ek jagah nahi.
def excluded_prefixes():
    """Active excluded tracking-ID prefixes (upper-case)."""
    return settings_mod.exclude_prefixes()


def excluded_pos4():
    """4th position par jo characters hide karne hain (e.g. ['P'])."""
    return settings_mod.exclude_pos4()


def exclusion_rules():
    """(prefixes, pos4-chars) - active exclusion rules."""
    return settings_mod.exclude_prefixes(), settings_mod.exclude_pos4()


def has_exclusion():
    """True agar koi exclusion rule active hai (prefix ya 4th-char)."""
    prefixes, pos4 = exclusion_rules()
    return bool(prefixes or pos4)


def _match_id(shipment_id, prefixes, pos4):
    """Tracking ID match: prefix rule ya 4th-character rule."""
    sid = str(shipment_id or "").strip().upper()
    if not sid:
        return False
    for p in (prefixes or []):
        if p and sid.startswith(p):
            return True
    for ch in (pos4 or []):
        if ch and len(sid) >= 4 and sid[3] == ch:
            return True
    return False


def is_excluded(shipment_id, prefixes=None, pos4=None):
    """True agar tracking ID excluded rule se match hota hai."""
    if prefixes is None and pos4 is None:
        prefixes, pos4 = exclusion_rules()
    elif prefixes is None:
        prefixes = settings_mod.exclude_prefixes()
    elif pos4 is None:
        pos4 = settings_mod.exclude_pos4()
    return _match_id(shipment_id, prefixes, pos4)


def exclude_hidden(rows, key="shipment_id"):
    """Rows list se excluded tracking IDs hata do."""
    prefixes, pos4 = exclusion_rules()
    if not prefixes and not pos4:
        return list(rows)
    return [r for r in rows
            if not _match_id(r.get(key), prefixes, pos4)]


def filter_ids(ids):
    """Plain ID list se excluded tracking IDs hata do."""
    prefixes, pos4 = exclusion_rules()
    if not prefixes and not pos4:
        return list(ids)
    return [i for i in ids if not _match_id(i, prefixes, pos4)]


def all_shipments():
    """Shipments WITHOUT the excluded tracking-ID prefixes."""
    return exclude_hidden(load()["shipments"])


def items():
    """Items WITHOUT the excluded shipments."""
    return exclude_hidden(load()["items"])


def get(shipment_id):
    """Raw shipment record (excluded IDs bhi - internal flow ke liye).

    Listing ke liye hamesha all_shipments() use karo (filter lagega).
    """
    return load()["by_id"].get(shipment_id)


def hidden_shipment_count():
    """Shipment store me se kitne tracking IDs exclude hue hain."""
    st = load()
    return max(0, len(st["shipments"]) - len(exclude_hidden(st["shipments"])))


def hidden_count():
    """Kitne known tracking IDs exclude hue hain (shipments + bags dono)."""
    prefixes, pos4 = exclusion_rules()
    if not prefixes and not pos4:
        return 0
    ids = set()
    for s in load()["shipments"]:
        sid = s.get("shipment_id")
        if sid and _match_id(sid, prefixes, pos4):
            ids.add(sid)
    for b in load()["bags"]:
        for sid in (b.get("shipment_ids") or []):
            if sid and _match_id(sid, prefixes, pos4):
                ids.add(sid)
    return len(ids)


def detail(shipment_id):
    return load()["detail"].get(shipment_id)


def has_detail():
    return bool(load()["detail"])


# ── filtering / sorting / pagination ───────────────────────────────────
def _num(v):
    try:
        return float(v)
    except Exception:
        return None


def query(q=None, status=None, group=None, hub=None, tier=None,
          stype=None, delivered=None, promise=None, bag=None,
          attempts=None, days=None, from_date=None, to_date=None,
          sort="shipment_id", order="asc", page=1, per_page=50):
    """Filter + sort + paginate shipments."""
    rows = all_shipments()
    q = (q or "").strip().lower()
    status = status or []
    group = group or []
    hub = hub or []
    tier = tier or []
    stype = stype or []
    bag = bag or []
    if isinstance(status, str):
        status = [status]
    if isinstance(group, str):
        group = [group]
    if isinstance(hub, str):
        hub = [hub]
    if isinstance(tier, str):
        tier = [tier]
    if isinstance(stype, str):
        stype = [stype]
    if isinstance(bag, str):
        bag = [bag]

    out = []
    for s in rows:
        if group and s.get("status_group") not in group:
            continue
        if status and s.get("status") not in status:
            continue
        if hub and s.get("delivery_hub") not in hub:
            continue
        if tier and s.get("tier_type") not in tier:
            continue
        if stype and s.get("shipment_type") not in stype:
            continue
        if bag and s.get("bag_id") not in bag:
            continue
        if delivered in ("YES", "NO") and s.get("is_delivered") != delivered:
            continue
        if promise and s.get("promise_met") != promise:
            continue
        if attempts:
            try:
                if int(s.get("number_of_attempts") or 0) < int(attempts):
                    continue
            except Exception:
                pass
        if days:
            d = _num(s.get("days_in_transit"))
            if d is None or d > float(days):
                continue
        if from_date:
            t = str(s.get("latest_update_time") or "")
            if t and t[:10] < from_date:
                continue
        if to_date:
            t = str(s.get("latest_update_time") or "")
            if t and t[:10] > to_date:
                continue
        if q:
            hay = " ".join(str(s.get(k) or "") for k in (
                "shipment_id", "status", "delivery_hub", "current_hub",
                "bag_id", "item_names", "order_ids", "delivery_pincode",
                "hub_notes", "cs_notes", "on_hold_by_ops_reason"))
            if q not in hay.lower():
                continue
        out.append(s)

    rev = str(order).lower() == "desc"
    key = sort or "shipment_id"

    def sk(s):
        v = s.get(key)
        if key in ("total_price", "number_of_attempts", "days_in_transit",
                   "hours_to_promise", "items_count", "hours_since_update",
                   "bag_shipments_in_batch"):
            n = _num(v)
            return (n is None, n if n is not None else 0)
        return (v is None, str(v).lower() if v is not None else "")

    out.sort(key=sk, reverse=rev)

    total = len(out)
    # per_page=0 -> no pagination (exports / reports need every row)
    if int(per_page or 0) == 0:
        return {"total": total, "page": 1, "per_page": total,
                "pages": 1, "rows": out}
    per_page = max(1, min(int(per_page or 50), 500))
    page = max(1, int(page or 1))
    start = (page - 1) * per_page
    return {"total": total, "page": page, "per_page": per_page,
            "pages": (total + per_page - 1) // per_page,
            "rows": out[start:start + per_page]}


def facets():
    """Distinct values + counts for filter dropdowns."""
    rows = all_shipments()
    def collect(f):
        c = {}
        for s in rows:
            v = s.get(f)
            if v not in (None, ""):
                c[v] = c.get(v, 0) + 1
        return sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))
    return {
        "status": collect("status"),
        "group": collect("status_group"),
        "hub": collect("delivery_hub"),
        "tier": collect("tier_type"),
        "type": collect("shipment_type"),
        "bag": collect("bag_id"),
    }


def overview():
    """Dashboard aggregates."""
    rows = all_shipments()
    m = dict(load()["meta"])
    groups, hubs, tiers, types = {}, {}, {}, {}
    cod = 0.0
    deliv = 0
    nd = 0
    miss = 0
    late = 0
    buckets = {"0-1": 0, "1-3": 0, "3-7": 0, "7-14": 0, "14+": 0}
    for s in rows:
        g = s.get("status_group") or "UNKNOWN"
        groups[g] = groups.get(g, 0) + 1
        h = s.get("delivery_hub")
        if h:
            hubs[h] = hubs.get(h, 0) + 1
        t = s.get("tier_type")
        if t:
            tiers[t] = tiers.get(t, 0) + 1
        y = s.get("shipment_type")
        if y:
            types[y] = types.get(y, 0) + 1
        try:
            cod += float(s.get("total_price") or 0)
        except Exception:
            pass
        if s.get("status") == "NOT_FOUND":
            miss += 1
        elif s.get("is_delivered") == "YES":
            deliv += 1
        else:
            nd += 1
        if s.get("promise_met") == "NO":
            late += 1
        d = _num(s.get("days_in_transit"))
        if d is not None:
            if d < 1:
                buckets["0-1"] += 1
            elif d < 3:
                buckets["1-3"] += 1
            elif d < 7:
                buckets["3-7"] += 1
            elif d < 14:
                buckets["7-14"] += 1
            else:
                buckets["14+"] += 1
    bs = bag_summary()
    return {
        "total": len(rows),
        "found": len(rows) - miss,
        "delivered": deliv,
        "non_delivered": nd,
        "missing": miss,
        "cod_total": round(cod, 2),
        "unique_bags": len(set(s.get("bag_id") for s in rows
                               if s.get("bag_id"))),
        "items": len(items()),
        "promise_late": late,
        "groups": sorted(groups.items(), key=lambda kv: -kv[1]),
        "hubs": sorted(hubs.items(), key=lambda kv: -kv[1])[:40],
        "tiers": sorted(tiers.items(), key=lambda kv: -kv[1]),
        "types": sorted(types.items(), key=lambda kv: -kv[1]),
        "ageing": buckets,
        "has_detail": has_detail(),
        "meta_generated": m.get("generated"),
        "source": m.get("source"),
        "bulk_bags": bs["bags"],
        "bulk_bag_links": bs["links"],
        "bulk_bag_shipments": bs["unique_shipments"],
        "excluded_prefixes": excluded_prefixes(),
        "hidden_shipments": hidden_shipment_count(),
        "hidden_tracking_ids": hidden_count(),
    }


def bag_rows():
    """Group shipments by bag (from shipment data)."""
    rows = all_shipments()
    bags = {}
    for s in rows:
        b = s.get("bag_id")
        if not b:
            continue
        e = bags.setdefault(b, {"bag_id": b, "bag_status": s.get("bag_status"),
                                 "shipments": [], "cod": 0.0,
                                 "hubs": set(), "groups": {}})
        e["shipments"].append(s.get("shipment_id"))
        try:
            e["cod"] += float(s.get("total_price") or 0)
        except Exception:
            pass
        if s.get("delivery_hub"):
            e["hubs"].add(s.get("delivery_hub"))
        g = s.get("status_group") or "UNKNOWN"
        e["groups"][g] = e["groups"].get(g, 0) + 1
    out = []
    for b, e in bags.items():
        out.append({
            "bag_id": b,
            "bag_status": e["bag_status"],
            "shipment_count": len(e["shipments"]),
            "cod": round(e["cod"], 2),
            "hubs": ", ".join(sorted(x for x in e["hubs"] if x)),
            "shipments": ", ".join(e["shipments"]),
            "groups": e["groups"],
        })
    out.sort(key=lambda x: -x["shipment_count"])
    return out


# ── ITEM MATCHING (same item, size/quantity ignore) ────────────────────
def item_groups(q=None, min_count=1):
    """Items ko 'same product' groups me jodo (size/qty ignore).

    Return: [{key, title, count, variants[], shipments[], cod, hubs[], groups[]}]
    """
    rows = all_shipments()
    by_ship = {s.get("shipment_id"): s for s in rows}
    buckets = {}
    for it in items():
        name = (it.get("item_type") or it.get("item_description") or "").strip()
        if not name or matcher.is_noise(name):
            continue
        key = matcher.normalize_item(name) or name.lower()
        g = buckets.get(key)
        if g is None:
            g = buckets[key] = {"key": key, "variants": {}, "shipments": [],
                                "cod": 0.0, "hubs": {}, "groups": {},
                                "total_items": 0}
        g["variants"][name] = g["variants"].get(name, 0) + 1
        sid = it.get("shipment_id")
        if sid and sid not in g["shipments"]:
            g["shipments"].append(sid)
        g["total_items"] += 1
        s = by_ship.get(sid) or {}
        try:
            g["cod"] += float(s.get("total_price") or 0)
        except Exception:
            pass
        h = s.get("delivery_hub")
        if h:
            g["hubs"][h] = g["hubs"].get(h, 0) + 1
        sg = s.get("status_group") or "UNKNOWN"
        g["groups"][sg] = g["groups"].get(sg, 0) + 1

    out = []
    for g in buckets.values():
        g["count"] = len(g["shipments"])
        g["variants"] = sorted(
            [{"name": k, "count": v, "title": matcher.clean_title(k)}
             for k, v in g["variants"].items()], key=lambda x: -x["count"])
        g["title"] = matcher.clean_title(g["variants"][0]["name"])
        g["cod"] = round(g["cod"], 2)
        g["hubs"] = sorted(g["hubs"].items(), key=lambda kv: -kv[1])[:8]
        g["groups"] = sorted(g["groups"].items(), key=lambda kv: -kv[1])
        out.append(g)

    if q:
        ql = q.strip().lower()
        out = [g for g in out
               if ql in g["key"] or ql in g["title"].lower()
               or any(ql in v["name"].lower() for v in g["variants"])]
    if min_count:
        out = [g for g in out if g["count"] >= int(min_count)]
    out.sort(key=lambda g: (-g["count"], g["title"].lower()))
    return out


def item_match_summary():
    """Item-match ke top-level numbers."""
    groups = item_groups()
    multi = [g for g in groups if g["count"] > 1]
    return {
        "groups": len(groups),
        "multi_groups": len(multi),
        "multi_shipments": sum(g["count"] for g in multi),
        "single_groups": len(groups) - len(multi),
        "top": [{"title": g["title"], "count": g["count"]} for g in groups[:12]],
    }


# ── BULK BAG SEARCH dataset (data/bags.json) ──────────────────────────
def bag_dataset():
    """397 bags from bulk bag search + shipment->bags index."""
    return load()["bags"], load()["bag_index"]


def bag_visible_ids(bag):
    """Bag ke sirf visible (non-excluded) shipment IDs."""
    ids = bag.get("shipment_ids") or []
    return filter_ids(ids)


def bag_summary():
    """Aggregates for the bulk bag dataset (excluded IDs ke bina)."""
    bags, index = bag_dataset()
    st = {}
    src = {}
    dst = {}
    cur = {}
    links = 0
    visible = set()
    for b in bags:
        ids = bag_visible_ids(b)
        links += len(ids)
        visible.update(ids)
        st[b.get("bag_status") or "UNKNOWN"] = \
            st.get(b.get("bag_status") or "UNKNOWN", 0) + 1
        for key, d in (("source_hub_name", src), ("destination_hub_name", dst),
                       ("current_hub_name", cur)):
            v = b.get(key)
            if v:
                d[v] = d.get(v, 0) + 1
    return {
        "bags": len(bags),
        "links": links,
        "unique_shipments": len(visible),
        "multi_bag": sum(1 for v in index.values() if len(v) > 1),
        "status": sorted(st.items(), key=lambda kv: -kv[1]),
        "source_hubs": sorted(src.items(), key=lambda kv: -kv[1]),
        "dest_hubs": sorted(dst.items(), key=lambda kv: -kv[1]),
        "current_hubs": sorted(cur.items(), key=lambda kv: -kv[1]),
    }
