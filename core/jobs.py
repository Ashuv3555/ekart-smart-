"""BACKGROUND JOBS - long searches ko HTTP request ke bahar chalao.

Kyun zaroori hai:
  Hostinger ke nginx front proxy ka hard timeout 60 second hai. Ek bada
  single search (hundreds of tracking IDs, har ek ka detail call) 60s se
  zyada leta hai - pehle wahi request 504/307 par mar jaati thi.

Pattern:
  POST /api/jobs/<kind>   -> {"job_id": "..."}   (foran return)
  GET  /api/jobs/<id>     -> {"state","done","total","result","error"}

Job memory me hota hai (app restart par job chala jata hai - user dobara
search kar sakta hai).
"""
import threading
import time
import uuid

_jobs = {}
_lock = threading.Lock()
_MAX_AGE = 3600          # 1 ghante purane jobs hata do
_MAX_JOBS = 200
_cancel = {}             # job_id -> threading.Event() for stop/cancel support


class CancelledError(Exception):
    """Raised when a job is cancelled by the admin."""
    pass


def _prune():
    now = time.time()
    dead = []
    for jid, rec in _jobs.items():
        if (rec.get("finished") and now - rec["finished"] > _MAX_AGE):
            dead.append(jid)
    for jid in dead:
        _jobs.pop(jid, None)
    # limit: sabse purane finished jobs pehle
    if len(_jobs) > _MAX_JOBS:
        done = sorted((r for r in _jobs.values() if r.get("finished")),
                      key=lambda r: r["finished"])
        for rec in done[:len(_jobs) - _MAX_JOBS]:
            _jobs.pop(rec["id"], None)


def start(fn, kind="job", meta=None):
    """Background me `fn(progress)` chalao. `fn` ko progress(done,total,msg)
    milta hai aur uska return value job ka result ban jaata hai."""
    job_id = uuid.uuid4().hex[:12]
    rec = {"id": job_id, "kind": kind, "state": "running",
           "done": 0, "total": 0, "message": "",
           "started": time.time(), "finished": 0,
           "result": None, "error": None, "meta": meta or {}}
    with _lock:
        _jobs[job_id] = rec
        _prune()

    def runner():
        job_id_local = job_id  # capture for closure
        try:
            def progress(done=0, total=0, message=""):
                with _lock:
                    rec["done"] = done
                    rec["total"] = total
                    if message:
                        rec["message"] = message
                # ⚠️ Check cancel flag - if admin stopped this job, abort
                if is_cancelled(job_id_local):
                    raise CancelledError("job stopped by admin")
            out = fn(progress)
            with _lock:
                rec["result"] = out
                rec["state"] = "done"
                rec["finished"] = time.time()
            _note("job", "job %s DONE (%s)" % (kind, job_id),
                  kind_=kind, job=job_id,
                  elapsed=round(time.time() - rec.get("started", time.time()), 1))
        except CancelledError:
            with _lock:
                rec["state"] = "cancelled"
                rec["finished"] = time.time()
            _note("job", "job %s CANCELLED (%s)" % (kind, job_id),
                  kind_=kind, job=job_id)
        except Exception as e:
            with _lock:
                rec["state"] = "error"
                rec["error"] = "%s: %s" % (type(e).__name__, e)
                rec["finished"] = time.time()
            _note("error", "job %s FAILED (%s)" % (kind, e),
                  kind_=kind, job=job_id)

    threading.Thread(target=runner, daemon=True).start()
    _note("job", "job %s started" % kind, kind_=kind, job=job_id)
    return job_id


def _note(kind, msg, **fields):
    """Activity log (core/actlog) - fail hone se job nahi rukna chahiye."""
    try:
        from core import actlog
        actlog.note_event(kind, msg, **fields)
    except Exception:
        pass


def cancel(job_id):
    """Mark a running job for cancellation. Returns True if job exists."""
    with _lock:
        rec = _jobs.get(job_id)
        if not rec:
            return False
        if rec.get("state") != "running":
            return False
        evt = _cancel.get(job_id)
        if evt is None:
            evt = threading.Event()
            _cancel[job_id] = evt
        evt.set()
        rec["state"] = "cancelling"
        rec["message"] = (rec.get("message") or "") + " [stopping]"
    return True


def is_cancelled(job_id):
    """Check if a job has been marked for cancellation."""
    evt = _cancel.get(job_id)
    return bool(evt and evt.is_set())


def get(job_id):
    with _lock:
        rec = _jobs.get(job_id)
        if not rec:
            return None
        out = dict(rec)
    # Clean up cancel event for finished jobs
    if out.get("state") in ("done", "error", "cancelling"):
        _cancel.pop(out.get("id"), None)
    elapsed = (out.get("finished") or time.time()) - out.get("started", time.time())
    out["elapsed"] = round(elapsed, 1)
    return out


def list_jobs():
    with _lock:
        return [{"id": r["id"], "kind": r["kind"], "state": r["state"],
                 "done": r["done"], "total": r["total"],
                 "started": r["started"], "finished": r["finished"],
                 "error": r["error"]}
                for r in sorted(_jobs.values(),
                                key=lambda r: -r.get("started", 0))]
