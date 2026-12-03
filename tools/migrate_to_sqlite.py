"""MIGRATE TO SQLITE - ek baar ka tool.

Pehle saara data JSON files me tha:
    data/shipments.json     (68k rows, 80 MB)
    data/items.json         (110k rows, 35 MB)
    private/detail_pii.json (customer contact - PII)

Ye script unhe SQLite DB me daal deta hai:
    data/ekart.db         shipments + items
    private/ekart_pii.db  customer contact (PII, web root ke bahar)

Kyun: JSON ko RAM me load karne me ~400 MB lagta tha aur Hostinger par
app MemoryError pe "0 shipments" dikha deti thi. SQLite me data RAM me
rehta hi nahi - app hamesha light rehta hai.

Usage (server par):
    .venv/bin/python tools/migrate_to_sqlite.py            # migrate
    .venv/bin/python tools/migrate_to_sqlite.py --verify   # counts check
    .venv/bin/python tools/migrate_to_sqlite.py --json-backup

⚠️ App ko RESTART mat karo jab tak ye script complete na ho - naya data
DB me aata hai, purana JSON file tab tak source of truth bana rehta hai.
"""
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("EKART_DATA_DIR", os.path.join(ROOT, "data"))

from core import paths, sq      # noqa: E402

DATA_DIR = paths.DATA_DIR
PRIVATE_DIR = paths.PRIVATE_DIR


def log(msg):
    print("[MIGRATE] %s" % msg, flush=True)


def verify():
    st = sq.db_stats()
    log("db file      : %s" % st["db_file"])
    log("pii file     : %s" % st["pii_file"])
    log("shipments    : %d" % st["shipments"])
    log("items        : %d" % st["items"])
    log("details      : %d" % st["details"])
    log("db size (MB) : %s" % st["db_mb"])
    return st


def migrate():
    t0 = time.time()
    sq.init()
    log("database ready: %s" % sq.DB_FILE)
    sp = os.path.join(DATA_DIR, "shipments.json")
    ip = os.path.join(DATA_DIR, "items.json")
    have = sq.shipment_count()
    if have:
        log("already migrated - %d shipments in DB" % have)
    else:
        if os.path.exists(sp):
            log("reading shipments.json ...")
            with open(sp, encoding="utf-8") as f:
                doc = json.load(f)
            rows = doc.get("shipments") or []
            log("shipments in JSON: %d" % len(rows))
            for r in rows:
                sq.apply_status_rules(r)
            res = sq.upsert_shipments(rows)
            log("shipments in DB   : %d (new %d / updated %d)"
                % (sq.shipment_count(), res.get("new", 0),
                   res.get("updated", 0)))
            del rows, doc
        if os.path.exists(ip):
            log("reading items.json ...")
            with open(ip, encoding="utf-8") as f:
                idoc = json.load(f)
            its = idoc.get("items") or []
            log("items in JSON: %d" % len(its))
            for it in its:
                sq.apply_status_rules(it)
            sq.upsert_items(its)
            log("items in DB   : %d" % sq.item_count())
            del its, idoc
    n = sq.pii_migrate_from_json(log=log)
    if n:
        log("customer details migrated: %d" % n)
    n2 = sq.rebuild_contact_flags()
    if n2:
        log("contact flags rebuilt: %d" % n2)
    meta = sq.meta_stats()
    try:
        with open(os.path.join(DATA_DIR, "meta.json"), "w",
                  encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    log("done in %.1f s" % (time.time() - t0))
    verify()


def sync_missing():
    """JSON me jo naye rows hain (DB me nahi) - sirf wahi insert karo.

    DB me maujooda rows kabhi overwrite nahi hote (naya data DB ka hai).
    """
    sp = os.path.join(DATA_DIR, "shipments.json")
    ip = os.path.join(DATA_DIR, "items.json")
    have = set(sq.shipment_ids())
    added = 0
    if os.path.exists(sp):
        try:
            with open(sp, encoding="utf-8") as f:
                doc = json.load(f)
            rows = [r for r in (doc.get("shipments") or [])
                    if r.get("shipment_id") and r["shipment_id"] not in have]
            log("sync: %d new shipment row(s) JSON se" % len(rows))
            for r in rows:
                sq.apply_status_rules(r)
            if rows:
                sq.upsert_shipments(rows)
                added = len(rows)
        except Exception as e:
            log("sync shipments failed: %s" % e)
    if os.path.exists(ip):
        try:
            with open(ip, encoding="utf-8") as f:
                idoc = json.load(f)
            its = idoc.get("items") or []
            log("sync: %d item row(s) JSON se" % len(its))
            for it in its:
                sq.apply_status_rules(it)
            if its:
                sq.upsert_items(its)
        except Exception as e:
            log("sync items failed: %s" % e)
    log("sync done - %d shipment(s) added" % added)
    verify()


def backup_json():
    """Purane JSON files ko private/backups me bacha lo (safety)."""
    out_dir = os.path.join(PRIVATE_DIR, "backups", "json_%s"
                           % time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out_dir, exist_ok=True)
    n = 0
    for name in ("shipments.json", "items.json", "bags.json", "meta.json"):
        src = os.path.join(DATA_DIR, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(out_dir, name))
            n += 1
    p = os.path.join(PRIVATE_DIR, "detail_pii.json")
    if os.path.exists(p):
        shutil.copy2(p, os.path.join(out_dir, "detail_pii.json"))
        n += 1
    log("backed up %d file(s) to %s" % (n, out_dir))
    return out_dir


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--verify":
        sq.init()
        verify()
    elif arg == "--json-backup":
        backup_json()
    elif arg == "--sync":
        sq.init()
        sync_missing()
    else:
        migrate()
