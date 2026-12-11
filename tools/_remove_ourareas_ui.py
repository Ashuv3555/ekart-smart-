"""Remove the OUR AREAS admin UI (nav + section + JS wiring).

Backend / core artifacts (core/ourareas.py, /api/our-areas routes) stay -
only the admin UI is removed (user instruction).

Usage:  python tools/_remove_ourareas_ui.py
"""
import io
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(BASE, "static", "js", "app.js")
HTML = os.path.join(BASE, "templates", "index.html")


def _read(path):
    with io.open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def cut(text, start_marker, end_marker, label):
    i = text.find(start_marker)
    if i < 0:
        print("[SKIP] %s - start marker not found" % label)
        return text, False
    j = text.find(end_marker, i + len(start_marker))
    if j < 0:
        print("[SKIP] %s - end marker not found" % label)
        return text, False
    out = text[:i] + text[j:]
    print("[OK] %s removed (%d chars)" % (label, j - i))
    return out, True


def main():
    js = _read(JS)
    # 1. whole OUR AREAS JS block (functions + badge)
    js, _ = cut(js,
                 "/* ══ OUR AREAS (telecaller pincode areas + item keywords) ═══════════════ */",
                 "/* ══ CALL LOG (live) ═══════════════════════════════════════════════════ */",
                 "OUR AREAS js block")
    # 2. badge load on dashboard boot
    js = js.replace("    try { loadOurAreasBadge(); } catch (e) { /* optional */ }\r\n", "")
    js = js.replace("    try { loadOurAreasBadge(); } catch (e) { /* optional */ }\n", "")
    # 3. view routing
    js = js.replace("  if (v === 'ourareas') loadOurAreas();\r\n", "")
    js = js.replace("  if (v === 'ourareas') loadOurAreas();\n", "")
    # 4. event wiring block
    wiring = """  const oaSave = $('#oaSaveBtn');
  if (oaSave) oaSave.onclick = oaSave;
  const oaClear = $('#oaClearBtn');
  if (oaClear) oaClear.onclick = oaClearForm;
  const oaReload = $('#oaReloadBtn');
  if (oaReload) oaReload.onclick = loadOurAreas;
  const oaApplyAll = $('#oaApplyAllBtn');
  if (oaApplyAll) oaApplyAll.onclick = () => oaApply(null, false);
  const oaDry = $('#oaDryBtn');
  if (oaDry) oaDry.onclick = () => oaApply(null, true);
"""
    if wiring in js:
        js = js.replace(wiring, "")
        print("[OK] OUR AREAS event wiring removed")
    else:
        wiring_lf = wiring.replace("\r\n", "\n")
        if wiring_lf in js:
            js = js.replace(wiring_lf, "")
            print("[OK] OUR AREAS event wiring removed (LF)")
        else:
            print("[SKIP] OUR AREAS event wiring - pattern not found")
    _write(JS, js)

    html = _read(HTML)
    # nav item
    nav = re.compile(r"[ \t]*<button class=\"nav-item\" data-view=\"ourareas\">.*?"
                     r"</button>\r?\n", re.S)
    html2, n = nav.subn("", html)
    if n:
        print("[OK] nav item removed")
        html = html2
    else:
        print("[SKIP] nav item - pattern not found")
    # view section
    html2, n = cut(html,
                   "      <!-- ─── OUR AREAS (telecaller calling areas) ─── -->",
                   "      <!-- ─── ",
                   "OUR AREAS view section")
    if n:
        html = html2
    _write(HTML, html)
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
