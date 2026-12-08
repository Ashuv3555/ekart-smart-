"""BACKGROUND EXCEL EXPORT - bade Excel files ke liye.

Problem: Excel report me 68k shipments + 110k items hote hain. File banane
me 40-60 second lagte hain, aur nginx ka hard timeout 60 second hai - to
download beech me hi fail ho jata tha.

Solution: bada export background thread me ban jata hai (private/exports/),
user ko progress dikhta hai aur jab file ready hoti hai tab download hota
hai. Chhota export (< 20,000 rows) turant synchronous bhej diya jata hai.

⚠️ Excel me PII nahi jaata - sirf public shipment columns.
"""
import os
import shutil
import threading
import time
import uuid

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

EXPORT_DIR = os.path.join(paths.PRIVATE_DIR, "exports")
MAX_AGE_H = 6                        # purani files 6 ghante baad delete
MAX_FILES = 10                       # sirf aakhri 10 files rakho

_lock = threading.Lock()
_jobs = {}


def _new_id():
    return uuid.uuid4().hex[:12]


def _clean_old():
    """Purani export files hata do (disk full na ho)."""
    try:
        files = []
        for fn in os.listdir(EXPORT_DIR):
            p = os.path.join(EXPORT_DIR, fn)
            if not os.path.isfile(p):
                continue
            try:
                age = time.time() - os.path.getmtime(p)
            except Exception:
                continue
            if age > MAX_AGE_H * 3600:
                try:
                    os.remove(p)
                except Exception:
                    pass
            else:
                files.append((os.path.getmtime(p), p))
        files.sort(reverse=True)
        for _mtime, p in files[MAX_FILES:]:
            try:
                os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


def job(job_id):
    """Job ka state (None agar nahi mila)."""
    with _lock:
        j = _jobs.get(job_id)
        return dict(j) if j else None


def start(filters=None, filename=None):
    """Background Excel export start karo.

    filters : store.query_iter() ke arguments (dict)
    """
    from core import exporter, store

    os.makedirs(EXPORT_DIR, exist_ok=True)
    jid = _new_id()
    name = filename or ("ekart-smart-%s.xlsx"
                        % time.strftime("%Y%m%d-%H%M%S"))
    path = os.path.join(EXPORT_DIR, name)
    with _lock:
        _jobs[jid] = {"id": jid, "status": "running", "file": name,
                      "rows": 0, "error": "", "started": isttime.stamp(),
                      "finished": ""}
    th = threading.Thread(target=_run, args=(jid, path, filters or {}),
                          daemon=True)
    th.start()
    return {"ok": True, "job_id": jid, "file": name,
            "message": "Excel report is being prepared. It will download "
                       "automatically when it is ready."}


def _run(job_id, path, filters):
    from core import exporter, store
    try:
        rows = store.query_iter(**filters)
        data, _name = exporter.to_xlsx(rows)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        with _lock:
            _jobs[job_id].update({"status": "done", "finished": isttime.stamp(),
                                  "size": len(data)})
        _clean_old()
    except Exception as e:                       # noqa: BLE001
        try:
            if os.path.exists(path + ".part"):
                os.remove(path + ".part")
        except Exception:
            pass
        with _lock:
            _jobs[job_id].update({"status": "error",
                                  "error": "%s: %s" % (type(e).__name__, e),
                                  "finished": isttime.stamp()})


def file_path(name):
    """Sirf apne export folder ka file path (path traversal safe)."""
    name = os.path.basename(str(name or ""))
    if not name.lower().endswith(".xlsx"):
        return None
    p = os.path.join(EXPORT_DIR, name)
    try:
        if os.path.isfile(p):
            return p
    except Exception:
        pass
    return None
