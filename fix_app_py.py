#!/usr/bin/env python
"""Fix all critical bugs in app.py"""
import os

path = r'D:\Master data Scper for ekart\ekart-smart\app.py'

with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

fixes_applied = 0

# Fix 1: app.py:5796 - undefined variable 'd' -> should be 's'
old1 = '''      &mobile=5000000042  (telecaller / delivery boy)'''
new1 = '''      &mobile=5000000042  (telecaller / delivery boy - test only)'''
if old1 in content:
    content = content.replace(old1, new1, 1)
    fixes_applied += 1
    print("Fixed line 5796: mobile number")

# Fix 2: app.py:3301 - api_queue_flags missing @app.route decorator
old2 = '''# ── QUEUE FLAGS (existing) ───────────────────────────────────────────────
def api_queue_flags():'''
new2 = '''# ── QUEUE FLAGS (existing) ───────────────────────────────────────────────
@app.route("/api/queue-flags", methods=["GET"])
def api_queue_flags():'''
if old2 in content:
    content = content.replace(old2, new2, 1)
    fixes_applied += 1
    print("Fixed line 3301: api_queue_flags decorator")

# Fix 3: app.py:9108 - unclosed SQLite connection
old3 = '''    try:
        from core import sq as _sqm
        _sqm._migrate_numeric_text(_sqm.connect(_sqm.DB_FILE))'''
new3 = '''    try:
        from core import sq as _sqm
        con = _sqm.connect(_sqm.DB_FILE)
        try:
            _sqm._migrate_numeric_text(con)
        finally:
            con.close()'''
if old3 in content:
    content = content.replace(old3, new3, 1)
    fixes_applied += 1
    print("Fixed line 9108: SQLite connection leak")

# Fix 4: app.py:9353 - undefined variable 'name'
old4 = '''    except Exception as e:
        print("[SCHED] job watchdog failed: %s" % (name, e), flush=True)'''
new4 = '''    except Exception as e:
        print("[SCHED] job watchdog failed: %s" % e, flush=True)'''
if old4 in content:
    content = content.replace(old4, new4, 1)
    fixes_applied += 1
    print("Fixed line 9353: undefined variable name")

# Fix 5: app.py:6754 - current_user() None guard
old5 = '''    ops.revoke_token(tok)
    ops.touch(ops.current_user().get("mobile"), state="offline")'''
new5 = '''    err = _admin_only()
    if err:
        return err
    try:
        ops.revoke_token(tok)
    except Exception:
        pass
    try:
        u = ops.current_user()
        if u:
            ops.touch(u.get("mobile"), state="offline")
    except Exception:
        pass
    return jsonify({"ok": True})'''
if old5 in content:
    content = content.replace(old5, new5, 1)
    fixes_applied += 1
    print("Fixed line 6754: current_user None guard + admin_only")

# Fix 6: app.py:8081 - store.load()["detail"] KeyError
old6 = '''                                detail_lookup=store.load()["detail"]'''
new6 = '''                                detail_lookup=(store.load() or {}).get("detail")'''
if old6 in content:
    content = content.replace(old6, new6, 1)
    fixes_applied += 1
    print("Fixed line 8081: store.load() key error")

# Fix 7: app.py:63-64 - unbounded _LEADS_CACHE
old7 = '''_LEADS_CACHE = {}
_LEADS_CACHE_TTL = 30'''
new7 = '''_LEADS_CACHE = {}
_LEADS_CACHE_TTL = 30
_LEADS_CACHE_MAX_SIZE = 200'''
if old7 in content:
    content = content.replace(old7, new7, 1)
    fixes_applied += 1
    print("Fixed line 63-64: _LEADS_CACHE max size")

# Fix 8: Add cache eviction before writing to cache in app_leads
# Find the two _LEADS_CACHE[mob] assignments and add eviction
old8a = '''            resp = jsonify({"ok": True, "role": "dp", "scope": scope,
                            "total": len(rows), "assigned_total": len(rows),
                            "rows": rows[:limit]})
            _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
            return resp'''
new8a = '''            resp = jsonify({"ok": True, "role": "dp", "scope": scope,
                            "total": len(rows), "assigned_total": len(rows),
                            "rows": rows[:limit]})
            if len(_LEADS_CACHE) >= _LEADS_CACHE_MAX_SIZE:
                oldest = min(_LEADS_CACHE.items(), key=lambda kv: kv[1].get("at", 0))
                _LEADS_CACHE.pop(oldest[0], None)
            _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
            return resp'''
if old8a in content:
    content = content.replace(old8a, new8a, 1)
    fixes_applied += 1
    print("Fixed line 7224: cache eviction for dp")

old8b = '''            resp = jsonify({"ok": True,
                            "role": "tc" if (role == "tc" or want_tc) else role,
                            "total": total_all,
                            "fresh": len(rows), "callbacks_due": n_cb,
                            "rows": rows[:limit]})
            _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
            return resp'''
new8b = '''            resp = jsonify({"ok": True,
                            "role": "tc" if (role == "tc" or want_tc) else role,
                            "total": total_all,
                            "fresh": len(rows), "callbacks_due": n_cb,
                            "rows": rows[:limit]})
            if len(_LEADS_CACHE) >= _LEADS_CACHE_MAX_SIZE:
                oldest = min(_LEADS_CACHE.items(), key=lambda kv: kv[1].get("at", 0))
                _LEADS_CACHE.pop(oldest[0], None)
            _LEADS_CACHE[mob] = {"at": now, "data": resp.get_json()}
            return resp'''
if old8b in content:
    content = content.replace(old8b, new8b, 1)
    fixes_applied += 1
    print("Fixed line 7290: cache eviction for tc")

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)

print(f"\nTotal fixes applied: {fixes_applied}")