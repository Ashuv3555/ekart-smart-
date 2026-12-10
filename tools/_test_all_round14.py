"""ROUND 14 - run ALL test files + selftest, report PASS/FAIL.

Har test ka apna timeout 600s se kam rakha gaya hai (user rule:
har Python/test/probe run <= 600 s).
"""
import io
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(BASE, "tools")

TESTS = [
    "tools/_test_round5_fixes.py",
    "tools/_test_round9.py",
    "tools/_test_round11.py",
    "tools/_test_round12.py",
    "tools/_test_round13.py",
    "tools/_test_round14.py",
    "tools/_test_allbagids_safety.py",
    "tools/_test_allbagids_sync.py",
    "tools/_test_app_scope.py",
    "tools/_test_assign_race.py",
    "tools/_test_auth_hardening.py",
    "tools/_test_flask_smoke.py",
    "tools/_test_ist_time.py",
    "tools/_test_items_orphan.py",
    "tools/_test_pinwatch.py",
    "tools/_test_products_labels.py",
    "tools/_test_purge_guard.py",
    "tools/_test_refresh_status.py",
    "tools/_test_relay_circuit.py",
    "tools/_test_rules_sql_consistency.py",
    "tools/_test_sheet_down.py",
    "tools/_test_sheets_mirror.py",
    "tools/_test_smartsearch_bulk.py",
    "tools/_test_smartsearch_timeout.py",
    "tools/_test_team_cache.py",
    "tools/_test_web504_allbagids.py",
]

PAT = re.compile(r"(FAIL=([0-9]+)|FAIL\s+([0-9]+)|FAILED_FILES=([0-9]+)|"
                 r"\bFAIL\b)", re.I)

failed = []
for rel in TESTS:
    path = os.path.join(BASE, rel.replace("/", os.sep))
    if not os.path.exists(path):
        print("SKIP  %s (missing)" % rel)
        continue
    try:
        p = subprocess.run([sys.executable, path], cwd=BASE, timeout=560,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.stdout.decode("utf-8", "replace")
        code = p.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        code = -9
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-4:]
    m = re.findall(r"FAIL\s*=\s*(\d+)", out)
    fails = int(m[-1]) if m else ("NONZERO" if code else 0)
    if code != 0 or (isinstance(fails, int) and fails > 0):
        failed.append((rel, code, fails))
    print("%-46s exit=%-4s FAIL=%s" % (rel, code, fails))
    for ln in tail:
        print("      | " + ln[:160])

print("")
print("=" * 72)
print("ALL TESTS: files=%d  FAILED_FILES=%d" % (len(TESTS), len(failed)))
for f in failed:
    print("   FAILED: %s (exit=%s FAIL=%s)" % f)
print("=" * 72)
sys.exit(1 if failed else 0)
