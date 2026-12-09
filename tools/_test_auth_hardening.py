"""OFFLINE TEST - write-failure false-success + login throttle + open redirect.

BUG CLASS 1 (false success): bahut se modules ka `_write(d)` helper
`except: return False` karta hai (disk full / folder unwritable par).
Par CALLERS uska result IGNORE karte the -> API "ok" bol deta tha jabki
record actually save hi nahi hua.

  * adminsec  -> "password changed" / "2FA on" bolta tha par hua nahi
                 (admin ko false security confidence)
  * delivery  -> POD + COD record gayab (COD settlement galat)
  * callbacks -> callback schedule hi nahi hota
  * retryq    -> queue item turant gayab (retry kabhi nahi hota)
  * capacity  -> DP limit save nahi (limit se zyada parcel)
  * dpareas   -> DP pincode map save nahi (parcel GALAT DP ko)

BUG CLASS 2 (brute force): `/login` + `/api/login` + `/api/app/login`
par UNLIMITED attempts the.

BUG CLASS 3 (open redirect): `next=//evil.com` se admin login ke baad
attacker site par redirect hota tha.

Offline: temp data dir, Flask test client, koi network/Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_authtest_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "authtest"
os.environ["EKART_ADMIN_PASS"] = "authtest123"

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
print("WRITE-FAILURE / THROTTLE / REDIRECT (offline)")
print("=" * 76)

import app as APPMOD                       # noqa: E402
from core import (adminsec, callbacks, capacity, delivery,  # noqa: E402
                  dpareas, retryq)

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

# ── 1) adminsec: password change / 2FA enable must NOT report success ────
print("\n=== 1) adminsec - storage error par false success nahi ===")
adminsec.reset_to_new("oldpass123")
_orig_aw = adminsec._write
adminsec._write = lambda d: False
try:
    r = adminsec.change_password("oldpass123", "newpass456")
    ok("change_password storage error -> ok=False",
       r.get("ok") is False, r)
    ok("change_password error message batata hai", "old password" in
       str(r.get("error") or "").lower() or "storage" in
       str(r.get("error") or "").lower(), r.get("error"))

    r = adminsec.totp_setup()
    ok("totp_setup storage error -> ok=False", r.get("ok") is False, r)
    ok("totp_setup secret nahi dikhata jab save nahi hua",
       not r.get("secret"), r.get("secret"))
finally:
    adminsec._write = _orig_aw

# password actually change hua ya nahi (write successful case)
r = adminsec.change_password("oldpass123", "newpass456")
ok("change_password (write ok) -> ok=True", r.get("ok") is True, r)
ok("naya password verify hota hai", adminsec.verify_password("newpass456"))
ok("purana password reject hota hai",
   not adminsec.verify_password("oldpass123"))
# wapas test password par set karo (baaki sections usi se login karenge)
adminsec.reset_to_new("authtest123")
ok("test password restore hua", adminsec.verify_password("authtest123"))

# 2FA enable - write fail -> "still OFF"
s = adminsec.totp_setup()
ok("totp_setup (write ok) -> ok=True", s.get("ok") is True, s)
_orig_aw = adminsec._write
adminsec._write = lambda d: False
try:
    code = adminsec.totp_code(s.get("secret"))
    r = adminsec.totp_enable(code)
    ok("totp_enable storage error -> ok=False", r.get("ok") is False, r)
    ok("totp_enable error me 'still OFF' batata hai",
       "off" in str(r.get("error") or "").lower(), r.get("error"))
finally:
    adminsec._write = _orig_aw
ok("2FA sach me OFF hai (write fail ke baad bhi)",
   adminsec.totp_enabled() is False, adminsec.status())

# ── 2) delivery: POD/COD record save fail -> ok=False ────────────────────
print("\n=== 2) delivery - POD/COD record storage error par save nahi ===")
_orig_dw = delivery._write
delivery._write = lambda d: False
try:
    r = delivery.record_delivery("SIDX1", by="5000000001", cod_amount=500)
    ok("record_delivery storage error -> ok=False", r.get("ok") is False, r)
    r = delivery.record_failure("SIDX2", by="5000000001", reason="other")
    ok("record_failure storage error -> ok=False", r.get("ok") is False, r)
    r = delivery.set_expected_cod("SIDX3", 750)
    ok("set_expected_cod storage error -> ok=False", r.get("ok") is False, r)
finally:
    delivery._write = _orig_dw
ok("delivery record actually nahi bana (khaali rehna chahiye)",
   not delivery.get("SIDX1").get("cod_amount"),
   delivery.get("SIDX1"))
r = delivery.record_delivery("SIDX1", by="5000000001", cod_amount=500)
ok("record_delivery (write ok) -> ok=True", r.get("ok") is True, r)
ok("record_delivery (write ok) -> record bana", delivery.get("SIDX1"))

# ── 3) callbacks / retryq ─────────────────────────────────────────────────
print("\n=== 3) callbacks + retryq - storage error par false success ===")
_orig_cw = callbacks._write
callbacks._write = lambda d: False
try:
    r = callbacks.add("SIDX1", due_at="2026-12-09 18:00", tc="5000000001")
    ok("callbacks.add storage error -> ok=False", r.get("ok") is False, r)
finally:
    callbacks._write = _orig_cw
ok("callback save nahi hua (list khaali)", len(callbacks._all()) == 0,
   callbacks._all())
r = callbacks.add("SIDX1", due_at="2026-12-09 18:00", tc="5000000001")
ok("callbacks.add (write ok) -> ok=True", r.get("ok") is True, r)
ok("callback sach me bana", len(callbacks._all()) == 1, callbacks._all())

_orig_rw = retryq._write
retryq._write = lambda d: False
try:
    r = retryq.enqueue("contact", {"sid": "SIDX1"})
    ok("retryq.enqueue storage error -> ok=False", r.get("ok") is False, r)
finally:
    retryq._write = _orig_rw
ok("retry item save nahi hua", len(retryq._items()) == 0, retryq._items())
r = retryq.enqueue("contact", {"sid": "SIDX1"})
ok("retryq.enqueue (write ok) -> ok=True", r.get("ok") is True, r)

# ── 4) capacity / dpareas ────────────────────────────────────────────────
print("\n=== 4) capacity + dpareas - storage error par false success ===")
_orig_capw = capacity._write
capacity._write = lambda d: False
try:
    r = capacity.set_limit("5000000001", 25)
    ok("capacity.set_limit storage error -> ok=False",
       r.get("ok") is False, r)
finally:
    capacity._write = _orig_capw
ok("capacity limit save nahi hua",
   capacity.limit_for("5000000001") == 0, capacity.limit_for("5000000001"))
r = capacity.set_limit("5000000001", 25)
ok("capacity.set_limit (write ok) -> ok=True", r.get("ok") is True, r)
ok("capacity limit save hua", capacity.limit_for("5000000001") == 25,
   capacity.limit_for("5000000001"))

_orig_dpw = dpareas._write
dpareas._write = lambda p, d: False
try:
    r = dpareas.save_area("5000000002", name="DP X", pincodes=["110001"])
    ok("dpareas.save_area storage error -> ok=False",
       r.get("ok") is False, r)
finally:
    dpareas._write = _orig_dpw
ok("DP pincode map save nahi hua",
   not (dpareas.pincode_map() or {}).get("110001"),
   dpareas.pincode_map())
r = dpareas.save_area("5000000002", name="DP X", pincodes=["110001"])
ok("dpareas.save_area (write ok) -> ok=True", r.get("ok") is True, r)
ok("DP pincode map save hua",
   (dpareas.pincode_map() or {}).get("110001") == "5000000002",
   dpareas.pincode_map())

# ── 5) login throttle ────────────────────────────────────────────────────
print("\n=== 5) login brute-force protection ===")
from core import auth  # noqa: E402
auth.throttle_forget_all()

codes = []
for i in range(12):
    r = client.post("/api/login", json={"uid": "authtest", "pwd": "wrong%d" % i})
    codes.append(r.status_code)
ok("8 fail ke baad 429 aata hai", 429 in codes, codes)
ok("sahi password bhi block ke baad 429 deta hai",
   client.post("/api/login",
               json={"uid": "authtest", "pwd": "authtest123"}).status_code
   == 429, codes)

auth.throttle_forget_all()
r = client.post("/api/login", json={"uid": "authtest", "pwd": "authtest123"})
ok("counter reset hone se sahi password chalega", r.status_code == 200,
   "%s %s" % (r.status_code, r.get_json()))
ok("sahi login ke baad counter clear",
   auth.throttle_check("admin:" + auth.client_ip())[0] is False)

# app login bhi throttled ho
auth.throttle_forget_all()
codes = []
for i in range(12):
    r = client.post("/api/app/login",
                    json={"mobile": "5000000099", "password": "nope%d" % i})
    codes.append(r.status_code)
ok("app login bhi 429 deta hai baar baar fail par", 429 in codes, codes)

# app-login spam admin login block NAHI karega (DoS protection)
auth.throttle_forget_all()
for i in range(70):
    client.post("/api/app/login",
                json={"mobile": "50000000%02d" % (i % 100),
                      "password": "nope%d" % i})
r = client.post("/api/login", json={"uid": "authtest", "pwd": "authtest123"})
ok("app-login spam ke baad bhi admin login chalta hai (DoS nahi)",
   r.status_code == 200, "%s %s" % (r.status_code, r.get_json()))
auth.throttle_forget_all()

# ── 6) open redirect ─────────────────────────────────────────────────────
print("\n=== 6) open redirect fix ===")
ok("_safe_next('//evil.com') -> '/'",
   APPMOD._safe_next("//evil.com") == "/", APPMOD._safe_next("//evil.com"))
ok("_safe_next('/\\\\evil.com') -> '/'",
   APPMOD._safe_next("/\\evil.com") == "/", APPMOD._safe_next("/\\evil.com"))
ok("_safe_next('https://evil.com') -> '/'",
   APPMOD._safe_next("https://evil.com") == "/")
ok("_safe_next('/shipments') -> '/shipments'",
   APPMOD._safe_next("/shipments") == "/shipments")
ok("_safe_next('') -> '/'", APPMOD._safe_next("") == "/")
ok("_safe_next(None) -> '/'", APPMOD._safe_next(None) == "/")
ok("_safe_next('/a\\b') -> '/' (backslash)", APPMOD._safe_next("/a\\b") == "/")

# form login se attacker redirect nahi hona chahiye
auth.throttle_forget_all()
client.post("/api/logout")
r = client.post("/login", data={"uid": "authtest", "pwd": "authtest123",
                                "next": "//evil.com/steal"},
                follow_redirects=False)
loc = r.headers.get("Location") or ""
ok("form login attacker site par redirect nahi karta",
   "evil.com" not in loc, "%s -> %s" % (r.status_code, loc))
ok("form login safe path par jaata hai", loc.endswith("/"), loc)

# ── 7) input hardening ───────────────────────────────────────────────────
print("\n=== 7) login input hardening (no 500) ===")
auth.throttle_forget_all()
r = client.post("/api/login", json={"uid": 12345, "pwd": {"a": 1}})
ok("int/dict uid -> no 500", r.status_code < 500,
   "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/login", json={"mobile": 12345, "password": None})
ok("app login garbage -> no 500", r.status_code < 500, r.status_code)

print("=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
