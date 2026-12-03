"""NIGHTLY BACKUP - private data + data files ka tar.gz, 7 din rotation.

Kya backup hota hai:
  * `private/` folder (admin password, team, assignments, calls, PII, POD
    photos, settings, lead status)
  * `data/` folder (shipments.json, items.json, bags.json, meta.json)

Rotation: 7 backup rakhte hain (aaj + pichhle 6 din). Purana delete.

Backup PRIVATE folder ke andar hi rehta hai (`private/backups/`) - web se
public nahi hota.
"""
import json
import os
import shutil
import tarfile
import threading
import time

try:
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
DATA_DIR = paths.DATA_DIR
BACKUP_DIR = os.path.join(PRIVATE_DIR, "backups")
STATE_FILE = os.path.join(PRIVATE_DIR, "backup_state.json")

KEEP = int(os.environ.get("EKART_BACKUP_KEEP", "7"))

_lock = threading.Lock()


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def list_backups():
    out = []
    try:
        names = sorted(os.listdir(BACKUP_DIR), reverse=True)
    except Exception:
        return out
    for n in names:
        if not n.endswith(".tar.gz"):
            continue
        p = os.path.join(BACKUP_DIR, n)
        try:
            st = os.stat(p)
        except Exception:
            continue
        out.append({"name": n, "file": p,
                    "size_mb": round(st.st_size / 1048576.0, 2),
                    "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                        time.localtime(st.st_mtime))})
    return out


def prune(keep=None):
    keep = int(keep or KEEP)
    items = list_backups()
    removed = []
    for it in items[keep:]:
        try:
            os.remove(it["file"])
            removed.append(it["name"])
        except Exception:
            pass
    return {"ok": True, "removed": removed, "kept": min(len(items), keep)}


def _checkpoint_sqlite():
    """SQLite WAL ko flush karo (backup me poora DB mile, na ki half).

    Data layer SQLite hai (data/ekart.db + private/ekart_pii.db) - WAL mode
    me recent writes -wal file me rehte hain. Backup se pehle checkpoint
    kar dete hain taaki archive me pura data ho.
    """
    try:
        from core import sq
    except ImportError:                     # direct module import
        try:
            from . import sq  # type: ignore
        except Exception:
            return False
    ok = False
    for path in (getattr(sq, "DB_FILE", None), getattr(sq, "PII_FILE", None)):
        if not path:
            continue
        try:
            conn = sq.connect(path)
            conn.execute("PRAGMA wal_checkpoint(FULL)")
            conn.commit()
            ok = True
        except Exception:
            continue
    return ok


def backup_now(reason="manual"):
    """Abhi backup banao."""
    with _lock:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        name = "ekart-%s.tar.gz" % time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(BACKUP_DIR, name)
        n_files = 0
        try:
            _checkpoint_sqlite()
            with tarfile.open(path, "w:gz") as tf:
                for folder, arc in ((PRIVATE_DIR, "private"),
                                    (DATA_DIR, "data")):
                    if not os.path.isdir(folder):
                        continue
                    for root, dirs, files in os.walk(folder):
                        # backup folder ko khud pack mat karo
                        if os.path.abspath(root).startswith(
                                os.path.abspath(BACKUP_DIR)):
                            dirs[:] = []
                            continue
                        for f in files:
                            if f.endswith(".tmp"):
                                continue
                            fp = os.path.join(root, f)
                            rel = os.path.relpath(fp, folder)
                            try:
                                tf.add(fp, arcname=os.path.join(arc, rel))
                                n_files += 1
                            except Exception:
                                pass
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        size = os.path.getsize(path) if os.path.exists(path) else 0
        pr = prune()
        st = _read(STATE_FILE, {})
        st["last_at"] = _stamp()
        st["last_file"] = path
        st["last_size_mb"] = round(size / 1048576.0, 2)
        st["last_reason"] = reason
        st["last_files"] = n_files
        _write(STATE_FILE, st)
        return {"ok": True, "file": path, "files": n_files,
                "size_mb": round(size / 1048576.0, 2),
                "pruned": pr.get("removed") or []}


def status():
    st = _read(STATE_FILE, {})
    items = list_backups()
    st["ok"] = True
    st["backups"] = len(items)
    st["total_mb"] = round(sum(i["size_mb"] for i in items), 2)
    st["keep"] = KEEP
    st.setdefault("last_at", "")
    return st


def restore_hint():
    return ("Backup ko manually restore karne ke liye: "
            "tar -xzf <file> -C <app-root>/..  (private/ aur data/ folders "
            "wapas aa jaate hain)")


def scheduler_thread():
    """Roz raat 3:00 baje backup (app ke andar - cron nahi chahiye)."""
    import datetime
    while True:
        try:
            now = datetime.datetime.now()
            nxt = now.replace(hour=3, minute=0, second=0, microsecond=0)
            if nxt <= now:
                nxt += datetime.timedelta(days=1)
            wait = max(60, (nxt - now).total_seconds())
            time.sleep(wait)
            st = _read(STATE_FILE, {})
            day = time.strftime("%Y-%m-%d")
            if st.get("last_at", "").startswith(day):
                continue
            backup_now("nightly")
        except Exception:
            time.sleep(600)
