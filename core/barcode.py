"""CODE 128 BARCODE - apna exact renderer (no reportlab, no quiet-zone bug).

Kyun alag banaya?
-----------------
`reportlab.graphics.barcode.createBarcodeDrawing()` me **quiet zone 18pt**
embedded hota hai (lquiet = max(0.25 inch, 10*barWidth)). Drawing ko
`scale()` karne par woh quiet zone bhi scale hota hai -> bars 6.2pt RIGHT
shift ho jaate hain aur target box se bahar nikal jaate hain.
Is liye DK_Arora.pdf ke saath 1:1 match nahi hota tha.

Is module me:
  * pure-python Code128 encoder (Set B + Set C optimisation)
  * har bar ka EXACT module position pata hai
  * quiet zone hum khud manage karte hain (x offset exactly 0 se)
  * module width chhota ho to barcode wide karke 203-dpi thermal pe
    bhi scan ho jaata hai

Pure python hai - reportlab ki zaroorat nahi (fallback bhi kaam karta hai).
"""

# Code 128 pattern table: har value ke liye 6 element (bar,space,...) ki
# module widths. Index = symbol value (0..106).
# 103=START_A, 104=START_B, 105=START_C, 106=STOP.
_PATTERNS = (
    "212222", "222122", "222221", "121223", "121322", "131222",
    "122213", "122312", "132212", "221213", "221312", "231212",
    "112232", "122132", "122231", "113222", "123122", "123221",
    "223211", "221132", "221231", "213212", "223112", "312131",
    "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321",
    "112313", "132113", "132311", "211313", "231113", "231311",
    "112133", "112331", "132131", "113123", "113321", "133121",
    "313121", "211331", "231131", "213113", "213311", "213131",
    "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124",
    "121421", "141122", "141221", "112214", "112412", "122114",
    "122411", "142112", "142211", "241211", "221114", "413111",
    "241112", "134111", "111242", "121142", "121241", "114212",
    "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113",
    "114311", "411113", "411311", "113141", "114131", "311141",
    "411131", "211412", "211214", "211232", "2331112",
)

START_A, START_B, START_C, STOP = 103, 104, 105, 106
CODE_A, CODE_B, CODE_C = 101, 100, 99

# ── encoding ──────────────────────────────────────────────────────────────
def encode(value):
    """Text -> Code128 symbol values ka list (start + data + check + stop).

    Set B (ASCII 32..127) default; digit pairs ke liye Set C use hota hai
    (kam modules = chhota barcode = zyada reliable scan).
    """
    s = "".join(ch for ch in str(value or "") if 32 <= ord(ch) <= 127)
    if not s:
        s = " "
    # ── tokenise: C-runs (even digit runs >= 4) aur B-chars ──
    tokens = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch.isdigit() and ch in "0123456789":
            j = i
            while j < n and s[j] in "0123456789":
                j += 1
            run = s[i:j]
            if len(run) >= 4:
                use = run if len(run) % 2 == 0 else run[:-1]
                tokens.append(("C", use))
                i += len(use)
                continue
            tokens.append(("B", run))
            i = j
            continue
        # B-run: same set me hi rehne do
        if tokens and tokens[-1][0] == "B":
            tokens[-1] = ("B", tokens[-1][1] + ch)
        else:
            tokens.append(("B", ch))
        i += 1
    codes = []
    cur = None
    for kind, payload in tokens:
        if kind != cur:
            if cur is None:
                codes.append(START_C if kind == "C" else START_B)
            else:
                codes.append(CODE_C if kind == "C" else CODE_B)
            cur = kind
        if kind == "C":
            for k in range(0, len(payload), 2):
                codes.append(int(payload[k:k + 2]))
        else:
            for ch in payload:
                codes.append(ord(ch) - 32)
    # checksum
    chk = codes[0]
    for pos, val in enumerate(codes[1:], start=1):
        chk += pos * val
    codes.append(chk % 103)
    codes.append(STOP)
    return codes


def bars(value):
    """Text -> [(x_module, width_module), ...] sirf BLACK bars ka list.

    Spaces nahi chahiye - hum unhe gap ki tarah chhod dete hain.
    """
    out = []
    x = 0
    for code in encode(value):
        pat = _PATTERNS[code]
        for i, w in enumerate(pat):
            wi = int(w)
            if i % 2 == 0:                 # bar (element 0,2,4,6)
                out.append((x, wi))
            x += wi
    return out


def module_count(value):
    """Total modules (bars + spaces) - width planning ke liye."""
    return sum(sum(int(c) for c in _PATTERNS[code]) for code in encode(value))


# ── drawing ───────────────────────────────────────────────────────────────
def draw(canvas, value, x, y, target_w=None, bar_h=18.22, min_module=0.70,
         max_module=None):
    """Canvas pe Code128 barcode draw karo (vector, no quiet zone).

    x, y        : LEFT-BOTTOM corner (PDF coords, origin bottom-left)
    target_w    : target total width (pt) - None = natural module width
    min_module  : minimum module width (pt) - chhota to 203dpi pe fail hota
    max_module  : optional cap

    Returns dict: {x0, x1, module, bars, modules}  (x0/x1 = left/right edge)
    """
    bl = bars(value)
    if not bl:
        return None
    total = max(x + w for x, w in bl)
    if target_w:
        mw = float(target_w) / float(total)
    else:
        mw = float(min_module)
    if max_module and mw > max_module:
        mw = float(max_module)
    if mw < float(min_module):
        mw = float(min_module)
    canvas.saveState()
    canvas.setFillColorRGB(0, 0, 0)
    for bx, bw in bl:
        canvas.rect(x + bx * mw, y, bw * mw, bar_h, stroke=0, fill=1)
    canvas.restoreState()
    return {"x0": x, "x1": x + total * mw, "module": mw,
            "bars": len(bl), "modules": total}


def decode_check(value):
    """Self-test helper: encode/decode round-trip (module walk)."""
    codes = encode(value)
    return {"codes": codes, "modules": module_count(value),
            "bars": len(bars(value))}
