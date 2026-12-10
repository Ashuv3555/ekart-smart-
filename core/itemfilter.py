"""ADVANCED FILTER - Item Search (products) ke liye.

Ek hi jagah filter + sort ka logic - taaki:
  * `/api/item-list`      (list + pager)
  * `/api/item-list/resolve` (select-all / preview)
  * `/api/item-list/delete`  (filter ke basis par delete)

sab SAME filter use karein. Pehle inka logic alag-alag tha aur
"in stock only" filter PAGINATION ke BAAD lagta tha - sirf current page
ka data filter hota tha (50 rows me se 7 dikhte the, total galat).

Filter params (query string ya JSON body dono me same):
  kw          multi-keyword AND      "shoe, black"
  q           plain text search
  stock       any | yes | no | unknown | not_in_list
  min_count   shipment count minimum
  max_count   shipment count maximum
  min_cod     COD minimum
  max_cod     COD maximum
  hub         hub name me substring
  grp         item group me substring
  min_variants  name-variant count minimum
  excl        comma list - ye words wale products EXCLUDE
  incl        comma list - sirf ye products (key/title me substring)
  phrase      EXACT phrase - poora string item NAME me hona chahiye
              (e.g. "Diabetic Patches" -> sirf wahi items)
  sort        count_desc | count_asc | cod_desc | cod_asc
              | title_asc | title_desc

⚠️ (10-Dec round-13) BUG FIX: `kw` pehle apply() me KABHI use nahi hota
   tha - sirf chip me dikhta tha. Isliye web ka ITEM SEARCH box kuch filter
   hi nahi karta tha. Ab:
     * kw     -> multi-keyword AND (har keyword POORA WORD item NAME me)
     * phrase -> ek exact phrase (spaces ke saath) NAME me
   Multi-word keyword (space wala) naturally exact phrase behave karta hai.

⚠️ (10-Dec round-14) WHOLE WORD / PHRASE matching (core/phrasematch.py):
   user rule - "keyword poora aana chahiye, alag-alag uske letters nahi
   lene hain". Ab:
     "diabetic"           -> "Diabetic Patches" MATCH, "Prediabetic" NO
     "detox foot patches" -> "Detox Foot Patches (Pack of 2)" MATCH
"""
import re

from core import phrasematch

# ── filter defaults ─────────────────────────────────────────────────────────
DEFAULTS = {
    "kw": "", "q": "", "stock": "any",
    "min_count": 1, "max_count": "", "min_cod": "", "max_cod": "",
    "hub": "", "grp": "", "min_variants": "",
    "excl": "", "incl": "", "phrase": "", "sort": "count_desc",
}

STOCK_OPTIONS = ("any", "yes", "no", "unknown", "not_in_list")
SORT_OPTIONS = ("count_desc", "count_asc", "cod_desc", "cod_asc",
                "title_asc", "title_desc")


def _int(v, default=0):
    try:
        if v is None or v == "":
            return default
        return int(float(str(v).strip()))
    except Exception:
        return default


def _num(v, default=None):
    try:
        if v is None or v == "":
            return default
        return float(str(v).strip())
    except Exception:
        return default


def _words(raw):
    """Comma/semicolon/new-line separated list -> list of words.

    ⚠️ LIST ko bhi accept karta hai - `norm_filter()` idempotent hona
       chahiye (apply() usko dobara call karta hai). Warna `excl=[]` ->
       "[]" -> "[]" string ban jaata tha aur SAARE rows filter ho jaate the.
    """
    out = []
    if isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        parts = re.split(r"[,;\n\r|]+", str(raw or ""))
    for part in parts:
        w = str(part or "").strip().lower()
        if w and w not in out:
            out.append(w)
    return out


def norm_filter(f):
    """Raw params (dict / MultiDict) -> normalized filter dict.

    ⚠️ IDEMPOTENT hona chahiye - `apply()` aur `summary()` dono isko dobara
       call karte hain. Isliye list values (excl / incl) ko kabhi string me
       convert nahi karna - warna `[]` -> "[]" ban jaata tha aur saare rows
       filter ho jaate the.
    """
    f = f or {}

    def g(k, default=""):
        try:
            v = f.get(k)
        except Exception:
            v = None
        if v is None:
            return default
        if isinstance(v, (list, tuple, set)):
            return default
        return str(v).strip()

    def gl(k):
        """Raw (list-safe) value."""
        try:
            v = f.get(k)
        except Exception:
            v = None
        if v is None:
            return ""
        return v

    stock = g("stock", "any").lower()
    if stock not in STOCK_OPTIONS:
        stock = "any"
    sort = g("sort", "count_desc").lower()
    if sort not in SORT_OPTIONS:
        sort = "count_desc"
    min_count = _int(g("min_count", 1), 1)
    if min_count < 0:
        min_count = 0
    return {
        "kw": g("kw"),
        "q": g("q"),
        "stock": stock,
        "min_count": min_count,
        "max_count": _int(g("max_count", ""), 0) if g("max_count", "") != "" else 0,
        "min_cod": _num(g("min_cod", ""), None),
        "max_cod": _num(g("max_cod", ""), None),
        "hub": g("hub").lower(),
        "grp": g("grp").lower(),
        "min_variants": _int(g("min_variants", ""), 0)
        if g("min_variants", "") != "" else 0,
        "excl": _words(gl("excl")),
        "incl": _words(gl("incl")),
        "phrase": re.sub(r"\s+", " ", g("phrase")).lower(),
        "sort": sort,
    }


def _row_text(r):
    """Row ka searchable text (key + title + variants)."""
    parts = [str(r.get("key") or ""), str(r.get("title") or "")]
    for v in (r.get("variants") or []):
        if isinstance(v, dict):
            parts.append(str(v.get("name") or ""))
        else:
            parts.append(str(v))
    return " ".join(parts).lower()


def _name_haystack(r):
    """Item ke ASLI names (jo TMS me likhe hain) + title.

    ⚠️ Normalized `key` include nahi - user ko EXACT name chahiye
       ("Diabetic Patches" jaisa likha hai).
    """
    parts = [str(r.get("title") or "")]
    for v in (r.get("variants") or []):
        if isinstance(v, dict):
            parts.append(str(v.get("name") or ""))
        else:
            parts.append(str(v))
    return " | ".join(parts).lower()


def _stock_bucket(r):
    """'yes' | 'no' | 'unknown' | 'not_in_list'"""
    av = str(r.get("stock_available") or "")
    if av == "yes":
        return "yes"
    if av == "no":
        return "no"
    st = str(r.get("stock_status") or "")
    if st == "not in product list":
        return "not_in_list"
    return "unknown"


def apply(rows, f):
    """rows + filter -> filtered + sorted rows (list of dict, same objects)."""
    nf = norm_filter(f)
    out = []
    for r in rows:
        # ── stock ────────────────────────────────────────────────────────
        if nf["stock"] != "any":
            if _stock_bucket(r) != nf["stock"]:
                continue
        # ── shipment count range ─────────────────────────────────────────
        cnt = _int(r.get("count"), 0)
        if nf["min_count"] and cnt < nf["min_count"]:
            continue
        if nf["max_count"] and cnt > nf["max_count"]:
            continue
        # ── COD range ────────────────────────────────────────────────────
        cod = _num(r.get("cod"), 0.0) or 0.0
        if nf["min_cod"] is not None and cod < nf["min_cod"]:
            continue
        if nf["max_cod"] is not None and cod > nf["max_cod"]:
            continue
        # ── hub ──────────────────────────────────────────────────────────
        if nf["hub"]:
            hubs = r.get("hubs") or []
            names = []
            for h in hubs:
                names.append(str(h[0] if isinstance(h, (list, tuple)) else h))
            if not any(nf["hub"] in n.lower() for n in names):
                continue
        # ── item group ───────────────────────────────────────────────────
        if nf["grp"]:
            gs = r.get("groups") or []
            names = []
            for g in gs:
                names.append(str(g[0] if isinstance(g, (list, tuple)) else g))
            if not any(nf["grp"] in n.lower() for n in names):
                continue
        # ── variants ─────────────────────────────────────────────────────
        if nf["min_variants"]:
            if len(r.get("variants") or []) < nf["min_variants"]:
                continue
        # ── exclude words ────────────────────────────────────────────────
        if nf["excl"]:
            hay = _row_text(r)
            if any(w in hay for w in nf["excl"]):
                continue
        # ── include list (sirf ye) ───────────────────────────────────────
        if nf["incl"]:
            hay = _row_text(r)
            if not any(w in hay for w in nf["incl"]):
                continue
        # ── plain text search ────────────────────────────────────────────
        if nf["q"]:
            if nf["q"].lower() not in _row_text(r):
                continue
        # ── KEYWORD search (multi-keyword AND) ───────────────────────────
        # ⚠️ (10-Dec round-13) pehle YEH apply hi nahi hota tha - ITEM
        #    SEARCH box kuch filter nahi karta tha.
        if nf["kw"]:
            hay = _name_haystack(r)
            # ⚠️ `nf["kw"]` STRING hai - iterate karne se per-character
            #    match hota tha. List me split karo (comma/semicolon se).
            kws = _words(nf["kw"])
            # ⚠️ (10-Dec round-14) WHOLE WORD / PHRASE match - "diabetic"
            #    sirf "Diabetic Patches" me match kare, "Prediabetic" me
            #    NAHI (user rule: "alag-alag uske letters nahi lene").
            if kws and not all(phrasematch.hit(hay, k) for k in kws):
                continue
        # ── EXACT PHRASE ──────────────────────────────────────────────────
        if nf["phrase"]:
            # whole-phrase match (letters nahi, poora phrase)
            if not phrasematch.hit(_name_haystack(r), nf["phrase"]):
                continue
        out.append(r)
    # ── sort ────────────────────────────────────────────────────────────
    s = nf["sort"]
    if s == "count_asc":
        out.sort(key=lambda r: (_int(r.get("count"), 0),
                                str(r.get("title") or "").lower()))
    elif s == "cod_desc":
        out.sort(key=lambda r: (-(_num(r.get("cod"), 0.0) or 0.0),
                                str(r.get("title") or "").lower()))
    elif s == "cod_asc":
        out.sort(key=lambda r: ((_num(r.get("cod"), 0.0) or 0.0),
                                str(r.get("title") or "").lower()))
    elif s == "title_asc":
        out.sort(key=lambda r: str(r.get("title") or "").lower())
    elif s == "title_desc":
        out.sort(key=lambda r: str(r.get("title") or "").lower(), reverse=True)
    else:                                    # count_desc
        out.sort(key=lambda r: (-_int(r.get("count"), 0),
                                str(r.get("title") or "").lower()))
    return out


def summary(nf):
    """Active filter -> list of {key, label} chips (UI ke liye)."""
    nf = norm_filter(nf)
    chips = []

    def add(k, label):
        chips.append({"key": k, "label": label})

    if nf["kw"]:
        add("kw", 'keywords: %s' % ", ".join(_words(nf["kw"])))
    if nf["q"]:
        add("q", 'text: %s' % nf["q"])
    if nf["stock"] != "any":
        lbl = {"yes": "in stock only", "no": "not available only",
               "unknown": "stock unknown", "not_in_list": "not in product list"}
        add("stock", lbl.get(nf["stock"], nf["stock"]))
    if nf["min_count"]:
        add("min_count", "shipments >= %s" % nf["min_count"])
    if nf["max_count"]:
        add("max_count", "shipments <= %s" % nf["max_count"])
    if nf["min_cod"] is not None:
        add("min_cod", "COD >= %s" % nf["min_cod"])
    if nf["max_cod"] is not None:
        add("max_cod", "COD <= %s" % nf["max_cod"])
    if nf["hub"]:
        add("hub", "hub: %s" % nf["hub"])
    if nf["grp"]:
        add("grp", "group: %s" % nf["grp"])
    if nf["min_variants"]:
        add("min_variants", "variants >= %s" % nf["min_variants"])
    if nf["excl"]:
        add("excl", "exclude: %s" % ", ".join(nf["excl"]))
    if nf["incl"]:
        add("incl", "only: %s" % ", ".join(nf["incl"]))
    if nf["phrase"]:
        add("phrase", 'exact phrase: "%s"' % nf["phrase"])
    if nf["sort"] != "count_desc":
        lbl = {"count_asc": "fewest shipments first",
               "cod_desc": "highest COD first", "cod_asc": "lowest COD first",
               "title_asc": "name A-Z", "title_desc": "name Z-A"}
        add("sort", lbl.get(nf["sort"], nf["sort"]))
    return chips
