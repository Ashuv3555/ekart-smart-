"""OFFLINE TEST - Team import from cached sheet snapshot (09-Dec).

⚠️ Koi real Google Sheet call NAHI - local snapshot file use hoti hai.
   Real Chrome / Telegram nahi.

Checks:
  1. sheet_team_cache() -> mobile + name + active (PASSWORD nahi)
  2. import_team_from_cache() sirf CHUNE hue logon ko import karta hai
  3. role assign hota hai (dp/tc/both)
  4. existing member ka role OVERWRITE nahi hota
  5. inactive log skip hote hain
  6. cache file na ho -> clear error
"""
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_teamcache_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


from core import leads  # noqa: E402

SNAP = os.path.join(TMP, "label_sheet_cache.json")
rows = [["UserId", "Password", "Name", "Active"],
        ["1111111111", "secret1", "Alpha DP", "yes"],
        ["2222222222", "secret2", "Beta TC", "yes"],
        ["3333333333", "secret3", "Gamma Old", "no"],
        ["", "", "", ""],
        ["4444444444", "secret4", "Delta DP", "YES"]]
with open(SNAP, "w", encoding="utf-8") as f:
    json.dump({"updated": "2026-12-06 11:26:33", "login": rows}, f)

print("=" * 70)
print("TEAM CACHE IMPORT - offline test")
print("=" * 70)

# ── 1. snapshot read ─────────────────────────────────────────────────────
snap = leads.sheet_team_cache()
ok("cache read ok", snap.get("ok") is True, snap.get("error"))
ok("4 people listed", len(snap.get("rows") or []) == 4, snap.get("rows"))
ok("active flag parsed",
   [r["active"] for r in snap["rows"]] == [True, True, False, True],
   snap.get("rows"))
ok("names parsed", snap["rows"][0]["name"] == "Alpha DP", snap["rows"][0])
ok("PASSWORD leak nahi hua",
   "secret1" not in json.dumps(snap), "password leaked!")
ok("updated timestamp returned", bool(snap.get("updated")), snap)

# ── 2. selective import (only ticked) ────────────────────────────────────
r = leads.import_team_from_cache(["1111111111"], role="dp")
ok("import ok", r.get("ok") is True, r)
ok("1 member added", r.get("added") == 1, r)
mem = leads.team()
ok("team has 1 member", len(mem) == 1, mem)
ok("member is the chosen one", mem[0]["mobile"] == "1111111111", mem)
ok("role applied", mem[0]["role"] == "dp", mem)
ok("name applied", mem[0]["name"] == "Alpha DP", mem)

# ── 3. import more + role change for new one ─────────────────────────────
r2 = leads.import_team_from_cache(["2222222222", "4444444444"], role="tc")
ok("2 more added", r2.get("added") == 2, r2)
mem = {m["mobile"]: m for m in leads.team()}
ok("team has 3 members", len(mem) == 3, list(mem))
ok("2nd member role = tc", mem["2222222222"]["role"] == "tc", mem)
ok("inactive (3333333333) skipped", "3333333333" not in mem, list(mem))

# ── 4. existing member ka role OVERWRITE nahi hota ───────────────────────
r3 = leads.import_team_from_cache(["1111111111"], role="tc")
mem = {m["mobile"]: m for m in leads.team()}
ok("existing role not overwritten", mem["1111111111"]["role"] == "dp", mem)
ok("no duplicate added", len(mem) == 3, list(mem))

# ── 5. invalid role -> dp default ────────────────────────────────────────
r4 = leads.import_team_from_cache(["4444444444"], role="weird")
ok("invalid role rejected -> dp", r4.get("role") == "dp", r4)

# ── 6. cache file missing -> clear error ─────────────────────────────────
os.remove(SNAP)
snap2 = leads.sheet_team_cache()
ok("no cache -> ok=False", snap2.get("ok") is False, snap2)
r5 = leads.import_team_from_cache(["1111111111"])
ok("no cache -> import error", r5.get("ok") is False, r5)
ok("no cache -> team intact", len(leads.team()) == 3, leads.team())

print("=" * 70)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
