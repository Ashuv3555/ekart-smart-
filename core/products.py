"""PRODUCT AVAILABILITY - Master Data sheet ke `products` tab se.

Sheet layout (products tab):
    A = Keyword    - product ka search keyword (ek cell me kai ho sakte hain)
    B = Category   - category / group
    C = yes/no     - "yes" = hamare paas stock me hai, "no" = nahi hai
                     (koi doosri value jaise "need" = unclear / stock mangwao)
    D = Quantity   - per order kitne pieces (optional - admin bhar sakta hai)

Is module ka kaam:
  * products tab ko cache karna (private file) - har request me sheet hit
    na ho (free hosting + slow sheet API),
  * order ke item names se match karke batana ki wo product available hai
    ya nahi,
  * "available only" filter - sirf wahi orders jinke saare products stock
    me hain.

⚠️ Sheet se padhna OPTIONAL hai - agar credentials / internet nahi hai to
   purana cache use hota hai (data kabhi kho nahi jata).
"""
import json
import os
import re
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE_DIR = paths.PRIVATE_DIR
CACHE_FILE = os.path.join(PRIVATE_DIR, "products_cache.json")
TAB_NAME = "products"
# cache kitne der tak fresh maana jaye (6 ghante)
TTL = int(os.environ.get("EKART_PRODUCTS_TTL", str(6 * 3600)))

_lock = threading.RLock()
_mem = {"items": None, "at": 0.0, "error": ""}


# ── file helpers ─────────────────────────────────────────────────────────
def _read_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _write_cache(d, replace=False):
    """Cache write - KABHI khali list se purana cache mat mita do.

    ⚠️ Google API 503 deta hai - ek failed read pe cache 0 items ho gaya
       tha aur saare available products GHAB gaye. Ab empty/short list
       likhne se pehle purana cache merge kiya jata hai.
    """
    items = list((d or {}).get("items") or [])
    if not items:
        return False
    if not replace:
        prev = _read_cache().get("items") or []
        if prev and len(items) < len(prev):
            items, _dropped = _merge_items(items, prev)
    data = dict(d or {})
    data["items"] = items
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = CACHE_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CACHE_FILE)
        return True
    except Exception:
        return False


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


# ── parsing ──────────────────────────────────────────────────────────────
def _split_keywords(raw):
    """Ek cell me kai keywords ho sakte hain (comma / slash / pipe)."""
    t = str(raw or "").strip()
    if not t:
        return []
    parts = re.split(r"[,/|;\n\t]+", t)
    out = []
    for p in parts:
        p = p.strip()
        if p:
            out.append(p)
    return out or [t]


def _yes(value):
    """C column: yes -> True, no -> False, baaki -> None (unknown)."""
    v = _norm(value)
    if not v:
        return None
    if v in ("yes", "y", "true", "1", "available", "avail", "in stock",
             "in_stock", "stock"):
        return True
    if v in ("no", "n", "false", "0", "unavailable", "not available",
             "out of stock", "outofstock"):
        return False
    return None


def _qty(value):
    """D column - number ho to int, warna None (free text allowed)."""
    t = str(value or "").strip()
    if not t:
        return None
    m = re.search(r"\d+", t)
    if not m:
        return None
    try:
        return int(m.group(0))
    except Exception:
        return None


def _parse_rows(rows):
    """Sheet rows -> product records."""
    if not rows:
        return []
    hdr = [str(c or "").strip().lower() for c in (rows[0] or [])]
    # header pehchano - "(Keyword)" / "Keyword" / "Product"
    h0 = hdr[0] if hdr else ""
    is_header = ("keyword" in h0 or "product" in h0 or
                 "keyword" in " ".join(hdr))
    # column dhoondo jisme "qty" / "quantity" / "stock" likha ho
    qty_col = None
    note_col = None
    if is_header:
        for i, h in enumerate(hdr):
            if h and ("qty" in h or "quantity" in h or h == "stock"
                      or h.startswith("stock ")):
                qty_col = i
            elif h and h not in ("keyword", "category", "yes", "no", "",
                                 "(keyword)", "(category)"):
                note_col = i
        # default: column D = quantity (sirf numeric values hi lenge)
        if qty_col is None and len(hdr) > 3:
            qty_col = 3
        if note_col is not None and note_col == qty_col:
            note_col = None
    body = rows[1:] if is_header else rows
    out = []
    seen = set()
    for r in body:
        if not r:
            continue
        kw_raw = r[0] if len(r) > 0 else ""
        kws = _split_keywords(kw_raw)
        if not kws:
            continue
        cat = (r[1].strip() if len(r) > 1 and r[1] else "")
        av = _yes(r[2] if len(r) > 2 else "")
        q = None
        if qty_col is not None and len(r) > qty_col:
            q = _qty(r[qty_col])
        note = ""
        if note_col is not None and len(r) > note_col and r[note_col]:
            note = str(r[note_col]).strip()
        for kw in kws:
            key = _norm(kw)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({"keyword": kw, "key": key, "category": cat,
                        "available": av, "qty": q, "note": note})
    return out


# ── sheet read ───────────────────────────────────────────────────────────
def _sheet_client(timeout=0):
    """Google Sheet client (credentials private me ya app root me).

    ⚠️ `timeout` - dedicated client banaya jata hai (shared `leads._sheet()`
       client ka timeout nahi badla jata - dusre threads ko affect na ho).
       Google ke values GET kabhi 200+ second me jawab deta hai, is liye
       products ke liye LONGER timeout chahiye.

    Returns (spreadsheet, worksheet, client).
    """
    from core import leads
    if not leads.sheet_available():
        raise RuntimeError("Google Sheet credentials nahi mili "
                           "(EKART_SHEET_CREDENTIALS / credentials_python.json)")
    if timeout:
        import gspread
        from google.oauth2.service_account import Credentials
        creds_path = leads._creds_path()
        creds = Credentials.from_service_account_file(
            creds_path, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        gc = gspread.authorize(creds)
        try:
            gc.set_timeout(int(timeout))
        except Exception:
            try:
                gc.http_client.set_timeout(int(timeout))
            except Exception:
                pass
        sid = os.environ.get("EKART_SHEET_ID", leads.DEFAULT_SHEET_ID)
        sh = gc.open_by_key(sid)
        return sh, sh.worksheet(TAB_NAME), gc
    sh = leads._sheet()
    return sh, sh.worksheet(TAB_NAME), None


def _accepts_timeout(ws):
    """gspread >= 6 me get_values(range, timeout=...) support hai."""
    try:
        import inspect
        sig = inspect.signature(ws.get_values)
        return "timeout" in sig.parameters
    except Exception:
        return False


def _read_tab(ws, rows_hint=1100, chunk=25, timeout=30, attempts=3,
              deadline=None, gc=None, big_timeout=0):
    """products tab padho - robust (Google API 500/503 / timeout deta hai).

    Strategy:
      1) EK bada range (A1:F<rows>) - agar chala to sab data ek call me.
         ⚠️ Iske liye LONG timeout chahiye (big_timeout) - Google kabhi
            200+ second me jawab deta hai, 30s pe to hamesha fail hoga.
      2) warna CHUNKED fallback (25 rows per call + retry).

    ⚠️ Chunked fallback me jo chunks SUCCESS hue unka data RAKHA jata hai -
       ek failed chunk poori list nahi dubara maarata. `partial=True`
       return hota hai taaki UI warning dikha sake (list adhoori hai).

    ⚠️ `deadline` (time.time() absolute) - total time budget. Google API
       poora down ho to 44 chunks x 3 attempts x 30s = 1+ ghanta ho jaata
       aur background thread busy rehta hai. Budget khatam hone par jo
       mila wo return kar dete hain.

    Returns (rows, warn, partial, failed_ranges).
    """
    last_err = ""
    # sheet ki asli row-count (agar pata ho) - usse aage padhne ka matlab
    # nahi, warna beech me khaali chunk milne par data chhoot jaata hai.
    try:
        sheet_rows = int(getattr(ws, "row_count", 0) or 0)
    except Exception:
        sheet_rows = 0
    # ⚠️ (09-Dec) TRUNCATION detect: sheet me rows_hint se zyada rows
    #    hain to hamari read TRUNCATED hai (purani list ka merge zaroori
    #    hai warna products gayab ho jayenge). Bina is check ke ek
    #    complete-but-chhoti read par "len(items) < len(prev)" wala
    #    merge DELETE ko bhi resurrect kar deta tha.
    truncated = bool(sheet_rows and sheet_rows > rows_hint)
    # 1) ek hi bada range - LONG timeout (poora data ek call me)
    btmo = int(big_timeout or max(timeout * 4, 120))
    if gc is not None:
        try:
            gc.set_timeout(btmo)
        except Exception:
            pass
    for rng in ("A1:F%d" % rows_hint, "A1:D%d" % rows_hint):
        try:
            v = ws.get_values(rng)
            if v:
                return v, "", truncated, []
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
            if deadline and time.time() > deadline:
                return [], last_err, True, []
    # 2) chunked fallback - successful chunks ka data accumulate hota hai
    rows = []
    got_any = False
    failed = []
    if gc is not None:
        try:
            gc.set_timeout(int(timeout))
        except Exception:
            pass
    last_row = min(rows_hint, sheet_rows) if sheet_rows else rows_hint
    # har chunk call ka timeout - chhota rakho taaki budget me zyada
    # chunks try ho sakein (ek hung call poora budget khaali kar deti hai)
    ctmo = min(timeout, 20)
    has_to = _accepts_timeout(ws)
    for a in range(1, last_row + 1, chunk):
        b = min(a + chunk - 1, last_row)
        rng = "A%d:F%d" % (a, b)
        v = None
        for attempt in range(attempts):
            if deadline and time.time() > deadline:
                last_err = (last_err or "time budget khatam") + " (budget)"
                break
            try:
                v = ws.get_values(rng, timeout=ctmo) if has_to \
                    else ws.get_values(rng)
                break
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
                time.sleep(1.5 * (attempt + 1))
        if v:
            got_any = True
            rows.extend(v)
        else:
            failed.append(rng)              # ye chunk nahi mila - aage badho
        if b >= last_row:
            break                           # sheet khatam
    if got_any:
        return rows, last_err, bool(failed) or truncated, failed
    return [], last_err, True, failed


def _merge_items(primary, secondary):
    """Do product lists ko MILA do (keyword key se).

    ⚠️ `primary` ki PRIORITY hai - nayi sheet read primary hoti hai taaki
       uska availability/qty purane cache ko override kare. `secondary`
    (purana cache) se wo products bhi bachate hain jo nayi (partial) read
    me nahi aaye - warna list har baar chhoti hoti jaayegi.

    Returns (merged_list, dropped_count).
    """
    out = []
    seen = set()
    for p in (primary or []):
        k = p.get("key") or ""
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(p)
    kept = len(out)
    for p in (secondary or []):
        k = p.get("key") or ""
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(p)
    return out, max(0, len(secondary or []) - kept)


def refresh(timeout=90, rows_hint=1100, merge=True, budget=None):
    """products tab padho + cache update karo.

    `timeout`  - ek CHUNK call ka timeout (seconds)
    `budget`   - poore refresh ka total time budget (seconds). Default
                 `timeout` se compute hota hai (chunked fallback ke liye
                 zyada dete hain, warna background thread 1+ ghanta busy
                 rehta hai jab Google API down ho).

    ⚠️ Big range (poora tab ek call) ke liye LONGER timeout use hota hai
       (big_timeout) - Google kabhi 200+ second me jawab deta hai, 30s
       pe to hamesha "ReadTimeout" milta hai aur data kabhi nahi aata.

    Returns {"ok":bool, "count":int, "error":str}.
    """
    if str(os.environ.get("EKART_PRODUCTS_OFFLINE") or "").lower() in (
            "1", "true", "yes"):
        # offline mode (selftest / no-network) - sheet ko chhoo mat
        return {"ok": False, "count": 0, "error": "offline mode"}
    tmo = int(os.environ.get("EKART_PRODUCTS_TIMEOUT", str(timeout or 45)))
    big_tmo = int(os.environ.get("EKART_PRODUCTS_BIG_TIMEOUT",
                                 str(max(tmo * 4, 180))))
    total = int(budget if budget is not None else max(tmo * 3, 180))
    deadline = time.time() + total
    try:
        _sh, ws, gc = _sheet_client(timeout=big_tmo)
        rows, warn, partial, failed = _read_tab(ws, rows_hint=rows_hint,
                                                timeout=tmo,
                                                deadline=deadline,
                                                gc=gc,
                                                big_timeout=big_tmo)
        items = _parse_rows(rows)
        if not items:
            return {"ok": False, "count": 0,
                    "error": "products tab empty ya padha nahi ja sake "
                             "(%s)" % (warn or "no rows")}
        merged = items
        if merge:
            # Adhoora (partial) read se purane products GHAB nahi hone
            # chahiye - nayi list ko purani ke saath merge karte hain.
            # (naya data primary - purana sirf bache hue products deta hai)
            #
            # ⚠️ (09-Dec) BUG FIX: pehle `partial or len(items) < len(prev)`
            # tha. Complete read me bhi chhoti list par merge ho jata tha
            # -> admin ne jo product DELETE kiya tha wo CACHE se wapas
            # aa jata tha (purane available=True ke saath) -> out-of-stock
            # product phir se delivery boy ko assign ho jata tha!
            # Ab merge SIRF partial (adhoori) read par hota hai -
            # complete read me deletion ko ch hone dena hai.
            prev = _read_cache().get("items") or []
            if prev and partial:
                merged, _dropped = _merge_items(items, prev)
        data = {"items": merged, "updated": isttime.stamp(),
                "at": time.time(), "rows": len(rows),
                "partial": bool(partial)}
        if failed:
            data["failed_chunks"] = failed[:40]
        _write_cache(data, replace=not partial)
        with _lock:
            _mem["items"] = merged
            _mem["at"] = time.time()
            _mem["error"] = ""
        # ⚠️ (12-Dec round-23) NAYA keyword / stock status turant use ho -
        #    stockgate ka 120-second index cache PURANA ho sakta hai
        #    (warna naya keyword 2 min tak match hi nahi hota).
        try:
            from core import stockgate as _sg
            _sg._IDX_CACHE["at"] = 0.0
            _sg._IDX_CACHE["items"] = None
            _sg._IDX_CACHE["idx"] = None
        except Exception:
            pass
        return {"ok": True, "count": len(merged), "error": "",
                "partial": bool(partial), "failed_chunks": len(failed),
                "read_items": len(items)}
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, str(e)[:160])
        with _lock:
            _mem["error"] = err
        return {"ok": False, "count": 0, "error": err}


# ── public API ───────────────────────────────────────────────────────────
_refreshing = {"busy": False}


def refresh_async():
    """Background me refresh (request block NAHI hota)."""
    with _lock:
        if _refreshing.get("busy"):
            return False
        _refreshing["busy"] = True

    def _run():
        try:
            refresh()
        except Exception:
            pass
        finally:
            with _lock:
                _refreshing["busy"] = False

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True


def is_refreshing():
    """Background refresh chal raha hai? (stock-recovery wait karta hai)"""
    with _lock:
        return bool(_refreshing.get("busy"))


def products(max_age=None):
    """Product list - SIRF cache se (koi network call nahi).

    ⚠️ Web request me sheet read BLOCK nahi karna (nginx 60s timeout).
       Cache khaali/stale ho to background me refresh chalu hota hai;
       admin ke button (/api/products/refresh) se turant refresh hota hai.
    """
    with _lock:
        items = _mem.get("items")
        at = float(_mem.get("at") or 0)
    if items is None:
        d = _read_cache()
        items = d.get("items") or []
        at = float(d.get("at") or 0)
        with _lock:
            _mem["items"] = items or None
            _mem["at"] = at
    # ⚠️ (10-Dec) USER RULE: stock / product list = ONE-TIME access.
    #    Pehle cache stale hone par (6 ghante TTL) har call background
    #    me sheet padh raha tha. Ab refresh SIRF admin ke explicit
    #    button se (/api/products/refresh) hota hai - app har request
    #    par Google Sheet ko chhoo nahi.
    return list(items or [])


def status():
    """Cache ki health - UI me dikhane ke liye."""
    d = _read_cache()
    items = products()
    age = time.time() - float(d.get("at") or 0) if d.get("at") else None
    return {"ok": True,
            "count": len(items),
            "updated": d.get("updated") or "",
            "age_min": round(age / 60.0, 1) if age else None,
            "stale": bool(age and age > TTL),
            "partial": bool(d.get("partial")),
            "available": sum(1 for p in items if p.get("available") is True),
            "not_available": sum(1 for p in items if p.get("available") is False),
            "unknown": sum(1 for p in items if p.get("available") is None),
            "error": _mem.get("error") or "",
            "tab": TAB_NAME}


def _index(items):
    """Match index - lambe keyword pehle.

    ⚠️ (09-Dec) BUG FIX: pehle `len(k) >= 3` filter tha - 1-2 char
       keyword (jaise "TV", "AC", "3M") INDEX me hi nahi jata tha ->
       `match()` use hi nahi kar pata tha -> `availability()` = None ->
       order PERMANENTLY block (not_in_list) - chahe us product ka
       C column "Yes" ho! Ab short keywords bhi index me hain, par
       `match()` me WORD-BOUNDARY se match hote hain (substring se
       "ac" -> "black" me bhi match ho jata - galat!).
    """
    idx = []
    for p in items:
        k = p.get("key") or ""
        if k:                      # chhote keyword bhi include (see match)
            idx.append(p)
    idx.sort(key=lambda p: -len(p.get("key") or ""))
    return idx


def _word_match(k, t):
    """Short keyword ko word-boundary se match karo.

    "ac" -> "black" me match NAHI hona chahiye (sirf "ac stand" me).
    """
    try:
        pat = r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(k)
        return re.search(pat, t) is not None
    except Exception:
        return False


def match(item_text, items=None, idx=None):
    """Item names string se matching products.

    Returns [{"keyword":..., "category":..., "available":..., "qty":...}]

    `idx` - pehle se banaya hua index pass karo (6,000+ rows me har row
    ke liye sort dobara karna slow tha).
    """
    t = _norm(item_text)
    if not t:
        return []
    out = []
    seen = set()
    its = idx if idx is not None else _index(
        items if items is not None else products())
    for p in its:
        k = p.get("key") or ""
        if not k or k in seen:
            continue
        if len(k) < 3:
            # short keyword - substring match bahut noisy hai
            # ("ac" -> "black" me bhi match). Word-boundary use karo.
            if not _word_match(k, t):
                continue
        elif k not in t:
            continue
        seen.add(k)
        out.append(p)
    return out


def availability(item_text, items=None, idx=None):
    """Order ka item-names -> availability summary.

    {"available": True|False|None, "products": [...], "qty": int|None}
      available = True   -> sab matched products stock me hain
      available = False  -> koi matched product stock me nahi
      available = None   -> koi match hi nahi (ya unclear)

    ⚠️ (10-Dec round-14) MANUAL STOCK (core/stock.py) HIGHEST PRIORITY
       hai - user ka apna stock entry sheet snapshot se ZYADA fresh hai.
       Isse Item Search / dispatch panels bhi manual stock ke saath sync
       rehte hain (end-to-end stock linkage).
    """
    try:
        from core import stock as _mstock
        _mv = _mstock.availability(item_text or "")
        if _mv.get("row"):
            _row = _mv["row"]
            return {
                "available": _mv.get("available"),
                "products": [{"keyword": (_mv.get("matched_keyword")
                                         or _row.get("keyword")),
                              "key": (_mv.get("matched_keyword")
                                      or _row.get("keyword")),
                              "keywords": _row.get("keywords") or [],
                              "category": "manual stock",
                              "available": _mv.get("available"),
                              "qty": _mv.get("qty"),
                              "note": "manual"}],
                "qty": _mv.get("qty"),
                "remaining": _mv.get("remaining"),
                "label": ("available" if _mv.get("available") is True else
                          "not available" if _mv.get("available") is False else
                          "check stock"),
            }
    except Exception:
        pass
    its = items if items is not None else products()
    ms = match(item_text, its, idx=idx)
    if not ms:
        return {"available": None, "products": [], "qty": None,
                "label": "not in product list"}
    vals = [m.get("available") for m in ms]
    if any(v is False for v in vals):
        av = False
    elif all(v is True for v in vals):
        av = True
    else:
        av = None
    q = None
    for m in ms:
        if m.get("qty") is not None:
            q = m["qty"] if q is None else max(q, m["qty"])
    label = ("available" if av is True else
             "not available" if av is False else "check stock")
    return {"available": av, "products": ms, "qty": q, "label": label}


def annotate(rows, items=None, key="item_names"):
    """Rows list me availability columns add karo (in-place).

    rows   : list of dict (har row me item_names/item hota hai)
    items  : product list (None = cache se)
    key    : row ka field jisme item names hain
    """
    its = items if items is not None else products()
    for r in rows:
        try:
            a = availability(r.get(key) or r.get("item") or "", its)
            r["stock_status"] = a["label"]
            r["stock_available"] = ("yes" if a["available"] is True else
                                    "no" if a["available"] is False else "")
            r["stock_products"] = ", ".join(
                p.get("keyword") or "" for p in a["products"])[:300]
            r["stock_qty"] = a["qty"] if a["qty"] is not None else ""
        except Exception:
            try:
                r["stock_status"] = ""
                r["stock_available"] = ""
                r["stock_products"] = ""
                r["stock_qty"] = ""
            except Exception:
                pass
    return rows


def only_available(rows, items=None, key="item_names"):
    """Sirf wahi rows jinke saare products available hain."""
    its = items if items is not None else products()
    out = []
    for r in rows:
        a = availability(r.get(key) or r.get("item") or "", its)
        if a["available"] is True:
            out.append(r)
    return out
