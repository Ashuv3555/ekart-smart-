"""Helpers for normalizing TMS bag records.

TMS bag responses have used both ``shipment_ids`` and ``shipments`` over
 time, and ``shipments`` may contain either plain IDs or shipment objects.
Keeping the normalization in one small dependency-free module prevents the
bag search, persistence and follow-up shipment search from interpreting the
same response differently.
"""


_ID_KEYS = ("shipment_id", "tracking_id", "awb", "waybill", "id")


def _id_from_item(item):
    if isinstance(item, dict):
        for key in _ID_KEYS:
            value = str(item.get(key) or "").strip()
            if value:
                return value
        return ""
    return str(item or "").strip()


def shipment_ids(record):
    """Return canonical shipment IDs from a TMS bag record.

    Accepted inputs:
      * ``shipment_ids``: list/string of tracking IDs;
      * ``shipments``: list/string/dict of IDs or shipment objects.

    The result is de-duplicated case-insensitively while preserving the
    spelling of the first occurrence.
    """
    if not isinstance(record, dict):
        return []

    raw = record.get("shipment_ids")
    if raw in (None, "", [], {}):
        raw = record.get("shipments")
    if raw in (None, "", [], {}):
        return []

    if isinstance(raw, dict):
        # Some responses use an ID-keyed object. Values may themselves be
        # shipment objects, so inspect both the key and the value.
        candidates = []
        for key, value in raw.items():
            item = _id_from_item(value)
            candidates.append(item or str(key or "").strip())
        raw = candidates
    elif isinstance(raw, str):
        raw = raw.split(",") if "," in raw else [raw]
    elif not isinstance(raw, (list, tuple, set)):
        raw = [raw]

    out = []
    seen = set()
    for item in raw:
        sid = _id_from_item(item)
        if not sid:
            continue
        key = sid.upper()
        if key in seen:
            continue
        seen.add(key)
        out.append(sid)
    return out


def normalize_bag_record(record, bag_id=""):
    """Return a copy of ``record`` with canonical ``shipment_ids``."""
    if not isinstance(record, dict):
        record = {}
    else:
        record = dict(record)

    sid = str(bag_id or record.get("bag_tracking_id") or
              record.get("bag_id") or "").strip()
    ids = shipment_ids(record)
    if sid:
        record.setdefault("bag_tracking_id", sid)
    record["shipment_ids"] = ids
    record["shipment_count"] = len(ids)
    return record
