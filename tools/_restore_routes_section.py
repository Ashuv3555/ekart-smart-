"""Restore the `view-routes` section that was accidentally removed from
templates/index.html by the OUR AREAS UI removal script.

Usage: python tools/_restore_routes_section.py
"""
import io
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "templates", "index.html")

START = '      <section class="view hidden" id="view-routes">'
END_MARK = "      </section>\n"


def main():
    orig = subprocess.check_output(
        ["git", "show", "HEAD:templates/index.html"], cwd=BASE)
    orig = orig.decode("utf-8")
    i = orig.find(START)
    if i < 0:
        print("[FAIL] HEAD me view-routes section nahi mila")
        return 1
    j = orig.find(END_MARK, i)
    if j < 0:
        print("[FAIL] view-routes closing nahi mila")
        return 1
    block = orig[i:j + len(END_MARK)]

    with io.open(HTML, "r", encoding="utf-8", newline="") as f:
        cur = f.read()
    if 'id="view-routes"' in cur:
        print("[SKIP] view-routes already present")
        return 0
    anchor = "      <!-- ─── AUTOMATIC ADVANCE FILTER ─── -->"
    if anchor not in cur:
        anchor = "      <!-- ─── AUTOMATIC ADVANCE FILTER"
        k = cur.find(anchor)
        if k < 0:
            print("[FAIL] anchor nahi mila")
            return 1
        k = cur.find("\n", k) + 1
    else:
        k = cur.find(anchor)
    out = cur[:k] + block + cur[k:]
    with io.open(HTML, "w", encoding="utf-8", newline="") as f:
        f.write(out)
    print("[OK] view-routes section restore (%d chars)" % len(block))
    return 0


if __name__ == "__main__":
    sys.exit(main())
