"""MOBILE APP AUTO-UPDATE - naya APK server par, app khud check kare.

Flow:
    1. Admin (web panel -> Admin & Tools) naya APK upload karta hai.
    2. Server usse PRIVATE storage me rakhta hai
       (private/updates/<app>/<file>.apk) + metadata
       (private/app_updates.json).
    3. App startup par GET /api/app/update?app=telecaller&version_code=25
       karta hai -> naya version mila to app use download karta hai aur
       install prompt dikhata hai.
    4. Download: GET /api/app/update/download/<app>/<file>
       (app usi URL par apna naya APK download karta hai).

Version code / version name APK ke binary manifest se khud detect hote
hain (tools/apk_version.py) - haath se likhna nahi padta.

Files (PRIVATE - gitignored):
    private/app_updates.json          published update metadata
    private/updates/<app>/<file>.apk   the APK files
"""
import hashlib
import json
import os
import shutil
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
UPDATE_DIR = os.path.join(PRIVATE_DIR, "updates")
INDEX_FILE = os.path.join(PRIVATE_DIR, "app_updates.json")

APPS = {
    "telecaller": {"label": "TeleCaller App", "package": "com.telecallerapp"},
    "deliveryboy": {"label": "Delivery Boy App", "package": "com.deliveryboyapp"},
}
DEFAULT_APP = "telecaller"

MAX_APK_BYTES = 200 * 1024 * 1024        # 200 MB

# Per-block checksum granularity (64 KB).
#
# Kyun? Mobile network par ek bada response beech me kat sakta hai
# (ya thoda corrupt). Sirf poori file ka SHA dekhne se pata nahi chalta
# ki KAUNSA hissa kharab hai - poora file dobara download karna padta
# hai. Har chhote block ka hash bhejne se app ko pata chalta hai ki
# exactly kaunsa block dobara maangna hai (baaki sahi rehte hain).
BLOCK_SIZE = 64 * 1024

_lock = threading.Lock()


def _stamp():
    return isttime.stamp()


def _block_hashes(path, block_size=BLOCK_SIZE):
    """Har block ka SHA-256 (64 KB blocks) - list of hex strings."""
    out = []
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(block_size)
                if not b:
                    break
                out.append(hashlib.sha256(b).hexdigest())
    except Exception:
        return []
    return out


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return default


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # ⚠️ (09-Dec) BUG FIX: temp file ka naam sirf PID se banta tha.
        #    Ek hi process ke 2 threads SAME temp path use karte ->
        #    ek thread os.replace kar deta hai, doosre ko FileNotFoundError
        #    milta hai -> index write chup-chaap DROP ho jata tha.
        #    Baaki modules (leads/bulkdraft/pincodes/ingest) thread-id
        #    use karte hain - wahi pattern yahan bhi.
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _index():
    d = _read(INDEX_FILE, {}) or {}
    d.setdefault("apps", {})
    if not isinstance(d.get("apps"), dict):
        d["apps"] = {}
    return d


def _write_index(d):
    d["updated"] = _stamp()
    return _write(INDEX_FILE, d)


def app_dir(app):
    return os.path.join(UPDATE_DIR, _safe_app(app))


def _safe_app(app):
    a = str(app or "").strip().lower()
    return a if a in APPS else DEFAULT_APP


def _safe_name(name):
    """Sirf plain file name (path traversal nahi ho sakta)."""
    n = os.path.basename(str(name or "").strip().replace("\\", "/"))
    n = n.replace("..", "_").strip()
    if not n.lower().endswith(".apk"):
        n += ".apk"
    return n[:120]


def get(app):
    """Published update record for one app."""
    return (_index().get("apps") or {}).get(_safe_app(app)) or {}


def all_updates():
    """All published updates (admin panel ke liye)."""
    apps = (_index().get("apps") or {})
    out = {}
    for key in APPS:
        rec = dict(apps.get(key) or {})
        rec["app"] = key
        rec["label"] = APPS[key]["label"]
        rec["package"] = APPS[key]["package"]
        p = rec.get("file")
        rec["file_exists"] = bool(p and os.path.exists(p))
        out[key] = rec
    return out


def _public(rec):
    """Client ko bhejne wala safe part."""
    if not rec:
        return {}
    app_key = rec.get("app") or DEFAULT_APP
    return {
        "version_code": rec.get("version_code") or 0,
        "version_name": rec.get("version_name") or "",
        "notes": rec.get("notes") or "",
        "mandatory": bool(rec.get("mandatory")),
        "published": rec.get("published") or "",
        "size": rec.get("size") or 0,
        "sha256": rec.get("sha256") or "",
        "file": rec.get("file_name") or "",
        "block_size": rec.get("block_size") or 0,
        "block_count": rec.get("block_count") or 0,
        "manifest_url": "/api/app/update/manifest/%s" % app_key,
    }


def check(app, current_code=0):
    """App ke liye update check.

    current_code = app ka installed versionCode (0 = unknown).
    """
    app = _safe_app(app)
    rec = get(app)
    latest = _public(rec)
    latest_code = int(latest.get("version_code") or 0)
    try:
        cur = int(current_code or 0)
    except Exception:
        cur = 0
    has_file = bool(rec.get("file") and os.path.exists(rec.get("file") or ""))
    update = bool(latest_code and has_file and (cur <= 0 or latest_code > cur))
    out = {
        "ok": True,
        "app": app,
        "label": APPS[app]["label"],
        "package": APPS[app]["package"],
        "current_version_code": cur,
        "update": update,
        "latest": latest,
    }
    if update:
        out["download_url"] = "/api/app/update/download/%s/%s" % (
            app, rec.get("file_name") or "")
        out["manifest_url"] = "/api/app/update/manifest/%s" % app
    return out


def manifest(app):
    """Download ke liye block checksum manifest.

    App har 64 KB block ka SHA-256 verify karta hai - jis block ka hash
    match nahi hua, sirf wahi dobara maanga jata hai. Isiliye beech me
    cut hua ya corrupt hua download apne aap theek ho jaata hai.
    """
    app = _safe_app(app)
    rec = get(app)
    blocks = list(rec.get("blocks") or [])
    if not blocks:
        # purana publish (blocks nahi the) - abhi bana do
        p = rec.get("file")
        if p and os.path.exists(p):
            blocks = _block_hashes(p)
            rec["blocks"] = blocks
            rec["block_size"] = BLOCK_SIZE
            rec["block_count"] = len(blocks)
            # ⚠️ (09-Dec) BUG FIX: ye index write pehle LOCK ke bina
            #    hota tha - publish/remove ke saath race kar sakta tha
            #    (ek thread ka os.replace doosre ka temp file uda deta
            #    tha -> index write chup-chaap drop).
            with _lock:
                d = _index()
                d.setdefault("apps", {})
                d["apps"][app] = rec
                _write_index(d)
    return {
        "ok": True,
        "app": app,
        "size": rec.get("size") or 0,
        "sha256": rec.get("sha256") or "",
        "block_size": rec.get("block_size") or BLOCK_SIZE,
        "block_count": len(blocks),
        "blocks": blocks,
    }


def publish(app, src_path, filename=None, version_code=None, version_name=None,
            notes="", mandatory=False):
    """Naya APK publish karo (admin action)."""
    app = _safe_app(app)
    if not src_path or not os.path.exists(src_path):
        return {"ok": False, "error": "the APK file was not found"}
    size = os.path.getsize(src_path)
    if size <= 0:
        return {"ok": False, "error": "the APK file is empty"}
    if size > MAX_APK_BYTES:
        return {"ok": False,
                "error": "the APK is too big (max 200 MB)"}
    name = _safe_name(filename or os.path.basename(src_path))
    # version detect (binary manifest se)
    detected = {}
    try:
        from tools.apk_version import apk_info, file_sha256
        detected = apk_info(src_path) or {}
        sha = file_sha256(src_path)
    except Exception:
        detected = {}
        sha = ""
    try:
        vc = int(version_code) if version_code not in (None, "") else \
            int(detected.get("version_code") or 0)
    except Exception:
        vc = int(detected.get("version_code") or 0)
    vn = str(version_name or detected.get("version_name") or "")
    if not vc:
        return {"ok": False,
                "error": "the version code could not be read from the APK - "
                         "type it in the box"}
    dest_dir = app_dir(app)
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    with _lock:
        try:
            if os.path.abspath(dest) != os.path.abspath(src_path):
                shutil.copyfile(src_path, dest)
        except Exception as e:
            return {"ok": False, "error": "could not store the APK: %s" % e}
        blocks = _block_hashes(dest)
        rec = {
            "app": app,
            "version_code": vc,
            "version_name": vn,
            "notes": str(notes or "")[:2000],
            "mandatory": bool(mandatory),
            "file": dest,
            "file_name": name,
            "size": size,
            "sha256": sha,
            "block_size": BLOCK_SIZE,
            "block_count": len(blocks),
            "blocks": blocks,
            "package": detected.get("package") or APPS[app]["package"],
            "published": _stamp(),
        }
        d = _index()
        d.setdefault("apps", {})
        d["apps"][app] = rec
        # ⚠️ (09-Dec) BUG FIX: index write ka result pehle ignore hota
        #    tha - publish "ok": True bolta tha par APK disk par tha
        #    aur INDEX me entry hi nahi thi -> mobile app ko update
        #    kabhi dikhai nahi deta (admin ko "published" dikhta raha).
        if not _write_index(d):
            return {"ok": False,
                    "error": "the APK was copied but the release index "
                             "could not be saved (storage error)"}
    return {"ok": True, "update": _public(rec), "record": rec}


def remove(app):
    """Published update hata do (app ke liye update nahi milega)."""
    app = _safe_app(app)
    with _lock:
        d = _index()
        rec = (d.get("apps") or {}).get(app) or {}
        p = rec.get("file")
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
        d.setdefault("apps", {})
        d["apps"].pop(app, None)
        # ⚠️ (09-Dec) index write fail par "removed" mat bolo
        if not _write_index(d):
            return {"ok": False,
                    "error": "the release index could not be saved "
                             "(storage error)"}
    return {"ok": True, "removed": app}


def download_path(app, filename):
    """Download ke liye safe path (traversal safe) - ya None."""
    app = _safe_app(app)
    name = _safe_name(filename)
    path = os.path.join(app_dir(app), name)
    try:
        real = os.path.realpath(path)
        base = os.path.realpath(app_dir(app))
        if not real.startswith(base):
            return None
    except Exception:
        return None
    if not os.path.exists(real):
        return None
    return real


def cleanup_tmp(max_age_hours=6):
    """Adhoore upload (partial chunks) hata do - purane ho to.

    Agar upload beech me ruk gaya (network drop) to uska `_tmp/<id>`
    folder disk par reh jata hai. Har naye upload par purane folders
    clean ho jate hain.
    """
    base = os.path.join(UPDATE_DIR, "_tmp")
    removed = 0
    now = time.time()
    try:
        names = os.listdir(base)
    except Exception:
        return 0
    for n in names:
        p = os.path.join(base, n)
        try:
            age = now - os.path.getmtime(p)
        except Exception:
            continue
        if age < max_age_hours * 3600:
            continue
        try:
            shutil.rmtree(p, ignore_errors=True)
            removed += 1
        except Exception:
            pass
    return removed


def list_local(app=None):
    """Folder me maujooda APK files (admin panel me dikhane ke liye)."""
    out = []
    keys = [_safe_app(app)] if app else list(APPS.keys())
    for key in keys:
        d = app_dir(key)
        try:
            names = sorted(os.listdir(d))
        except Exception:
            names = []
        for n in names:
            if not n.lower().endswith(".apk"):
                continue
            p = os.path.join(d, n)
            try:
                out.append({"app": key, "file": n,
                            "size": os.path.getsize(p)})
            except Exception:
                pass
    return out
