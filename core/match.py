"""ITEM MATCHING - "same item" grouping (size / quantity IGNORED).

Ek shipment ka item_type / item_description se ek normalise key banata hai:
  - (Pack of 2), ( Pack of 3 ), pack of 2      -> hat jata hai
  - (4 Book + 10 Refill)                        -> hat jata hai
  - Buy 1 Get 1 Free / free                     -> hat jata hai
  - 100ml / 50ML / 500 g / 2 kg                 -> hat jata hai (volume/weight)
  - leading count  "3 Women's T-Shirts ..."     -> hat jata hai
  - trailing qty   "x1", "x 2"                  -> hat jata hai
  - size tokens    "M", "XL", "2XL" (uppercase) -> hat jata hai
  - bracket groups (size / colour / pack / code)-> hat jate hain
Isliye "Lycra Men's Track Pants", "Lycra Men's Track Pants./" aur
"Lycra Men's Track Pants (Black & Grey, M) (Pack of 2)" - teeno ek hi group.
"""
import re

# bracket groups: ( ... ) [ ... ] { ... }
_BRACKET = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")

# quantity phrases
_QTY = re.compile(
    r"\b(?:pack\s*of\s*\d+|pack\s*\d+|\d+\s*pack(?:s)?\b"
    r"|\d+\s*book(?:s)?\b[^,)]*\+\s*\d+\s*refill(?:s)?\b"
    r"|buy\s*\d+\s*get\s*\d+|x\s*\d+)\b", re.I)

# volume / weight / dimension
_UNIT = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:ml|l|kg|g|gm|mg|litre|liter|oz|lb|cm|mm|inch|"
    r"inches|pcs|piece|pieces)\b", re.I)

# leading count ("3 Women's T-Shirts") but NOT "5 in 1 ..."
_LEAD_QTY = re.compile(r"^\s*\d+\s+(?!in\s|plus\s|x\s)")

# freebies
_FREE = re.compile(r"\bfree\b", re.I)

# standalone size tokens (uppercase only, taaki "m" word na tode)
_SIZE_TOKENS = {"XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "XXXXL",
                "2XL", "3XL", "4XL", "5XL", "6XL"}

# size WORDS (case-insensitive) - "Large", "Small", "Medium", "Free Size" etc.
# size & quantity match me IGNORE hote hain.
_SIZE_WORDS = re.compile(
    r"\b(?:extra\s+small|extra\s+large|one\s+size|free\s+size|over\s*size"
    r"|oversize|standard\s+size|regular\s+size|xxs|xs|xl|xxl|xxxl|xxxxl"
    r"|small|medium|large|size)\b", re.I)

# 'Size : M' / 'Size-M' patterns
_SIZE_TAG = re.compile(r"\bsize\s*[:\-/]?\s*\b", re.I)

# noise item types
_NOISE = {"ext_nl", "na", "n/a", "-", "none", "null", "test", "item"}


def _drop_size_tokens(s):
    out = []
    for tok in s.split(" "):
        t = tok.strip(".,:;-_")
        if t and t.upper() in _SIZE_TOKENS and tok == tok.upper():
            continue
        out.append(tok)
    return " ".join(out)


def normalize_item(name):
    """Item name -> match key (size/quantity hata kar)."""
    s = str(name or "").strip()
    if not s:
        return ""
    s = s.replace("\n", " ").replace("\r", " ")
    s = _BRACKET.sub(" ", s)
    s = _QTY.sub(" ", s)
    s = _UNIT.sub(" ", s)
    s = _LEAD_QTY.sub(" ", s)
    s = _FREE.sub(" ", s)
    s = _SIZE_TAG.sub(" ", s)
    s = _SIZE_WORDS.sub(" ", s)
    s = re.sub(r"[^0-9A-Za-z&+'\- ]+", " ", s)
    s = _drop_size_tokens(s)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def clean_title(name):
    """Display title - trailing dots/slashes hatake."""
    return re.sub(r"[\s._/\\-]+$", "", str(name or "").strip())


def is_noise(name):
    return str(name or "").strip().lower() in _NOISE
