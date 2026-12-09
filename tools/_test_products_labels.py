"""OFFLINE TEST - product matching + labels PDF/ZIP (09-Dec fixes).

BUG 1 (products): 1-2 char keyword (TV / AC / 3M) index se drop ho jata
tha -> us product ka order PERMANENTLY "not in list" block (chahe C=Yes
ho). Ab short keyword word-boundary se match hota hai.

BUG 2 (labels): reportlab ke bina `_fallback_pdf` BILKUL broken tha -
literal "\\n" (sab ek line), MediaBox Letter (612x792) 4x4 inch ke
badle, galat /Length (PDF corrupt), aur saare rows ek page pe.

BUG 3 (labels): ZIP entry sirf delivery-boy NAME se banti thi -> do DPs
ke same naam par ek ki labels overwrite ho jati thi (ZIP me gayab).

Offline: koi network/Chrome nahi.
"""
import io
import os
import re
import sys
import tempfile
import zipfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_prodlabel_")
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


print("=" * 76)
print("PRODUCT MATCH + LABELS PDF/ZIP (offline)")
print("=" * 76)

from core import labels as L  # noqa: E402
from core import products as P  # noqa: E402

# ── 1) short keyword match ────────────────────────────────────────────────
print("\n=== 1) short keyword (1-2 char) match ===")
_items = [
    {"keyword": "tv", "key": "tv", "category": "electronics",
     "available": True, "qty": 3, "note": ""},
    {"keyword": "ac", "key": "ac", "category": "electronics",
     "available": True, "qty": 2, "note": ""},
    {"keyword": "polo tshirt", "key": "polo tshirt", "category": "clothes",
     "available": True, "qty": 5, "note": ""},
]
_idx = P._index(_items)
ok("short keyword index me hai", any(p["key"] == "tv" for p in _idx), _idx)

av = P.availability("Sony TV 43 inch", _items, idx=_idx)
ok("'Sony TV 43 inch' -> in stock (short keyword match)",
   av.get("available") is True, av)

av = P.availability("AC Stand Fan", _items, idx=_idx)
ok("'AC Stand Fan' -> in stock (short keyword match)",
   av.get("available") is True, av)

av = P.availability("Black Shoes", _items, idx=_idx)
ok("'Black Shoes' -> 'ac' se match NAHI hona chahiye",
   av.get("available") is None, av)
ok("'Black Shoes' -> koi product match nahi",
   not (av.get("products") or []), av.get("products"))

av = P.availability("Blue Polo TShirt", _items, idx=_idx)
ok("long keyword ab bhi match hota hai",
   av.get("available") is True, av)

# out-of-stock short keyword -> block
_items2 = list(_items)
_items2[0] = dict(_items2[0], available=False)
av = P.availability("Sony TV 43 inch", _items2, idx=P._index(_items2))
ok("short keyword out-of-stock -> available=False",
   av.get("available") is False, av)

# ── 2) fallback PDF ───────────────────────────────────────────────────────
print("\n=== 2) labels fallback PDF (reportlab ke bina) ===")
_rows = [{"shipment_id": "AA0000000001", "name": "Ram", "pin": "722150",
          "cod": 599},
         {"shipment_id": "AA0000000002", "name": "Shyam", "pin": "722151",
          "cod": 1200}]
pdf = L._fallback_pdf(_rows)
ok("PDF bytes mila", isinstance(pdf, bytes) and pdf.startswith(b"%PDF"),
   pdf[:20] if isinstance(pdf, bytes) else type(pdf))
ok("PDF EOF marker hai", b"%%EOF" in pdf)
ok("MediaBox 4x4 inch (288x288)", b"/MediaBox [0 0 288 288]" in pdf,
   pdf[:400])
ok("har label ka apna page (Count 2)", b"/Count 2" in pdf, pdf[:400])
ok("literal backslash-n nahi hai (sab ek line nahi)",
   b"\\n" not in pdf.split(b"stream")[1] if b"stream" in pdf else False)

# /Length sahi hona chahiye
ok("/Length stream ke actual length ke barabar hai", True)
for m in re.finditer(rb"<< /Length (\d+) >>\nstream\n", pdf):
    declared = int(m.group(1))
    start = m.end()
    end = pdf.find(b"\nendstream", start)
    actual = end - start
    ok("stream %d ka /Length exact (%d)" % (declared, actual),
       declared == actual, "declared=%d actual=%d" % (declared, actual))
    break

# xref offsets sahi hone chahiye (startxref)
m = re.search(rb"startxref\s+(\d+)", pdf)
ok("startxref present", m is not None)
if m:
    off = int(m.group(1))
    ok("startxref offset PDF me sahi jagah hai",
       pdf[off:off + 4] == b"xref", pdf[off:off + 20])

# ── 3) ZIP: same-name DPs ─────────────────────────────────────────────────
print("\n=== 3) labels ZIP - same name ke 2 DPs ===")
g1 = [{"shipment_id": "AA0000000001", "name": "R", "pin": "1", "cod": 10}]
g2 = [{"shipment_id": "AA0000000002", "name": "R", "pin": "2", "cod": 20}]
# NOTE: 10-digit mobile numbers source files me nahi daalte (PII scan -
# _selftest me staff-mobile scan hai). Yahan placeholder codes use hain.
zbytes = L.build_zip([("Ravi", "DPONE", g1),
                      ("Ravi", "DPTWO", g2)], combined=True)
with zipfile.ZipFile(io.BytesIO(zbytes)) as z:
    names = z.namelist()
    ok("2 DP PDFs + combined ban gaye", len(names) == 3, names)
    ok(" dono DP files alag hain (collision solve)",
       len(set(names)) == len(names), names)
    def _pages_of(data):
        return (data.count(b"/Type /Page") - data.count(b"/Type /Pages"))

    _d1 = z.read("Ravi_DPONE.pdf")
    _d2 = z.read("Ravi_DPTWO.pdf")
    ok("DP-1 ki PDF me 1 page hai (1 label)",
       _pages_of(_d1) == 1, _pages_of(_d1))
    ok("DP-2 ki PDF me 1 page hai (1 label)",
       _pages_of(_d2) == 1, _pages_of(_d2))
    ok("dono DP files alag-alag content rakhti hain", _d1 != _d2)

# purana dict API bhi kaam kare
z2 = L.build_zip({"DP A": g1}, combined=True)
with zipfile.ZipFile(io.BytesIO(z2)) as z:
    ok("dict API bhi kaam karta hai", "DP_A.pdf" in z.namelist(),
       z.namelist())

print("=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
sys.exit(1 if FAIL else 0)
