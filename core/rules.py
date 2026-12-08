"""EXCLUSION RULES - single source of truth (row-level + SQL-level).

Exclusions menu ke 4 rules:
  * tracking-ID prefixes   (e.g. ["MYEC", "FMPC", "SDLC", "FMPP"])
  * 4th-character rules    (e.g. ["P" prepaid, "R" reverse])
  * status list            (e.g. ["Delivered", "Delivery_Update", "Marked RTO"])
  * RTO toggle             (Marked RTO / RTO shipments hide)

Ye module SIRF `core.settings` par depend karta hai - isliye `core.sq`
(SQLite layer) bhi ise import kar sakta hai bina circular import ke:

    core.settings ──> core.rules ──> core.sq ──> core.store

Do jagah use hota hai:
  * core/sq.py    -> naye rows ingest hote hi visible/hidden side tables
                     INCREMENTALLY update (data change par O(N) rebuild
                     ki zaroorat nahi - crores of rows par bhi fast)
  * core/store.py -> legacy (slow) SQL + side-table rebuild

⚠️ (08-Dec) BUG FIX - bahut important:
   `_legacy_exclusion_sql()` ki where-clause "VISIBLE rakhne wali" hai
   (`UPPER(shipment_id) NOT LIKE ?`). Purana `hidden_ids()` usi ko
   "hidden" samajh kar use kar raha tha -> DELETE visible data kar deta
   tha (user ne 5 baar try kiya -> 3 lakh+ VISIBLE rows delete ho gaye).
   Isliye ab:
     * `legacy_where(table)`  = VISIBLE rakhne wali clause
     * `hidden_where(table)`  = HIDDEN hone wali clause (exact complement)
     * `shipment_visible(row)` / `item_visible(row)` = row-level
   Teeno ek hi rule set se derive hote hain - kabhi mismatch nahi hoga.
"""

try:                                    # package import
    from core import settings as settings_mod
except ImportError:                     # direct module import
    from . import settings as settings_mod  # type: ignore


# ── SQL status expressions (derived status: MPHub -> 'Marked RTO') ───────
# NOTE: ye values `core/sq.py` me STATUS_EXPR / GROUP_EXPR /
# ITEM_STATUS_EXPR / ITEM_GROUP_EXPR ke roop me re-export hoti hain -
# ek hi definition, do jagah copy-paste nahi.
STATUS_SHIP_SQL = (
    "CASE WHEN UPPER(IFNULL(delivery_hub,'')) LIKE '%MPHUB%' "
    "OR UPPER(IFNULL(current_hub,'')) LIKE '%MPHUB%' "
    "THEN 'Marked RTO' ELSE status END")
GROUP_SHIP_SQL = (
    "CASE WHEN UPPER(IFNULL(delivery_hub,'')) LIKE '%MPHUB%' "
    "OR UPPER(IFNULL(current_hub,'')) LIKE '%MPHUB%' "
    "THEN 'RTO' ELSE status_group END")
STATUS_ITEM_SQL = (
    "CASE WHEN UPPER(IFNULL(delivery_hub,'')) LIKE '%MPHUB%' "
    "THEN 'Marked RTO' ELSE status END")
GROUP_ITEM_SQL = (
    "CASE WHEN UPPER(IFNULL(delivery_hub,'')) LIKE '%MPHUB%' "
    "THEN 'RTO' ELSE status_group END")

MPHUB = "MPHUB"
MARKED_RTO = "Marked RTO"


# ── rule accessors (settings se - cached) ────────────────────────────────
def prefixes():
    return list(settings_mod.exclude_prefixes() or [])


def pos4():
    return list(settings_mod.exclude_pos4() or [])


def statuses():
    return list(settings_mod.exclude_statuses() or [])


def rto_enabled():
    return bool(settings_mod.exclude_rto())


def any_rule():
    """Koi bhi exclusion rule active hai?"""
    return bool(prefixes() or pos4() or statuses() or rto_enabled())


def sig():
    """Rules ka short signature (cache invalidation ke liye)."""
    return "|".join([",".join(prefixes()), ",".join(pos4()),
                     ",".join(statuses()), "1" if rto_enabled() else "0"])


def snapshot():
    """UI / report ke liye current rules."""
    return {"prefixes": prefixes(), "pos4": pos4(), "statuses": statuses(),
            "exclude_rto": rto_enabled()}


# ── row-level evaluation (ingest time - per row, O(1)) ──────────────────
def id_hidden(shipment_id, pfx=None, p4=None):
    """Tracking-ID prefix / 4th-char rule se hidden?

    SQL se EXACTLY match karta hai:
      * `UPPER(shipment_id) NOT LIKE 'FMPC%'`  -> prefix match
      * `SUBSTR(UPPER(shipment_id),4,1) <> 'P'` -> 4th char match
        (chhoti ID (<4 char) me SUBSTR '' deta hai -> visible)
    """
    s = str(shipment_id or "").upper()
    if not s:
        return False
    if pfx is None:
        pfx = prefixes()
    if p4 is None:
        p4 = pos4()
    for p in (pfx or []):
        if p and s.startswith(p):
            return True
    for ch in (p4 or []):
        if ch and len(s) >= 4 and s[3] == ch:
            return True
    return False


def effective_status(row, item=False):
    """Row ka derived status - MPHub wala 'Marked RTO'."""
    row = row or {}
    if item:
        hub = str(row.get("delivery_hub") or "")
    else:
        hub = "%s %s" % (row.get("delivery_hub") or "",
                         row.get("current_hub") or "")
    if MPHUB in hub.upper():
        return MARKED_RTO
    return row.get("status") or ""


def status_hidden(row, item=False):
    """Status list / RTO rule se hidden?

    SQL semantics:
      * `<expr> NOT IN ('Delivered', ...)`  -> exact (case-sensitive) match
      * `<expr> NOT LIKE '%RTO%'`            -> ASCII case-insensitive
    """
    st = effective_status(row, item)
    if st in statuses():
        return True
    if rto_enabled() and "RTO" in str(st).upper():
        return True
    return False


def shipment_visible(row):
    """Ye shipment VISIBLE hai? (prefix/pos4 + status + RTO)"""
    row = row or {}
    if id_hidden(row.get("shipment_id")):
        return False
    return not status_hidden(row, item=False)


def item_visible(row):
    """Ye item VISIBLE hai? (shipment-id prefix/pos4 + item status + RTO)"""
    row = row or {}
    if id_hidden(row.get("shipment_id")):
        return False
    return not status_hidden(row, item=True)


# ── SQL where-clauses ────────────────────────────────────────────────────
def legacy_where(table="shipments"):
    """VISIBLE rakhne wali where-clause (index-free - rebuild ke liye).

    ⚠️ Ye NON-INDEXED expressions use karti hai -> poora table scan.
       Isliye sirf side-table REBUILD me use hoti hai - normal queries
       index-backed side tables use karti hain.
    """
    parts = []
    params = []
    for p in prefixes():
        parts.append("UPPER(shipment_id) NOT LIKE ?")
        params.append(p + "%")
    for ch in pos4():
        parts.append("SUBSTR(UPPER(shipment_id),4,1) <> ?")
        params.append(ch)
    expr = STATUS_ITEM_SQL if table == "items" else STATUS_SHIP_SQL
    sts = statuses()
    if sts:
        marks = ",".join("?" for _ in sts)
        parts.append("%s NOT IN (%s)" % (expr, marks))
        params.extend(sts)
    if rto_enabled():
        parts.append("%s NOT LIKE '%%RTO%%'" % expr)
    if not parts:
        return "", []
    return " AND ".join(parts), params


def hidden_where(table="shipments"):
    """HIDDEN hone wali where-clause (legacy_where ka exact complement).

    Isse SQL me direct 'hidden' rows pakde ja sakte hain - bina
    side-table par depend kiye (crores of rows par bhi scale hota hai).
    """
    parts = []
    params = []
    for p in prefixes():
        parts.append("UPPER(shipment_id) LIKE ?")
        params.append(p + "%")
    for ch in pos4():
        parts.append("SUBSTR(UPPER(shipment_id),4,1) = ?")
        params.append(ch)
    expr = STATUS_ITEM_SQL if table == "items" else STATUS_SHIP_SQL
    sts = statuses()
    if sts:
        marks = ",".join("?" for _ in sts)
        parts.append("%s IN (%s)" % (expr, marks))
        params.extend(sts)
    if rto_enabled():
        parts.append("%s LIKE '%%RTO%%'" % expr)
    if not parts:
        return "", []
    return " OR ".join(parts), params


def status_hidden_where(table="shipments"):
    """Sirf STATUS / RTO rule se hidden hone wali where-clause.

    Ye `hidstat_*` side table banata hai - bags view ke liye chahiye
    (bags ka apna hidden-check thoda alag hai: derived + raw status
    dono dekhta hai).
    """
    parts = []
    params = []
    expr = STATUS_ITEM_SQL if table == "items" else STATUS_SHIP_SQL
    sts = statuses()
    if sts:
        marks = ",".join("?" for _ in sts)
        parts.append("%s IN (%s)" % (expr, marks))
        params.extend(sts)
    if rto_enabled():
        parts.append("%s LIKE '%%RTO%%'" % expr)
    if not parts:
        return "", []
    return " OR ".join(parts), params


def status_hidden_full(row, item=False):
    """Status/RTO se hidden? - DERIVED aur RAW status dono check.

    ⚠️ Bags view (visible_map) legacy behaviour follow karta hai: raw
    status bhi check hota hai (derived = MPHub -> 'Marked RTO' hone par
    raw status 'Delivered' ho sakta hai). Isliye ye thoda alag hai
    `status_hidden()` se.
    """
    row = row or {}
    derived = effective_status(row, item)
    raw = row.get("status") or ""
    sts = statuses()
    if derived in sts or raw in sts:
        return True
    if rto_enabled() and ("RTO" in str(derived).upper()
                          or "RTO" in str(raw).upper()):
        return True
    return False
