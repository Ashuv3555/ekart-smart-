"""Restore the seed dataset (sanitized shipments/items/bags) from git history.

The runtime data files (data/*.json) are untracked + gitignored, so Hostinger's
publish step preserves the server copy (new TMS results survive deploys).
For a fresh clone / new domain, pull the seed dataset out of git history:

    python tools/restore_seed_data.py

Usage:
    python tools/restore_seed_data.py                 # restore all seed files
    python tools/restore_seed_data.py shipments.json  # only one file
"""
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace") if hasattr(
    sys.stdout, "reconfigure") else None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")

# commit jisme sanitized dataset tha (repo PUBLIC hai, PII usme nahi hai)
SEED_COMMIT = "b76fe7f"
SEED_FILES = ("shipments.json", "items.json", "bags.json", "meta.json")


def git_show(commit: str, path: str) -> bytes:
    res = subprocess.run(["git", "-C", ROOT, "show", "%s:%s" % (commit, path)],
                         capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", "replace").strip()[:200])
    return res.stdout


def main() -> int:
    wanted = sys.argv[1:] or list(SEED_FILES)
    os.makedirs(DATA_DIR, exist_ok=True)
    ok = 0
    for name in wanted:
        if name not in SEED_FILES:
            print("skip (unknown seed file): %s" % name)
            continue
        path = os.path.join(DATA_DIR, name)
        try:
            data = git_show(SEED_COMMIT, "data/%s" % name)
        except Exception as ex:
            print("FAIL %-16s %s" % (name, ex))
            continue
        with open(path, "wb") as f:
            f.write(data)
        print("OK   %-16s %d bytes -> %s" % (name, len(data), path))
        ok += 1
    print("\nrestored %d file(s)" % ok)
    if "shipments.json" in wanted:
        print("\nAb SQLite me migrate karo (app ka data layer):")
        print("  python tools/migrate_to_sqlite.py")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
