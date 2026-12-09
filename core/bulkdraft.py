"""BULK LIST DRAFTS - keep the big 50k-100k tracking-ID list safe.

The bulk list is huge (up to 100,000 lines). If the browser is closed,
the phone loses signal or the page reloads, the pasted list is gone -
and pasting 100,000 IDs again is painful.

This module saves the list on the server (PRIVATE storage, never in the
public repo):

  * AUTO DRAFT   - the list is saved automatically a few seconds after
                   the user stops typing/pasting. Nothing to click.
                   Next time the page is opened the list is already
                   there.
  * NAMED LISTS  - the user can also save the list with a name
                   (e.g. "Northeast 50k - 04 Dec") and load it later.

Files (PRIVATE - gitignored):
    private/bulk_drafts.json       index (auto drafts + named lists)
    private/bulk_drafts/auto_<mode>.txt   auto draft - one ID per line
    private/bulk_drafts/<id>.txt   named list - one ID per line

Modes: "tracking" (tracking IDs) and "bag" (bag IDs) - dono ke auto
draft alag-alag rehte hain, taaki ek doosre ko overwrite na kare.
"""
import json
import os
import re
import threading
import time
import uuid

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
DRAFT_DIR = os.path.join(PRIVATE_DIR, "bulk_drafts")
INDEX_FILE = os.path.join(PRIVATE_DIR, "bulk_drafts.json")

MODES = ("tracking", "bag", "advbag")
DEFAULT_MODE = "tracking"

MAX_IDS = int(os.environ.get("EKART_DRAFT_MAX_IDS", "200000"))
MAX_LISTS = 30                     # named lists (purane delete ho jaate hain)

_lock = threading.Lock()


def auto_file(mode=DEFAULT_MODE):
    mode = _mode(mode)
    return os.path.join(DRAFT_DIR, "auto_%s.txt" % mode)


def _mode(mode):
    m = str(mode or DEFAULT_MODE).strip().lower()
    return m if m in MODES else DEFAULT_MODE


def _stamp():
    return isttime.stamp()


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return default


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _index():
    d = _read_json(INDEX_FILE, {})
    d.setdefault("auto", {})
    d.setdefault("lists", [])
    if not isinstance(d.get("lists"), list):
        d["lists"] = []
    return d


def _write_index(d):
    d["updated"] = _stamp()
    return _write_json(INDEX_FILE, d)


def _write_lines(path, ids):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(ids))
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip()]
    except Exception:
        return []


def clean_ids(raw):
    """Raw text / list se clean ID list (unique, order me)."""
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        text = str(raw or "")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" not in text and "\t" in text:
            parts = text.split("\t")
        else:
            parts = text.split("\n")
    out = []
    seen = set()
    for p in parts:
        t = str(p or "").strip().split(",")[0].split("\t")[0].strip()
        t = t.strip("\"' ")
        if not t or t.lower() in ("tracking_id", "trackingid", "awb", "id",
                                  "shipment_id", "shipmentid"):
            continue
        if len(t) < 6 or len(t) > 40:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= MAX_IDS:
            break
    return out


# ── AUTO DRAFT ───────────────────────────────────────────────────────────
def save_auto(raw, mode=DEFAULT_MODE):
    """List apne aap save karo (user ke kuch karne ki zaroorat nahi)."""
    mode = _mode(mode)
    ids = clean_ids(raw)
    with _lock:
        if not ids:
            # khaali list save mat karo - purani draft bach jayegi
            return {"ok": True, "saved": 0, "count": 0, "mode": mode}
        path = auto_file(mode)
        # ⚠️ (09-Dec) BUG FIX: pehle write ka result ignore hota tha -
        #    disk full / file lock par 50k-100k ID list SAVE hi nahi hoti
        #    thi par UI "saved N IDs" dikhata tha (silent data loss).
        if not _write_lines(path, ids):
            return {"ok": False,
                    "error": "Could not save the list (storage error)"}
        d = _index()
        autos = d.get("auto")
        if not isinstance(autos, dict):
            autos = {}
        autos[mode] = {"count": len(ids), "mode": mode, "updated": _stamp()}
        d["auto"] = autos
        if not _write_index(d):
            return {"ok": False,
                    "error": "Could not update the draft index "
                             "(storage error)"}
    return {"ok": True, "saved": len(ids), "count": len(ids),
            "mode": mode, "updated": _stamp()}


def auto_info(mode=DEFAULT_MODE):
    """Auto draft ki info (IDs ke bina)."""
    mode = _mode(mode)
    d = _index()
    autos = d.get("auto")
    if not isinstance(autos, dict):
        autos = {}
    a = autos.get(mode) or {}
    if not a.get("count"):
        return {"count": 0, "mode": mode, "updated": "", "file": ""}
    return {"count": a.get("count") or 0, "mode": mode,
            "updated": a.get("updated") or "", "file": auto_file(mode)}


def auto_text(mode=DEFAULT_MODE):
    """Auto draft ki poori list (textarea me bharne ke liye)."""
    mode = _mode(mode)
    ids = _read_lines(auto_file(mode))
    info = auto_info(mode)
    info["text"] = "\n".join(ids)
    info["ok"] = True
    return info


def clear_auto(mode=None):
    """Auto draft forget karo (mode None = sab)."""
    modes = MODES if not mode else (_mode(mode),)
    with _lock:
        for m in modes:
            path = auto_file(m)
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        d = _index()
        autos = d.get("auto")
        if not isinstance(autos, dict):
            autos = {}
        for m in modes:
            autos.pop(m, None)
        d["auto"] = autos
        _write_index(d)
    return {"ok": True}


# ── NAMED LISTS ──────────────────────────────────────────────────────────
def _slug(name):
    s = re.sub(r"[^A-Za-z0-9 _-]+", "", str(name or "").strip())
    s = re.sub(r"\s+", "_", s).strip("_")
    return (s[:60] or "list")


def save_named(name, raw, mode="tracking"):
    """Naam dekar list save karo (baad me load karke chalane ke liye)."""
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "Please enter a name for this list"}
    ids = clean_ids(raw)
    if not ids:
        return {"ok": False, "error": "The list is empty - nothing to save"}
    with _lock:
        d = _index()
        lists = d.get("lists") or []
        # ⚠️ (09-Dec) BUG FIX: `int(time.time())` 1-second resolution
        #    hai - do list ek hi second me save hue to SAME id banta,
        #    doosri file pehli ko overwrite kar deti thi (pehli list
        #    unrecoverable) aur index me do entries same id ke saath.
        #    Ab unique suffix (uuid) lagta hai.
        lid = "%s_%d_%s" % (_slug(name), int(time.time()),
                            uuid.uuid4().hex[:6])
        path = os.path.join(DRAFT_DIR, "%s.txt" % lid)
        if not _write_lines(path, ids):
            return {"ok": False, "error": "Could not save the list"}
        item = {"id": lid, "name": name, "count": len(ids),
                "mode": mode or "tracking", "created": _stamp(),
                "file": path}
        lists.insert(0, item)
        # purane lists hata do (limit)
        while len(lists) > MAX_LISTS:
            old = lists.pop()
            try:
                if old.get("file") and os.path.exists(old["file"]):
                    os.remove(old["file"])
            except Exception:
                pass
        d["lists"] = lists
        if not _write_index(d):
            return {"ok": False,
                    "error": "Could not update the draft index "
                             "(storage error)"}
    return {"ok": True, "list": item}


def list_named():
    d = _index()
    out = []
    for x in (d.get("lists") or []):
        if not isinstance(x, dict):
            continue
        out.append({"id": x.get("id"), "name": x.get("name"),
                    "count": x.get("count") or 0,
                    "mode": x.get("mode") or "tracking",
                    "created": x.get("created") or ""})
    return out


def named_text(lid):
    d = _index()
    for x in (d.get("lists") or []):
        if isinstance(x, dict) and x.get("id") == lid:
            ids = _read_lines(x.get("file") or "")
            return {"ok": True, "id": lid, "name": x.get("name"),
                    "count": len(ids), "mode": x.get("mode") or "tracking",
                    "created": x.get("created") or "",
                    "text": "\n".join(ids)}
    return {"ok": False, "error": "This list was not found"}


def delete_named(lid):
    with _lock:
        d = _index()
        lists = d.get("lists") or []
        keep = []
        removed = 0
        for x in lists:
            if isinstance(x, dict) and x.get("id") == lid:
                removed = 1
                try:
                    if x.get("file") and os.path.exists(x["file"]):
                        os.remove(x["file"])
                except Exception:
                    pass
            else:
                keep.append(x)
        d["lists"] = keep
        _write_index(d)
    return {"ok": True, "deleted": removed}


def overview():
    """Dono cheezon ka summary (list/UI ke liye)."""
    return {"ok": True,
            "auto": auto_info(DEFAULT_MODE),
            "auto_bag": auto_info("bag"),
            "auto_advbag": auto_info("advbag"),
            "lists": list_named()}
