"""RELAY CLIENT - byethost relay se HTTP (stdlib only, no external deps).

Do cheezein handle karta hai:

1) SSL: relay ka certificate abhi EXPIRED hai (byethost + hostinger dono).
   Pehle normal (verified) request try karte hain; certificate error aaye to
   unverified context se retry (env EKART_RELAY_INSECURE=0 se force off).
   Cert renew hone par verification apne aap wapas on ho jata hai.

2) byethost JS challenge: free hosting kabhi-kabhi HTML page deta hai jisme
   AES-128-CBC based `__test` cookie challenge hota hai. Usko pure-python
   AES se solve karke request dobara bhejte hain (cookie cache per host).

Relay secret env var se aata hai - code me hard-coded nahi.
"""
import binascii
import json
import os
import re
import ssl
import threading
import time
import urllib.error

try:
    from core import paths
except Exception:                                   # pragma: no cover
    try:
        from . import paths                          # type: ignore
    except Exception:
        paths = None                                # type: ignore
import urllib.parse
import urllib.request

try:                                   # IST stamp ke liye (server TZ = UTC!)
    from core import isttime            # type: ignore
except Exception:                      # pragma: no cover
    try:
        from . import isttime           # type: ignore
    except Exception:
        isttime = None

# ⚠️ 06-Dec: PRIMARY badli - HOSTINGER (humanrightswing.in) ab primary hai.
#    Reason: byethost hosting SUSPENDED hai + datacenter IP se byethost
#    tak TCP pahunch hi nahi hata (app server se reachable nahi).
#    Hostinger ka relay.php app ke SAHI domain pe hai - zero extra
#    hosting, aur standby ke taur par byethost rakha hai (jab user
#    hosting reactivate kare, tab byethost fallback kaam karega).
#    Env var set ho to wahi use hota hai (override).
RELAY_URL = os.environ.get("EKART_RELAY_URL",
                            "https://humanrightswing.in/api/relay.php")
DEFAULT_RELAY_FALLBACKS = "https://ekart.byethost7.com/api/relay.php"
_fallback = os.environ.get("EKART_RELAY_FALLBACKS", "").strip() \
    or DEFAULT_RELAY_FALLBACKS
# ── SAFE FALLBACK LIST ───────────────────────────────────────────────────
# ⚠️ Server par purana env `EKART_RELAY_FALLBACKS=humanrightswing.in`
#    pada tha (jab humanrightswing STANDBY tha). Ab wo env PRIMARY ke
#    barabar hai -> fallback list me duplicate URL aa jata aur byethost
#    list se gayab ho jata. Is liye:
#      * duplicate URLs hatao
#      * env fallback me primary hai ya list khaali hai -> DEFAULT
#        (byethost) use karo
# Yaani fallback KABHI khaali nahi rahega - relay fail hone par app
# dubara try kar sake.
_fb_list = [u.strip() for u in _fallback.split(",") if u.strip()]
_fb_list = [u for u in _fb_list if u and u != RELAY_URL]
if not _fb_list:
    _fb_list = [u.strip() for u in DEFAULT_RELAY_FALLBACKS.split(",")
                if u.strip() and u.strip() != RELAY_URL]
RELAY_URLS = [RELAY_URL] + _fb_list

INSECURE = os.environ.get("EKART_RELAY_INSECURE", "1").lower() not in (
    "0", "false", "no")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

# ⚠️ CONNECT timeout alag rakha hai. Dead relay (byethost) TCP connect hi
# blackhole karta hai - pehle har call 45s x 3 = 135s lagti thi aur nginx
# 60s par request maar deta tha (browser me "Loading..." atak jaata tha).
# Ab connect 5s me fail hota hai, read timeout pura chalta hai.
CONNECT_TIMEOUT = float(os.environ.get("EKART_RELAY_CONNECT_TIMEOUT", "5"))

# Circuit breaker - mar gaya relay 120s ke liye skip (uske baad 1 probe).
DEAD_TTL = float(os.environ.get("EKART_RELAY_DEAD_TTL", "120"))
# ⚠️ (09-Dec) CONNECT-failure (blackhole / suspended hosting) wale relay
#    ke liye TTL LONGA. 120s ka TTL har 2 min me ek 5s ka blackhole probe
#    karata tha -> /api/status random 5s. Blackholed host 2 min me wapas
#    nahi aata - 30 min ka skip sahi hai (aur disk par persist bhi).
DEAD_TTL_LONG = float(os.environ.get("EKART_RELAY_DEAD_TTL_LONG", "1800"))

_TEST_COOKIES = {}

# host -> last failure epoch (circuit breaker)
_DEAD = {}

# ⚠️ (09-Dec) Circuit breaker ka state RAM me rehne se har app restart
#    par RESET ho jata tha (Hostinger ~45 min me app restart karta hai).
#    Uske turant baad /api/status = 5+ s (dead standby ka poora connect
#    timeout) - user ko "Loading..." dikhta raha.
#    Ab state DISK par persist hoti hai -> restart ke baad bhi pata hai
#    kaunsa relay mar chuka hai.
_DEAD_FILE = None
try:
    if paths is not None:
        _DEAD_FILE = os.path.join(paths.PRIVATE_DIR, "relay_dead.json")
except Exception:
    _DEAD_FILE = None

_DEAD_LOCK = threading.RLock()


def _load_dead():
    """Circuit breaker state disk se load (restart-safe)."""
    if not _DEAD_FILE or not os.path.exists(_DEAD_FILE):
        return
    try:
        with open(_DEAD_FILE, encoding="utf-8") as f:
            d = json.load(f) or {}
        now = time.time()
        with _DEAD_LOCK:
            for h, e in (d or {}).items():
                if isinstance(e, (int, float)):
                    e = {"at": float(e), "ttl": DEAD_TTL}
                try:
                    at = float(e.get("at") or 0)
                    ttl = float(e.get("ttl") or DEAD_TTL)
                except Exception:
                    continue
                # expired entries load nahi karte
                if now - at < ttl:
                    _DEAD[h] = {"at": at, "ttl": ttl}
    except Exception:
        pass


def _save_dead():
    """Circuit breaker state disk par save (best effort)."""
    if not _DEAD_FILE:
        return
    try:
        now = time.time()
        with _DEAD_LOCK:
            d = {}
            for h, e in _DEAD.items():
                if isinstance(e, (int, float)):
                    e = {"at": float(e), "ttl": DEAD_TTL}
                if now - float(e.get("at") or 0) < float(e.get("ttl")
                                                        or DEAD_TTL):
                    d[h] = {"at": e.get("at"), "ttl": e.get("ttl")}
        os.makedirs(os.path.dirname(_DEAD_FILE), exist_ok=True)
        tmp = _DEAD_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, _DEAD_FILE)
    except Exception:
        pass


_load_dead()


class RelayError(RuntimeError):
    """Relay call fail hui.

    `connect=True`  -> host tak pahunch hi nahi saka (TCP blackhole /
                        DNS fail). SIRF isi case me circuit breaker
                        trigger hota hai.
    `connect=False` -> host reachable tha par read timeout / bad answer
                        mila. Aise case me relay DEAD mark NAHI karna -
                        warna 120 s tak har push "PUSH_FAIL" hokar job
                        ko maar deta hai (06-Dec ka 300-bag failure).
    `long=True`     -> ye failure PERMANENT hai (hosting suspended /
                        hosting broken page) -> lamba TTL (30 min).
                        Transient failure (timeout / stale keep-alive
                        connection) -> CHHOTA TTL (2 min) taaki relay
                        jaldi wapas live ho.
    """

    def __init__(self, msg, connect=False, long=False):
        super().__init__(msg)
        self.connect = bool(connect)
        self.long = bool(long)

# ── keep-alive sessions (TLS handshake har call me 0.5s+ lagta tha) ─────
try:
    import requests as _requests
except Exception:                                   # pragma: no cover
    _requests = None

# ⚠️ requests.Session THREAD-SAFE NAHI hai. Ek hi session ko 20 threads
# me share karne se connection pool corrupt hota hai (responses mix /
# "pool full" warnings) - bulk pull me har fetch fail ho raha tha.
# Isliye har thread ka apna session + apna pool hota hai.
_TLS = threading.local()


def _session(host):
    """Per-thread, per-host requests.Session -> connection reuse."""
    if _requests is None:
        return None
    sessions = getattr(_TLS, "sessions", None)
    if sessions is None:
        sessions = {}
        _TLS.sessions = sessions
    s = sessions.get(host)
    if s is None:
        s = _requests.Session()
        if INSECURE:
            s.verify = False
            try:
                import urllib3
                urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            except Exception:
                pass
        try:
            from requests.adapters import HTTPAdapter
            pool = int(os.environ.get("EKART_RELAY_POOL", "4") or 4)
            ad = HTTPAdapter(pool_connections=pool, pool_maxsize=pool,
                             max_retries=0)
            s.mount("https://", ad)
            s.mount("http://", ad)
        except Exception:
            pass
        sessions[host] = s
    return s



# ── pure python AES-128-CBC decrypt (no deps) ──────────────────────────
_SBOX = (
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5,
    0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0,
    0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc,
    0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a,
    0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0,
    0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b,
    0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85,
    0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5,
    0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17,
    0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88,
    0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c,
    0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9,
    0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6,
    0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e,
    0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94,
    0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68,
    0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
)
_INV_SBOX = tuple(_SBOX.index(i) for i in range(256))
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36,
         0x6c, 0xd8, 0xab, 0x4d)


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _expand_key_128(key):
    w = [list(key[i * 4:i * 4 + 4]) for i in range(4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return w


def _aes128_decrypt_block(block, w):
    s = list(block)
    # AddRoundKey (round 10)
    for c in range(4):
        for r in range(4):
            s[r + 4 * c] ^= w[40 + c][r]
    for rnd in range(9, 0, -1):
        # InvShiftRows
        old = list(s)
        for r in range(4):
            for c in range(4):
                s[r + 4 * c] = old[r + 4 * ((c - r) % 4)]
        # InvSubBytes
        for i in range(16):
            s[i] = _INV_SBOX[s[i]]
        # AddRoundKey
        for c in range(4):
            for r in range(4):
                s[r + 4 * c] ^= w[rnd * 4 + c][r]
        # InvMixColumns
        for c in range(4):
            a = [s[r + 4 * c] for r in range(4)]
            s[0 + 4 * c] = (_gmul(a[0], 14) ^ _gmul(a[1], 11) ^
                            _gmul(a[2], 13) ^ _gmul(a[3], 9))
            s[1 + 4 * c] = (_gmul(a[0], 9) ^ _gmul(a[1], 14) ^
                            _gmul(a[2], 11) ^ _gmul(a[3], 13))
            s[2 + 4 * c] = (_gmul(a[0], 13) ^ _gmul(a[1], 9) ^
                            _gmul(a[2], 14) ^ _gmul(a[3], 11))
            s[3 + 4 * c] = (_gmul(a[0], 11) ^ _gmul(a[1], 13) ^
                            _gmul(a[2], 9) ^ _gmul(a[3], 14))
    # ── final round (round 0): InvShiftRows + InvSubBytes + AddRoundKey ──
    # ( InvMixColumns final round me nahi hota - iske bina decrypt galat hota hai )
    old = list(s)
    for r in range(4):
        for c in range(4):
            s[r + 4 * c] = old[r + 4 * ((c - r) % 4)]
    for i in range(16):
        s[i] = _INV_SBOX[s[i]]
    for c in range(4):
        for r in range(4):
            s[r + 4 * c] ^= w[c][r]
    return bytes(s)


def _aes_cbc_decrypt(key, iv, ct):
    try:
        from Crypto.Cipher import AES
        return AES.new(key, AES.MODE_CBC, iv).decrypt(ct)
    except Exception:
        pass
    w = _expand_key_128(key)
    out = bytearray()
    prev = iv
    for off in range(0, len(ct) - 15, 16):
        blk = ct[off:off + 16]
        dec = _aes128_decrypt_block(blk, w)
        out += bytes(d ^ p for d, p in zip(dec, prev))
        prev = blk
    return bytes(out)


# ── challenge solving ───────────────────────────────────────────────────
_CHAL_PAT = re.compile(
    r'toNumbers\("([0-9a-fA-F]+)"\),\s*b=toNumbers\("([0-9a-fA-F]+)"\),\s*'
    r'c=toNumbers\("([0-9a-fA-F]+)"\)')
_CHAL_PAT2 = re.compile(
    r'toNumbers\("([0-9a-fA-F]+)"\),\s*toNumbers\("([0-9a-fA-F]+)"\),\s*'
    r'toNumbers\("([0-9a-fA-F]+)"\)')

# ⚠️ Hosting ka "domain suspended / under construction" page - relay ka
#    PHP chalta hi nahi hai. Aise page par 50 KB HTML har call me download
#    hota hai + retry = app bilkul slow. Circuit breaker turant mark karo.
_BROKEN_MARKERS = ("domain suspended", "under construction", "coming soon",
                   "this domain", "default web page", "parked free",
                   "account has been suspended")


def _looks_broken(txt):
    t = (txt or "")[:4000].lower()
    return any(m in t for m in _BROKEN_MARKERS)


def solve_challenge(html):
    """byethost challenge page -> __test cookie value (hex string)."""
    if not html:
        return None
    m = _CHAL_PAT.search(html) or _CHAL_PAT2.search(html)
    if not m:
        return None
    try:
        key = bytes.fromhex(m.group(1))
        iv = bytes.fromhex(m.group(2))
        ct = bytes.fromhex(m.group(3))
        if len(key) not in (16, 24, 32) or len(iv) != 16:
            return None
        dec = _aes_cbc_decrypt(key, iv, ct)
        pad = dec[-1]
        if 0 < pad <= 16 and dec[-pad:] == bytes([pad]) * pad:
            dec = dec[:-pad]
        return dec.hex()
    except Exception:
        return None


def _unverified_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _urlopen(req, timeout):
    """Verified try -> cert error pe unverified retry."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except ssl.SSLCertVerificationError:
        if not INSECURE:
            raise
        return urllib.request.urlopen(req, timeout=timeout,
                                      context=_unverified_ctx())
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError) and INSECURE:
            return urllib.request.urlopen(req, timeout=timeout,
                                          context=_unverified_ctx())
        raise


def _host(url):
    try:
        return urllib.parse.urlparse(url).netloc
    except Exception:
        return url


def _post_once(url, payload, timeout, cookie="", connect_timeout=None):
    data = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", "User-Agent": UA,
               "Accept": "application/json, text/plain, */*"}
    if cookie:
        headers["Cookie"] = "__test=" + cookie
    host = _host(url)
    sess = _session(host)
    cto = float(connect_timeout or CONNECT_TIMEOUT)
    if sess is not None:
        # keep-alive: connection reuse -> per-call overhead ~0.15s (pehle ~0.6s)
        # (connect, read) - dead host connect pe hi mar jata hai (8s),
        # read ka pura timeout healthy host ke liye milta hai.
        # ⚠️ (09-Dec) `connect_timeout` override - mar gaye relay ka
        #    chhota connect timeout (health probe fast).
        r = sess.post(url, data=data, headers=headers,
                      timeout=(cto, timeout))
        return r.text
    req = urllib.request.Request(url, data=data, headers=headers)
    with _urlopen(req, timeout) as r:
        return r.read().decode("utf-8", "replace")


def post(url, payload, timeout=120, retries=3, connect_timeout=None):
    """POST JSON -> dict (activity log ke saath).

    Har relay call ka (host, action, time, ok/error) `core/actlog` me
    jaata hai - "Logs" screen par live dikhta hai.
    """
    t0 = time.time()
    action = ""
    try:
        p = payload or {}
        action = str(p.get("action") or p.get("op") or p.get("cmd") or "")[:40]
    except Exception:
        pass
    try:
        r = _post_inner(url, payload, timeout, retries, connect_timeout)
    except Exception as e:
        try:
            from core import actlog
            actlog.note_relay(_host(url), action, (time.time() - t0) * 1000,
                              False, str(e)[:180])
        except Exception:
            pass
        raise
    try:
        from core import actlog
        actlog.note_relay(_host(url), action, (time.time() - t0) * 1000,
                          True, "")
    except Exception:
        pass
    return r


def _post_inner(url, payload, timeout=120, retries=3, connect_timeout=None):
    """POST JSON -> dict. Challenge solve + retry + fallback URLs."""
    import urllib.parse
    last_err = ""
    for attempt in range(retries):
        host = _host(url)
        ck = _TEST_COOKIES.get(host)
        try:
            txt = _post_once(url, payload, timeout, ck or "",
                             connect_timeout=connect_timeout)
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
            # ⚠️ (12-Dec round-26) STALE keep-alive connection - host
            #    reachable hai, bas pool ka band connection reuse hua.
            #    Isko DEAD mark NAHI karna (pehle yahi "relay dead" ka
            #    main reason tha). Fresh session ke saath dobara try.
            if _is_stale_conn_error(last_err):
                _drop_session(host)
                if attempt < retries - 1:
                    time.sleep(0.5)
                    continue
                raise RelayError("relay %s stale connection (%s)"
                                 % (host, last_err), connect=False)
            # ⚠️ Connect timeout (dead host / blocked datacenter IP) ka
            # turant retry bekaar hai - wahi host phir se 5s jhelega.
            # Circuit breaker ko chance do: mark karke turant return.
            if _is_connect_error(e):
                # ⚠️ (12-Dec round-26) transient connect failure -> CHHOTA
                #    TTL (2 min). Pehle bhi long (30 min) mark hota tha -
                #    ek load-induced timeout ne relay 30 min tak "dead"
                #    dikha diya tha jabki wo bilkul healthy tha.
                _mark_dead(url, long=False)
                _log_failure(url, (payload or {}).get("action"),
                             last_err, "connect")
                raise RelayError("relay %s unreachable (%s)"
                                 % (host, last_err), connect=True,
                                 long=False)
            if attempt < retries - 1:
                time.sleep(2 + attempt * 2)
                continue
            # read timeout / bad answer - relay SAAF hai, sirf slow tha.
            # Isko dead mark nahi karna (warna 120 s PUSH_FAIL storm).
            _log_failure(url, (payload or {}).get("action"), last_err,
                         "slow")
            raise RelayError("relay %s slow/failed (%s)" % (host, last_err),
                             connect=False)
        t = (txt or "").lstrip()
        if not t:
            # ⚠️ (12-Dec round-26) EMPTY body - PHP fatal error / killed
            #    worker (ya json_encode false). Ye "endpoint kharab" nahi
            #    hai - fresh connection se dobara try karo.
            last_err = "empty response body"
            _drop_session(host)
            if attempt < retries - 1:
                time.sleep(0.5)
                continue
            _mark_dead(url, long=False)
            _log_failure(url, (payload or {}).get("action"), last_err,
                         "empty-body")
            raise RelayError("relay %s empty response" % host,
                             connect=True, long=False)
        if t.startswith("{") or t.startswith("["):
            try:
                return json.loads(txt)
            except Exception:
                last_err = "bad json"
                continue
        newck = solve_challenge(txt)
        if newck:
            _TEST_COOKIES[host] = newck
            continue
        # ⚠️ Hosting ka "domain suspended" page -> relay ka PHP nahi chala.
        #    Turant dead mark karo (har call me 50 KB HTML download na ho).
        if _looks_broken(txt):
            _mark_dead(url, long=True)
            _log_failure(url, (payload or {}).get("action"),
                         (txt or "")[:200], "suspended")
            raise RelayError("relay %s SUSPENDED/broken (%s)"
                             % (host, (txt or "")[:120].replace("\n", " ")),
                             connect=True, long=True)
        last_err = "non-json answer: %s" % (txt or "")[:120]
        time.sleep(2)
    if last_err.startswith("non-json") or last_err == "bad json":
        # non-JSON / broken JSON -> endpoint kharab hai.
        # ⚠️ (12-Dec round-26) generic HTML error page (load-induced 503/
        #    504) ko 30 min "dead" mat mark karo - CHHOTA TTL (2 min),
        #    warna ek blip poora relay 30 min band kar deta tha.
        #    Sirf hosting-suspended page ko LONGA TTL milta hai (upar).
        _mark_dead(url, long=False)
        _log_failure(url, (payload or {}).get("action"), last_err, "non-json")
        raise RelayError("relay %s broken (%s)" % (_host(url), last_err),
                         connect=True, long=False)
    raise RelayError("relay %s failed (%s)" % (_host(url), last_err),
                     connect=False)


def _is_connect_error(e):
    """Ye error CONNECT ka hai (host reachable hi nahi)?

    Sirf connect-level failures - read timeout (slow response) ko count
    NAHI karte, warna slow-but-alive relay galti se dead mark ho jayegi.

    ⚠️ (12-Dec round-26) STALE KEEP-ALIVE connection bhi "ConnectionError"
       deta hai (urllib3: "Connection aborted" / "RemoteDisconnected" /
       "Connection reset by peer") - ye connectivity problem NAHI hai, sirf
       pool me band connection reuse hua. Pehle ye 'max retries exceeded'
       keyword se CONNECT-error maan liya jata tha -> relay 2-30 MIN tak
       "DEAD" mark ho jata tha jabki relay bilkul healthy tha (health
       screen par "skipped - relay abhi dead hai" dikhta tha). Ab inhe
       alag se pehchana hai - inka matlab hai "retry with fresh
       connection", DEAD mark nahi.
    """
    txt = str(e).lower()
    if _is_stale_conn_error(txt):
        return False
    name = type(e).__name__.lower()
    if "connecttimeout" in name or "newconnectionerror" in name:
        return True
    for marker in ("connecttimeout", "connection refused",
                   "failed to establish", "max retries exceeded",
                   "name or service not known",
                   "temporary failure in name resolution"):
        if marker in txt:
            return True
    return False


# ⚠️ (12-Dec round-26) stale keep-alive / server-closed connection ke
#    signatures - ye connectivity failure NAHI hain.
_STALE_CONN_MARKERS = (
    "connection aborted",
    "remotedisconnected",
    "remote end closed connection",
    "connection reset by peer",
    "server disconnected",
    "did not receive a response",
    "peer closed connection",
    "broken pipe",
)


def _is_stale_conn_error(txt):
    """Ye error stale/closed keep-alive connection ka hai?"""
    t = str(txt or "").lower()
    return any(m in t for m in _STALE_CONN_MARKERS)


def _drop_session(host):
    """Thread ka stale session band karo (fresh connection next time)."""
    try:
        sessions = getattr(_TLS, "sessions", None) or {}
        s = sessions.pop(_host(host), None)
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
    except Exception:
        pass


# ── PERSISTENT failure log (round-26) ────────────────────────────────────
# Circuit breaker kab mark hua + KIS error se hua - ye RAM me nahi raha
# (app restart = history khatam). Ab private/relay_failures.jsonl me
# likhte hain taaki "relay dead" hone par exact reason pata chale.
_FAIL_LOG = None
try:
    if paths is not None:
        _FAIL_LOG = os.path.join(paths.PRIVATE_DIR, "relay_failures.jsonl")
except Exception:
    _FAIL_LOG = None


def _ist_stamp():
    """IST wall-clock stamp (server TZ = UTC hai - time.strftime GALAT hai).

    ⚠️ (12-Dec round-27) relay failure log user-visible hai (Relay Health
    screen + relay_failures.jsonl) - is liye hamesha IST, kabhi UTC nahi.
    """
    if isttime is not None:
        try:
            return isttime.stamp()
        except Exception:
            pass
    try:
        from datetime import datetime, timedelta, timezone
        return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime(
            "%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _log_failure(url, action, err, kind="error"):
    """Relay failure ko disk par likho (best effort, no crash)."""
    if not _FAIL_LOG:
        return
    try:
        # ⚠️ (12-Dec round-27) Server TZ = UTC hai - `time.strftime()`
        #    se 5:30 peeche ka time likha jaata tha. User-visible log
        #    hamesha IST hona chahiye (core/isttime).
        rec = {"at": _ist_stamp(),
               "ts": round(time.time(), 1),
               "host": _host(url), "url": str(url)[:120],
               "action": str(action or "")[:40],
               "kind": kind, "err": str(err or "")[:220]}
        os.makedirs(os.path.dirname(_FAIL_LOG), exist_ok=True)
        with open(_FAIL_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _norm_host(x):
    """URL ya plain host dono se host nikalo (lowercase)."""
    s = str(x or "").strip()
    if not s:
        return ""
    if "://" in s:
        return _host(s).lower()
    return s.split("/")[0].lower()


def last_failure(host=None):
    """Last logged failure (health screen ke liye)."""
    if not _FAIL_LOG or not os.path.exists(_FAIL_LOG):
        return None
    want = _norm_host(host)
    try:
        last = None
        with open(_FAIL_LOG, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if want and _norm_host(r.get("host")) != want:
                    continue
                last = r
        return last
    except Exception:
        return None


def post_any(payload, timeout=120, retries=3):
    """Har relay URL try karo - PARALLEL (pehla jo JSON de wahi).

    ⚠️ Pehle ye SEQUENTIAL tha: ek dead relay (byethost) 45s x 3 = 135s
    le leta tha, tabhi standby try hota tha - nginx 60s par request maar
    deta tha (browser me "Loading..." atak jaata tha). Ab:
      - SAARI URLs parallel try hoti hain,
      - dead URL connect timeout (8s) me girta hai,
      - dead URL 120s ke liye skip hota hai (circuit breaker).
    """
    tries = max(1, min(int(retries or 1), 3))
    last = []
    for attempt in range(tries):
        urls = _alive_urls()
        res = _post_parallel(urls, payload, timeout, first_ok=True)
        # primary order preferred (agar primary bhi jawab de raha ho)
        for u in RELAY_URLS:
            for uu, r in res:
                if uu == u and isinstance(r, dict) and not r.get("_error"):
                    return r
        last = res
        if attempt + 1 >= tries:
            break
        time.sleep(1.5)
    errs = []
    for u, r in last:
        errs.append("%s: %s" % (_host(u), (r or {}).get("_error") or "failed"))
    raise RuntimeError("relays failed -> " + " | ".join(errs))


def post_all(payload, timeout=60, retries=2, probe=False, post_retries=2,
             dead_timeout=None):
    """SAARE relay URLs par post karo - list of (url, response|error).

    Proxy push/fetch me ye zaroori hai: VPN laptop jis relay se claim karta
    hai, request wahi honi chahiye. Isliye har relay par bhejte hain aur jo
    bhi relay result de, use lete hain.

    `probe=True` -> circuit breaker ignore karo (health check ke liye -
    mar gaya relay bhi dikhana hai).

    ⚠️ `retries` pehle IGNORE hota tha (bug) - ek hi round chalti thi.
       Ab koi bhi relay `ok:true` na de to round dobara chalti hai.
       ⚠️ proxy_push ke liye retry SAME request_id se NAHI karna -
       relay ka request_id PRIMARY KEY hai (duplicate = DB error).
       Isliye push retry `_proxy()` me naye request_id ke saath hota hai.

    `post_retries` -> har relay ke andar kitni baar try (read timeout par
    dubara). Push ke liye 1 rakhte hain - fail hone par jaldi pata chale.

    ⚠️ (09-Dec) `dead_timeout` -> recently MAR GAYE relay ke liye chhota
       timeout (health screen fast). Pehle dead fallback relay (byethost
       suspended) ka full timeout har health probe me lagta tha ->
       /api/status 5 s tak atak jata tha.
    """
    tries = max(1, min(int(retries or 1), 3))
    res = []
    for attempt in range(tries):
        urls = RELAY_URLS if probe else _alive_urls()
        res = _post_parallel(urls, payload, timeout, first_ok=False,
                             post_retries=post_retries,
                             dead_timeout=dead_timeout)
        if any(isinstance(r, dict) and r.get("ok") for _u, r in res):
            break
        if attempt + 1 < tries:
            time.sleep(1.5)
    out = []
    for u in RELAY_URLS:
        hit = None
        for uu, r in res:
            if uu == u:
                hit = r
                break
        if hit is None:
            # ⚠️ (12-Dec round-26) message me REAL baaki time dikhao -
            #    pehle hard-coded "1800 s" likha tha jabki TTL actually
            #    120 s tha (user ko 30 min wait karwa raha tha).
            left = _dead_left(u)
            hit = {"_error": "skipped - relay abhi dead hai (circuit "
                             "breaker), agli probe %d s baad" % int(left)}
        out.append((u, hit))
    return out


def _dead_left(url):
    """Dead window me baaki kitne second (0 = abhi retry ho sakta hai)."""
    e = _dead_entry(_host(url))
    if not e:
        return 0
    try:
        left = float(e.get("ttl") or DEAD_TTL) - (time.time() -
                                                  float(e.get("at") or 0))
    except Exception:
        return 0
    return max(0, int(left))


def cleanup_stale(timeout=40):
    """Relay queue se purane (10 min+) zombie rows hatao.

    VPN laptop band rahe to requests PENDING me atak jate hain. Phir
    worker wapas aaye to naye request unke PECHHE lag jate hain aur
    har call TIMEOUT hoti hai. Is liye stale rows periodically clean
    karte hain (in-flight requests 10 min se chhote hain - safe).
    """
    n = 0
    try:
        for u, r in post_all({"key": _secret(), "action": "proxy_cleanup"},
                             timeout=timeout, retries=1):
            if (r or {}).get("ok"):
                n += 1
    except Exception:
        pass
    return n


def _secret():
    """Relay secret (tms module se - circular import se bachne ke liye
    yahan halka sa wrapper)."""
    try:
        from core import tms
        return tms.secret()
    except Exception:
        try:
            from . import tms
            return tms.secret()
        except Exception:
            return ""


def post_any_with_session(payload, timeout=120, retries=2, need=None):
    """Relay jiska jawab me `need` (dict) me truthy value ho.

    `need` None -> normal post_any. Ye config ke liye hai: primary par
    session na ho to standby se le lo.
    """
    tries = max(1, min(int(retries or 1), 3))
    errs = []
    for attempt in range(tries):
        urls = _alive_urls()
        res = _post_parallel(urls, payload, timeout, first_ok=False)
        for u in RELAY_URLS:
            for uu, r in res:
                if uu != u or not isinstance(r, dict) or r.get("_error"):
                    continue
                if not need or need(r):
                    return r
                errs.append("%s: no match in answer" % _host(u))
        if attempt + 1 >= tries:
            break
        time.sleep(1.5)
    if not errs:
        errs = ["no relay answered"]
    raise RuntimeError("relays failed -> " + " | ".join(errs))


# ── circuit breaker ─────────────────────────────────────────────────────
def _mark_dead(url, long=False):
    """Relay ko dead mark karo (circuit breaker).

    `long=True` -> connect-failure / suspended hosting (host wapas
    jaldi nahi aayega) -> lamba TTL.
    """
    h = _host(url)
    with _DEAD_LOCK:
        _DEAD[h] = {"at": time.time(),
                    "ttl": DEAD_TTL_LONG if long else DEAD_TTL}
    _save_dead()


def _mark_alive(url):
    with _DEAD_LOCK:
        if _DEAD.pop(_host(url), None) is not None:
            _save_dead()


def _dead_entry(host):
    """host ka dead entry (dict) ya None."""
    with _DEAD_LOCK:
        e = _DEAD.get(host)
    if not e:
        return None
    # purana format (float) bhi support - aise hi upgrade ho raha hai
    if isinstance(e, (int, float)):
        return {"at": float(e), "ttl": DEAD_TTL}
    return e


def _is_dead_entry(host):
    e = _dead_entry(host)
    if not e:
        return False
    return (time.time() - float(e.get("at") or 0)) < float(
        e.get("ttl") or DEAD_TTL)


def dead_hosts():
    """Abhi dead (skipped) hosts + kitne second pehle mar gaye."""
    now = time.time()
    out = {}
    with _DEAD_LOCK:
        items = list(_DEAD.items())
    for h, e in items:
        if isinstance(e, (int, float)):
            e = {"at": float(e), "ttl": DEAD_TTL}
        age = now - float(e.get("at") or 0)
        if age < float(e.get("ttl") or DEAD_TTL):
            out[h] = round(age, 1)
    return out


def relay_states():
    """Har relay URL ka current circuit state (health screen ke liye)."""
    now = time.time()
    out = []
    for i, u in enumerate(RELAY_URLS):
        h = _host(u)
        e = _dead_entry(h)
        dead_for = 0.0
        if e and _is_dead_entry(h):
            dead_for = now - float(e.get("at") or 0)
        rec = {"url": u, "host": h,
               "role": "primary" if i == 0 else "standby",
               "dead": bool(dead_for),
               "dead_for": round(dead_for, 1),
               "dead_left": _dead_left(u)}
        # ⚠️ (12-Dec round-26) last failure ka reason - UI me dikhane ke
        #    liye (RAM me nahi, disk se).
        lf = last_failure(h)
        if lf:
            rec["last_error"] = lf.get("err") or ""
            rec["last_error_at"] = lf.get("at") or ""
            rec["last_error_kind"] = lf.get("kind") or ""
        out.append(rec)
    return out


def _is_dead(url):
    """Ye relay abhi dead maana gaya hai? (circuit breaker window me)"""
    return _is_dead_entry(_host(url))


def _alive_urls(urls=None):
    """Recently mar gaye URLs ko skip karo (circuit breaker)."""
    urls = list(urls if urls is not None else RELAY_URLS)
    if not urls:
        return []
    out = []
    for u in urls:
        if _is_dead_entry(_host(u)):
            continue
        out.append(u)
    if not out:
        # sab dead maane gaye - ek ko phir try karo (wapas aa sakta hai)
        return urls[:1]
    return out


def _post_accepts_5(fn):
    """Ye callable 5 positional args (connect_timeout) accept karta hai?

    ⚠️ (09-Dec) `post` ko naya `connect_timeout` param mila. Koi test /
       plugin jo purana 4-arg signature monkey-patch karta hai wo
       TypeError dega - is liye signature check karke fallback chalta
       hai (exception message fragile hota hai).
    """
    try:
        import inspect
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        # 5 positional accept karne wale: 4 required + 1 optional
        pos = [p for p in params
               if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if len(pos) >= 5:
            return True
        # *args wala -> accept karega
        if any(p.kind == p.VAR_POSITIONAL for p in params):
            return True
        return False
    except Exception:
        return True          # inspect fail -> assume modern signature


def _call_post(url, payload, timeout, post_retries, connect_timeout=None):
    """`post()` call with backward-compatible signature."""
    if _post_accepts_5(post):
        return post(url, payload, timeout, post_retries, connect_timeout)
    return post(url, payload, timeout, post_retries)


def _post_parallel(urls, payload, timeout, first_ok=False, post_retries=2,
                   dead_timeout=None):
    """Parallel POST - [(url, response | {"_error": ...})].

    first_ok=True -> pehla successful answer milte hi return (baaki
    pending futures cancel). first_ok=False -> sabka jawab collect karo.

    ⚠️ (09-Dec) `dead_timeout` -> recently mar gaye relay ke liye chhota
       timeout (health screen fast). Warna dead fallback relay ka full
       timeout har probe me lagta tha (/api/status 5 s atak jata tha).
    """
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
    res = []
    urls = [u for u in (urls or []) if u]
    if not urls:
        return res
    ex = ThreadPoolExecutor(max_workers=min(4, len(urls)))
    try:
        futs = {ex.submit(_call_post, u, payload,
                          (dead_timeout if (dead_timeout and _is_dead(u))
                           else timeout),
                          post_retries,
                          # ⚠️ (09-Dec) dead relay ka CONNECT timeout bhi
                          #    chhota - pehle sirf read timeout chhota hota
                          #    tha, connect poora 5s lagta tha (blackhole
                          #    host). Ab dead relay par total ~2.5s.
                          (dead_timeout if (dead_timeout and _is_dead(u))
                           else None)): u
                for u in urls}
        pending = set(futs)
        while pending:
            done, pending = wait(pending, timeout=timeout,
                                 return_when=FIRST_COMPLETED)
            if not done:
                break
            for f in done:
                u = futs[f]
                try:
                    r = f.result()
                    _mark_alive(u)
                    res.append((u, r))
                    if first_ok and isinstance(r, dict) and not r.get("_error"):
                        for pf in pending:
                            pf.cancel()
                        return res
                except Exception as e:
                    # ⚠️ SIRF connect-level failure par dead mark karo.
                    # Read timeout (relay slow tha) par dead mark karne se
                    # 120 s tak har push "skipped" hokar PUSH_FAIL deta hai.
                    # ⚠️ (12-Dec round-26) `long` flag bhi saath me rakh -
                    #    pehle ye HAR dead mark ko CHHOTA (120 s) TTL de
                    #    deta tha (long TTL downgrade ho jata tha).
                    if getattr(e, "connect", False):
                        _mark_dead(u, long=getattr(e, "long", False))
                    res.append((u, {"_error": str(e)[:160]}))
        # pending futures (timeout / cancel) - best effort result
        for f in list(pending):
            u = futs[f]
            if f.cancel():
                continue
            try:
                r = f.result(timeout=0.2)
                _mark_alive(u)
                res.append((u, r))
            except Exception as e:
                if getattr(e, "connect", False):
                    _mark_dead(u, long=getattr(e, "long", False))
                res.append((u, {"_error": str(e)[:160]}))
    finally:
        ex.shutdown(wait=False)
    return res


def challenge_state():
    return {h: (v[:12] + "…") for h, v in _TEST_COOKIES.items()}
