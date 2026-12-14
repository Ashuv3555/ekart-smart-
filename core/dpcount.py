"""SHARED DP ASSIGNED-COUNT CONTRACT (web dashboard + mobile app).

"Delivery boy ke kitne orders assigned hain" - ye number web dashboard,
web popup aur delivery-boy app TEENO me same hona chahiye.  Live complaint
(ek delivery boy): web 77 dikha raha tha jabki app 74 dikha raha tha -
admin ko lagta tha app se orders gayab ho gaye.

Canonical rule (single source of truth - is module me hi define hai):

  1. shipment is ASSIGNED to this delivery boy (leads.assignments)
  2. shipment row EXISTS in the shipment store
  3. shipment is NOT excluded (prefix / 4th-char / status / RTO rules)
  4. lead status is NOT terminal (delivered / cancelled / rto ...)

Har caller (web summary, web per-DP popup, app queue) isi helper se count
nikalta hai - isliye web aur app ka number kabhi alag nahi hoga.
"""
try:
    from core import leads, ops, sq, store
except ImportError:                     # direct module import
    from . import leads, ops, sq, store  # type: ignore


def visible_ids():
    """Visible shipment IDs (present in store + not excluded).

    Sirf IDs ka set - poore rows RAM me nahi aate (106k+ rows).
    Exclusion SQL fast (index-backed) path use karta hai.
    """
    store.load()
    try:
        w, p = store._exclusion_sql("shipments")
        return set(sq.shipment_ids(w, p))
    except Exception:
        out = set()
        try:
            for rec in store.all_shipments():
                sid = str((rec or {}).get("shipment_id") or "").strip()
                if sid:
                    out.add(sid)
        except Exception:
            pass
        return out


def _is_terminal(sid, status_map):
    st = str((status_map.get(sid) or {}).get("status") or "").lower()
    return st in ops.TERMINAL_STATUSES


def assigned_ids(mobile, assignments=None):
    """Raw assignment ledger IDs (no filtering) - info ke liye."""
    a = assignments if assignments is not None else leads.assignments()
    mob = str(mobile or "").strip()
    out = []
    for sid, rec in (a or {}).items():
        if str((rec or {}).get("dp") or "").strip() != mob:
            continue
        sid = str(sid or "").strip()
        if sid:
            out.append(sid)
    return out


def active_ids(mobile, assignments=None, status_map=None, visible=None):
    """Canonical "assigned + active" shipment IDs for one delivery boy.

    ⚠️ (15-Dec round-43) USER RULE: not_delivered (failed) bhi DIAL-BLOCKED
    hai - app ki fresh queue me nahi aata (sirf Blocked section me). Isliye
    active set se bhi hata (web == app count parity bani rehti hai).
    """
    a = assignments if assignments is not None else leads.assignments()
    sm = status_map if status_map is not None else ops.status_map()
    vis = visible if visible is not None else visible_ids()
    out = []
    for sid in assigned_ids(mobile, assignments=a):
        if sid not in vis:
            continue
        if _is_terminal(sid, sm):
            continue
        stt = str((sm.get(sid) or {}).get("status") or "").strip().lower()
        if stt == ops.STATUS_NOT_DELIVERED:
            continue
        out.append(sid)
    return out


def active_count(mobile, assignments=None, status_map=None, visible=None):
    """Canonical count (web == app)."""
    return len(active_ids(mobile, assignments=assignments,
                           status_map=status_map, visible=visible))


def active_counts(assignments=None, status_map=None, visible=None):
    """{delivery_boy_mobile: canonical_count} - ek pass me sab DPs."""
    a = assignments if assignments is not None else leads.assignments()
    sm = status_map if status_map is not None else ops.status_map()
    vis = visible if visible is not None else visible_ids()
    counts = {}
    for sid, rec in (a or {}).items():
        dp = str((rec or {}).get("dp") or "").strip()
        if not dp:
            continue
        sid = str(sid or "").strip()
        if not sid or sid not in vis:
            continue
        if _is_terminal(sid, sm):
            continue
        counts[dp] = counts.get(dp, 0) + 1
    return counts


def raw_counts(assignments=None):
    """{delivery_boy_mobile: raw assignment count} (ledger, unfiltered)."""
    a = assignments if assignments is not None else leads.assignments()
    counts = {}
    for _sid, rec in (a or {}).items():
        dp = str((rec or {}).get("dp") or "").strip()
        if not dp:
            continue
        counts[dp] = counts.get(dp, 0) + 1
    return counts
