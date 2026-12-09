"""CUSTOMER LABELS - 4x4 inch thermal (eKart, DK_Arora.pdf format).

Pehle labels `generate_labels.py` se banti thi (Google Sheet 'Print' tab
se, local PC par Chrome headless se PDF). Ab ye app ke andar hai:

  * data LIVE app se (SQLite shipments + private PII detail)
  * delivery boy wise grouping (assignments se)
  * 1 PDF per delivery boy + 1 combined PDF (ZIP download)
  * barcode OFFLINE - reportlab Code128 (koi webfont nahi)

Label layout (DK_Arora.pdf ka 1:1):
  header    eKart brand + delivery pincode
  address   customer name + address + pincode
  shipment  order id + delivery date
  COD       amount (agar hai)
  product   item description
  care      customer care line
  footer    tracking id + barcode + "Delivery Through EKART"

Barcode: reportlab graphics Code128 -> PDF me vector (scan hota hai).
reportlab na ho to bhi PDF banti hai (barcode text fallback).

Use:
    from core import labels
    pdf_bytes = labels.build_pdf(rows, title="...")
    zip_bytes = labels.build_zip(groups)   # {dp_name: rows}
"""
import io
import os
import re
import zipfile
from datetime import datetime

try:
    from core import advance, barcode, leads, ops, paths, sq, store
except ImportError:                     # direct module import
    from . import advance, barcode, leads, ops, paths, sq, store  # type: ignore


# ── PAGE (4 inch = 288 pt) ────────────────────────────────────────────────
PAGE = 288.0                           # 4in x 4in (72 pt/inch)
MARGIN = 8.0

# reportlab optional hai (labels ke liye chahiye, app ke liye nahi)
try:
    from reportlab.graphics.barcode import createBarcodeDrawing
    from reportlab.pdfgen import canvas as rl_canvas
    HAVE_RL = True
except Exception:                       # pragma: no cover
    HAVE_RL = False

# Barcode drawing cache (per tracking id)
_BAR_CACHE = {}

# Label data me se customer PII - sirf PRIVATE file se aata hai
PRIVATE_DIR = paths.PRIVATE_DIR


# ── helpers ───────────────────────────────────────────────────────────────
def esc(s):
    """Text ko plain string me rakho (label PDF me HTML nahi chahiye)."""
    return str(s or "")


def _norm_phone(v):
    d = "".join(c for c in str(v or "") if c.isdigit())
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    return d


def _safe_name(s):
    """File name sanitize (path traversal + special chars block)."""
    s = str(s or "").strip()
    s = re.sub(r'[\\/:*?"<>|]+', "_", s)
    s = re.sub(r"\s+", "_", s)
    # ".." hata do (zip slip / path traversal safety)
    while ".." in s:
        s = s.replace("..", "_")
    s = s.strip("._") or "unassigned"
    return s


def _f(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


# ── DATA: label rows ──────────────────────────────────────────────────────
def _detail(sid):
    """Customer contact (PII) - private SQLite se."""
    try:
        return sq.get_detail(sid) or {}
    except Exception:
        return {}


def _addr_of(d):
    parts = []
    for k in ("address1", "address2", "city", "state"):
        v = (d.get(k) or "").strip()
        if v:
            parts.append(v)
    return ", ".join(parts)


def label_rows(dp=None, ids=None, limit=0, hub=None, status=None,
               with_contact_only=False, exclude_delivered=True,
               bridges=None, all_assigned=False, stats=None,
               confirmed_only=False):
    """Label rows banao (1 label per shipment).

    `dp`       : delivery boy mobile (sirf uske assigned orders)
    `ids`      : explicit tracking IDs (dp ke saath combine hota hai)
    `all_assigned` : True = SAARE assigned orders (kisi bhi DP ke)
    `hub`      : hub filter
    `status`   : status filter (exact, case-insensitive)
    `limit`    : 0 = sab
    `bridges`  : {tracking_id: {bridge, pin}} - label par bridge dikhane ke liye
    `confirmed_only` : True = sirf wo orders jise TELECALLER ne "confirmed"
                       mark kiya hai (app se confirm kiye gaye orders)
    `stats`    : optional dict - {wanted, labels, missing, filtered} bhar
                 jaata hai (UI ko batata hai ki assigned vs labels ka
                 difference kyun hai).
    """
    store.load()
    a = leads.assignments() or {}
    mem = {m["mobile"]: m for m in leads.team()}
    # DP names - team + Delivery_partners sheet (cached, non-blocking)
    try:
        for _mob, _nm in (leads.dp_names() or {}).items():
            if _mob not in mem:
                mem[_mob] = {"mobile": _mob, "name": _nm, "role": "dp"}
            elif not mem[_mob].get("name"):
                mem[_mob]["name"] = _nm
    except Exception:
        pass
    # Telecaller-confirmed orders (app se "confirmed" mark)
    smap = {}
    if confirmed_only:
        try:
            smap = ops.status_map() or {}
        except Exception:
            smap = {}
    wanted = set()
    if dp:
        mob = _norm_phone(dp)
        for sid, rec in a.items():
            if str((rec or {}).get("dp") or "") == mob:
                wanted.add(str(sid))
    if all_assigned:
        for sid, rec in a.items():
            if str((rec or {}).get("dp") or ""):
                wanted.add(str(sid))
    if ids:
        for i in ids:
            i = str(i or "").strip()
            if i:
                wanted.add(i)
    if not wanted:
        if stats is not None:
            try:
                stats.update({"wanted": 0, "labels": 0, "missing": 0,
                              "filtered": 0})
            except Exception:
                pass
        return []
    rows = []
    missing = 0
    filtered = 0
    for sid in sorted(wanted):
        # ⚠️ `get_full` - shipments row na ho to items se pseudo row
        #    (legacy items.json ⊃ shipments.json artifact - 37K orphans).
        s = store.get_full(sid) or {}
        if not s:
            # Assigned hai par na shipment record na item rows
            # (data abhi fetch nahi hua)
            missing += 1
            continue
        st = str(s.get("status") or "")
        # ⚠️ Telecaller-confirmed filter: sirf wo orders jise TC ne
        #    "confirmed" mark kiya hai (app se).
        lead_rec = (smap.get(sid) or {}) if smap else {}
        if confirmed_only and (lead_rec.get("status") or "") != "confirmed":
            filtered += 1
            continue
        if status and st.lower() != str(status).lower():
            filtered += 1
            continue
        if hub and str(s.get("delivery_hub") or "") != str(hub):
            filtered += 1
            continue
        # ⚠️ Delivered / Delivery_Update default se exclude hote hain -
        #    LEKIN user ne explicitly wo status filter me chuna hai to
        #    include karo (warna "Delivered" select karne par 0 labels).
        _stl = st.lower()
        _delivered_status = _stl in ("delivered", "delivery_update")
        _want_delivered = bool(status) and str(status).lower() in (
            "delivered", "delivery_update")
        if exclude_delivered and _delivered_status and not _want_delivered:
            filtered += 1
            continue
        d = _detail(sid)
        if with_contact_only and not (d.get("customer_name")
                                      or d.get("address1")):
            filtered += 1
            continue
        rec_a = a.get(sid) or {}
        dp_mob = str(rec_a.get("dp") or "")
        br = (bridges or {}).get(sid) or {}
        # ⚠️ (08-Dec) Bridge DAY-SCOPED hai (IST midnight ke baad expire).
        #    Label par expired bridge number print karna galat hai.
        if br.get("bridge"):
            try:
                from core import advance as _adv8d
                _bd = str(br.get("date") or "")
                if _bd != _adv8d._today():
                    br = {}
            except Exception:
                pass
        rows.append({
            "shipment_id": sid,
            "name": d.get("customer_name") or "",
            "addr": _addr_of(d),
            "pin": s.get("delivery_pincode") or d.get("pincode") or "",
            "cod": s.get("total_price") or 0,
            "item": s.get("item_names") or "",
            "hub": s.get("delivery_hub") or "",
            "order_id": s.get("order_ids") or "",
            "dp": dp_mob,
            "dp_name": (mem.get(dp_mob) or {}).get("name", dp_mob),
            "status": st,
            "lead_status": lead_rec.get("status") or "",
            "confirmed_by": lead_rec.get("name") or "",
            "confirmed_at": lead_rec.get("at") or "",
            "tc": rec_a.get("tc") or "",
            "bridge": br.get("bridge") or "",
            "bridge_pin": br.get("pin") or "",
            "promise": s.get("customer_promise_date")
            or s.get("logistics_promise_date") or "",
        })
        if limit and len(rows) >= int(limit):
            break
    if stats is not None:
        try:
            stats["wanted"] = len(wanted)
            stats["labels"] = len(rows)
            stats["missing"] = missing
            stats["filtered"] = filtered
        except Exception:
            pass
    return rows


def group_by_dp(rows):
    """rows -> [(dp_name, dp_mobile, rows), ...] (sorted)."""
    groups = {}
    for r in rows:
        key = (r.get("dp_name") or r.get("dp") or "UNASSIGNED",
               r.get("dp") or "")
        groups.setdefault(key, []).append(r)
    out = []
    for (name, mob), rs in groups.items():
        rs.sort(key=lambda x: str(x.get("shipment_id")))
        out.append((name, mob, rs))
    out.sort(key=lambda x: (x[0] == "UNASSIGNED", x[0].lower()))
    return out


# ── BARCODE ───────────────────────────────────────────────────────────────
# DK_Arora.pdf reference (PDF top-down coords):
#   bars x 14.21..96.79 (82.58 wide), y 264.75..282.97 (18.22 tall)
#   tracking id text baseline y 261.33  -> bars ke upar CLEAR gap
#
# ⚠️ reportlab ka `createBarcodeDrawing()` use NAHI karte:
#    usme 18pt ka quiet zone EMBEDDED hota hai jo scale hone par
#    6.2pt ka x-shift de deta hai (bars 14.21 ke bajaye 20.42 pe).
#    Is liye hum apna exact Code128 renderer use karte hain
#    (core/barcode.py) - zero quiet-zone, exact x control.
#
# Module width: reference 0.465pt hai, lekin 203 dpi thermal printer pe
#   0.465pt = sirf 1.31 pixel  -> SCAN FAIL (reference bhi fail hota hai!)
#   Is liye module 0.90pt (2.54 px @203dpi) target karte hain - width
#   badhke barcode reliably scan hota hai.
BAR_X0 = 14.21                 # left edge (PDF x)
BAR_BOTTOM = 288.0 - 282.97    # 5.03 (PDF bottom-up y)
BAR_HEIGHT = 18.22             # bar height (reference)
BAR_TARGET_MODULE = 0.90       # 2.54 px @203 dpi - scan safe
BAR_MIN_MODULE = 0.60          # absolute floor (bahut lamba ID ke liye)
BAR_MAX_W = 150.0              # max total width (x1 <= 164.2)
BAR_QUIET = 6.0                # white space left of bars (quiet zone)

# reportlab drawing fallback (agar apna renderer na chale)
_BAR_CACHE = {}


def _barcode_drawing(code):
    """Fallback: reportlab Code128 drawing (scaled) - old behaviour."""
    code = str(code or "").strip()
    if not code:
        return None
    if code in _BAR_CACHE:
        return _BAR_CACHE[code]
    d = None
    if HAVE_RL:
        try:
            d = createBarcodeDrawing("Code128", value=code, barWidth=1.4,
                                     barHeight=55, humanReadable=False)
            bw = float(d.width or 220)
            bh = float(d.height or 55)
            sc = min(BAR_MAX_W / bw, BAR_HEIGHT / bh)
            if sc < 1.0:
                d.scale(sc, sc)
        except Exception:
            d = None
    _BAR_CACHE[code] = d
    return d


# ── PDF ───────────────────────────────────────────────────────────────────
def _fit(text, size, maxw, font="Helvetica"):
    """Text ko box me fit karo (shrink / truncate)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    t = str(text or "")
    while size > 5 and stringWidth(t, font, size) > maxw:
        size -= 0.5
    if stringWidth(t, font, size) > maxw:
        while t and stringWidth(t + "...", font, size) > maxw:
            t = t[:-1]
        t = t + "..."
    return t, size


def _wrap(c, text, font, size, maxw, maxlines=2):
    """Text ko 2 lines me wrap karo (reportlab nahi chahiye)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    words = str(text or "").split()
    lines = []
    cur = ""
    for w in words:
        t = (cur + " " + w).strip()
        if stringWidth(t, font, size) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= maxlines:
                break
    if cur and len(lines) < maxlines:
        lines.append(cur)
    if len(lines) == maxlines and words:
        last = lines[-1]
        if stringWidth(last + " ...", font, size) > maxw:
            while last and stringWidth(last + "...", font, size) > maxw:
                last = last[:-1]
            lines[-1] = last + "..."
    return lines


def _draw_label(c, r, date_str):
    """Ek 4x4 inch label draw karo (reportlab canvas).

    Layout = DK_Arora.pdf (purane label) ka 1:1:
      header  : eKart (bold) + DELIVERY PINCODE (right)
      box 1   : DELIVER TO -> name + address + delivery pincode
      box 2   : SHIPMENT DETAILS -> ORDER ID | DELIVERY DATE
      COD     : COD AMOUNT Rs. xxx
      box 3   : ITEM DESCRIPTION -> product
      care    : customer care line
      footer  : tracking id + barcode | DELIVERY THROUGH EKART
    """
    from reportlab.lib.colors import black, white
    # DK_Arora.pdf reference geometry (PDF top-down coordinates):
    #   outer border 0.4..287.6
    #   box1 DELIVER TO       y 37.9..92.6
    #   box2 SHIPMENT DETAILS y 96.4..127.9
    #   box3 COD              y 131.6..152.6
    #   box4 ITEM DESCRIPTION y 156.4..237.4
    #   care line             y 240.4..250.7
    #   tracking id           y 255.9..264.4   x 8.2
    #   barcode bars          y 264.8..283.0   x 14.2..96.8
    #   DELIVERY THROUGH EKART y 267.6..274.3  x 196.5
    # Y coordinate PDF top-down hai -> reportlab bottom-up me flip karte hain.
    def _y(top):
        """PDF top-down y -> reportlab bottom-up y."""
        return PAGE - top

    L = 8.6
    W = 270.8
    c.setFillColor(black)
    c.setStrokeColor(black)

    # ── outer border ──
    c.setLineWidth(0.6)
    c.rect(0.4, 0.4, 287.2, 287.2, stroke=1, fill=0)

    # ── header: eKart + delivery pincode ──
    c.setFont("Helvetica-Bold", 15)
    c.drawString(8.2, _y(27.9), "eKart")
    c.setFont("Helvetica", 5.25)
    c.drawRightString(278.8, _y(13.1), "D E L I V E R Y  P I N C O D E")
    c.setFont("Helvetica-Bold", 10.5)
    c.drawRightString(280.0, _y(28.0), str(r.get("pin") or ""))

    # ── BOX 1: DELIVER TO (y 37.9..92.6) ──
    c.setLineWidth(0.7)
    c.rect(L, _y(92.6), W, 92.6 - 37.9, stroke=1, fill=0)
    name = str(r.get("name") or "").strip().upper()
    c.setFont("Helvetica-Bold", 5.25)
    c.drawString(15.0, _y(49.6), "D E L I V E R  T O")
    if name:
        t, sz = _fit(name, 9.75, W - 14, "Helvetica-Bold")
        c.setFont("Helvetica-Bold", sz)
        c.drawString(15.0, _y(65.3), t)
    else:
        c.setFont("Helvetica-Oblique", 8)
        c.drawString(15.0, _y(65.3), "Customer name not available")
    addr = r.get("addr") or ""
    addr_lines = _wrap(c, addr, "Helvetica", 7.5, W - 14, maxlines=2)
    if not addr_lines:
        addr_lines = ["Address not available"]
    c.setFont("Helvetica", 7.5)
    # ⚠️ Address 2 lines ho to unhe thoda upar rakho, warna 2nd line
    #    "Delivery Pincode" line se overlap karti hai (live me dikha).
    #    1-line address ke liye reference (DK_Arora) positions bilkul same.
    if len(addr_lines) >= 2:
        a_y0, a_y1 = 74.5, 82.5
        p_y = 90.0
    else:
        a_y0, a_y1 = 75.8, 75.8
        p_y = 88.3
    for i, ln in enumerate(addr_lines):
        c.drawString(15.0, _y(a_y0 + i * (a_y1 - a_y0)), ln)
    c.setFont("Helvetica-Bold", 6.75)
    c.drawString(15.0, _y(p_y),
                 "Delivery Pincode: %s" % (r.get("pin") or ""))

    # ── BOX 2: SHIPMENT DETAILS (y 96.4..127.9) ──
    c.rect(L, _y(127.9), W, 127.9 - 96.4, stroke=1, fill=0)
    c.setFont("Helvetica-Bold", 5.25)
    c.drawString(15.0, _y(108.1), "S H I P M E N T  D E T A I L S")
    c.setFont("Helvetica-Bold", 5.25)
    c.drawString(15.0, _y(115.9), "O R D E R  I D")
    c.drawString(147.8, _y(115.9), "D E L I V E R Y  D A T E")
    oi, _os = _fit(str(r.get("order_id") or "-"), 6.75, 125, "Helvetica-Bold")
    c.setFont("Helvetica-Bold", 6.75)
    c.drawString(15.0, _y(123.7), oi)
    dtext = str(r.get("promise") or date_str)
    dt, _ds = _fit(dtext, 6.75, 125, "Helvetica-Bold")
    c.drawString(147.8, _y(123.7), dt)

    # ── BOX 3: COD AMOUNT (y 131.6..152.6) ──
    c.rect(L, _y(152.6), W, 152.6 - 131.6, stroke=1, fill=0)
    cod = _f(r.get("cod"))
    c.setFont("Helvetica", 5.25)
    c.drawString(16.5, _y(145.1), "C O D  A M O U N T")
    if cod > 0:
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(66.8, _y(149.5),
                     "Rs. %s" % ("%.2f" % cod).rstrip("0").rstrip("."))

    # ── BOX 4: ITEM DESCRIPTION (y 156.4..237.4) ──
    c.rect(L, _y(237.4), W, 237.4 - 156.4, stroke=1, fill=0)
    c.setFont("Helvetica-Bold", 5.25)
    c.drawString(15.0, _y(168.1), "I T E M  D E S C R I P T I O N")
    item = r.get("item") or "-"
    item_lines = _wrap(c, item, "Helvetica", 7.5, W - 14, maxlines=6)
    c.setFont("Helvetica", 7.5)
    for i, ln in enumerate(item_lines):
        c.drawString(15.0, _y(178.6 + i * 9.5), ln)

    # ── customer care line (y 240.4..250.7) ──
    care = ("Customer Care: For any queries on Product or return request, "
            "reach out to our customer care at 6233312341 "
            "(Mon-Sat : 10 AM - 7PM )")
    care_lines = _wrap(c, care, "Helvetica-Bold", 4.5, W - 6, maxlines=2)
    c.setFont("Helvetica-Bold", 4.5)
    for i, ln in enumerate(care_lines):
        c.drawString(8.6, _y(245.5 + i * 5.3), ln)

    # ── footer: tracking id + barcode (y 255.9..283.0) ──
    tid = str(r.get("shipment_id") or "")
    c.setFont("Helvetica-Bold", 6)
    # ⚠️ tracking id baseline reference = 261.33 (top-down) -> bars
    #    (264.75) se upar CLEAR rehta hai. Pehle 264.4 tha -> bars me
    #    text intrude karta tha (scan fail).
    c.drawString(8.2, _y(261.33), tid)
    # bridge + PIN (dial-ready) - tracking id ke RIGHT side, same line
    if r.get("bridge"):
        bdisp = "%s%s" % (r.get("bridge"),
                          ("," + str(r.get("bridge_pin")) if r.get("bridge_pin")
                           else ""))
        c.setFont("Helvetica-Bold", 5.4)
        c.drawRightString(279.7, _y(261.33), "Bridge: %s" % bdisp)
    c.setFont("Helvetica-Bold", 6)
    c.drawRightString(279.7, _y(273.0), "DELIVERY THROUGH EKART")
    # barcode (vector Code128) - bottom-left, tracking id ke neeche
    _bar_ok = False
    try:
        # target width: module 0.90pt rakho, but total width BAR_MAX_W se
        # zyada na ho (x1 <= 164.2 - "DELIVERY THROUGH EKART" se pehle)
        _mods = barcode.module_count(tid) if tid else 0
        _tw = min(BAR_MAX_W, _mods * BAR_TARGET_MODULE) if _mods else None
        _info = barcode.draw(c, tid, BAR_X0, BAR_BOTTOM,
                             target_w=_tw, bar_h=BAR_HEIGHT,
                             min_module=BAR_MIN_MODULE)
        _bar_ok = bool(_info)
    except Exception as e:
        print("[LABELS] barcode draw failed (%s): %s"
              % (tid, e), flush=True)
    if not _bar_ok:
        # fallback: reportlab drawing (purana behaviour)
        d = _barcode_drawing(tid)
        if d is not None:
            try:
                d.drawOn(c, 14.2, _y(283.0))
            except Exception as e:
                print("[LABELS] barcode fallback failed (%s): %s"
                      % (tid, e), flush=True)
        else:
            c.setFont("Courier-Bold", 7)
            c.drawString(14.2, _y(280.0), tid)
    c.showPage()


def build_pdf(rows, title="eKart Labels", date_str=None):
    """rows -> PDF bytes (4x4 inch, ek label per page).

    reportlab na ho to ek plain-text PDF ban jaata hai (fallback).
    """
    rows = rows or []
    date_str = date_str or datetime.now().strftime("%d-%m-%Y")
    if not HAVE_RL:
        return _fallback_pdf(rows)
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(PAGE, PAGE))
    c.setTitle(str(title or "eKart Labels"))
    for r in rows:
        try:
            _draw_label(c, r, date_str)
        except Exception as e:
            print("[LABELS] draw failed (%s): %s"
                  % (r.get("shipment_id"), e), flush=True)
    try:
        c.save()
    except Exception:
        pass
    return buf.getvalue()


def _pdf_escape(s):
    """PDF string literal ke liye escape (latin-1 safe)."""
    s = str(s or "")
    s = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in s)


def _fallback_pdf(rows):
    """reportlab ke bina bhi ek VALID PDF (4x4 inch, ek label per page).

    ⚠️ (09-Dec) pehle ye PDF bilkul broken tha:
       * `txt = "\\n".join(lines)` -> literal backslash-n (saare labels
         EK line pe print hote the, "\\n" text dikhta)
       * MediaBox 612x792 (US Letter) -> 4x4 inch thermal label nahi
       * /Length galat (len+40 vs asli len+32) -> readers stream ko
         corrupt maankar endstream/endobj ko data samajhte the
       * saare rows EK hi page pe (koi label nahi, ek list)
    Ab: 288x288 pt (= 4x4 inch), har label ka apna page, exact /Length.
    """
    rows = rows or []
    if not rows:
        rows = [{"shipment_id": "-"}]
    objs = {}
    page_nums = []
    obj_num = 4
    for _r in rows:
        page_nums.append((obj_num, obj_num + 1))
        obj_num += 2
    kids = " ".join("%d 0 R" % p[0] for p in page_nums)
    objs[1] = "<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = "<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(rows))
    objs[3] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, r in enumerate(rows):
        pn, cn = page_nums[i]
        lines = [
            "eKart Labels",
            "%s | %s | %s | Rs %s" % (r.get("shipment_id") or "-",
                                      r.get("name") or "-",
                                      r.get("pin") or "-",
                                      r.get("cod") or 0),
        ]
        ops = ["BT", "/F1 9 Tf"]
        y = 250.0
        for ln in lines:
            # har line alag Tm (text matrix) pe - newline escape nahi
            ops.append("1 0 0 1 12 %.1f Tm (%s) Tj" % (y, _pdf_escape(ln)))
            y -= 14.0
        ops.append("ET")
        stream = "\n".join(ops)
        objs[pn] = ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 288 288] "
                    "/Resources << /Font << /F1 3 0 R >> >> "
                    "/Contents %d 0 R >>" % cn)
        objs[cn] = ("<< /Length %d >>\nstream\n%s\nendstream"
                    % (len(stream), stream))
    out = "%PDF-1.4\n"
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += "%d 0 obj\n%s\nendobj\n" % (num, objs[num])
    xref = len(out)
    total = max(objs) + 1
    out += "xref\n0 %d\n" % total
    out += "0000000000 65535 f \n"
    for num in range(1, total):
        out += "%010d 00000 n \n" % offsets.get(num, 0)
    out += ("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (total, xref))
    return out.encode("latin-1", "replace")


def build_zip(groups, combined=True, date_str=None):
    """groups -> ZIP bytes (1 PDF per DP + optional combined).

    `groups` - dict {dp_name: rows} YA list of (name, mobile, rows).

    ⚠️ (09-Dec) pehle ZIP entry sirf NAME se banti thi. Do delivery
       boys ke same naam hone par (jaise "Ravi") doosri DP ki labels
       OVERWRITE ho jati thi -> us DP ki labels ZIP me gayab! Ab
       collision par mobile add hota hai (aur phir bhi collision ho
       to number).
    """
    date_str = date_str or datetime.now().strftime("%d-%m-%Y")
    items = []
    if isinstance(groups, dict):
        for name, rows in groups.items():
            items.append((name, "", rows))
    else:
        for g in groups or []:
            if isinstance(g, (list, tuple)):
                if len(g) >= 3:
                    items.append((g[0], g[1], g[2]))
                elif len(g) == 2:
                    items.append((g[0], "", g[1]))
            else:
                items.append((str(g), "", []))
    # naam ki duplicate count (collision detect)
    counts = {}
    for name, _mob, _rows in items:
        b = _safe_name(name or "UNASSIGNED").lower()
        counts[b] = counts.get(b, 0) + 1
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        all_rows = []
        used = set()
        for name, mob, rows in items:
            rows = rows or []
            all_rows.extend(rows)
            base = _safe_name(name or "UNASSIGNED")
            if counts.get(base.lower(), 0) > 1 and mob:
                base = "%s_%s" % (base, _safe_name(mob))
            fn = "%s.pdf" % base
            n = 1
            while fn.lower() in used:
                n += 1
                fn = "%s_%d.pdf" % (base, n)
            used.add(fn.lower())
            data = build_pdf(rows, title="eKart Labels - %s" % name,
                             date_str=date_str)
            z.writestr(fn, data)
        if combined and all_rows:
            data = build_pdf(all_rows, title="eKart Labels - ALL",
                             date_str=date_str)
            z.writestr("ALL_LABELS.pdf", data)
    return buf.getvalue()


def label_filename(dp_name=""):
    return "eKart_labels_%s.pdf" % _safe_name(dp_name or "ALL")
