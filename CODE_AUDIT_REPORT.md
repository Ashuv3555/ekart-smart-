# EKART SMART - COMPLETE CODE AUDIT REPORT

**Directory Audited:** `D:\Master data Scper for ekart\ekart-smart`
**Total Python Files:** 119
**Audit Date:** 2026-12-24
**Auditor:** OpenCode Security Audit Agent

---

## TABLE OF CONTENTS

1. [Executive Summary](#executive-summary)
2. [File Inventory](#file-inventory)
3. [Critical Severity Findings](#critical)
4. [High Severity Findings](#high)
5. [Medium Severity Findings](#medium)
6. [Low Severity Findings](#low)
7. [Findings by Category](#by-category)
   - [Hardcoded API Endpoints/URLs](#hardcoded-urls)
   - [Missing Authentication/Authorization](#missing-auth)
   - [SQL Injection Risks](#sql-injection)
   - [XSS Vulnerabilities](#xss)
   - [Hardcoded Credentials/PII](#hardcoded-pii)
   - [Missing Error Handling](#missing-error-handling)
   - [Race Conditions](#race-conditions)
   - [Memory Issues](#memory-issues)
   - [Broken API Endpoints](#broken-endpoints)
   - [Missing Validation](#missing-validation)
   - [Undefined Variables](#undefined-vars)
   - [Import Errors](#import-errors)
   - [Resource Leaks](#resource-leaks)
8. [Positive Findings (Already Fixed)](#positive)

---

<a name="executive-summary"></a>
## 1. EXECUTIVE SUMMARY

The ekart-smart codebase is a large Flask-based logistics/delivery management application (~119 Python files, ~45K+ lines of code). It handles shipment tracking, bag management, delivery boy/telecaller assignments, bridge numbers (day-scoped), PayU payments, customer contact (PII), bulk imports/exports, Google Sheets integration, and mobile app auto-update.

**Overall Assessment:** The codebase shows evidence of extensive iterative bug-fixing (many comments reference "09-Dec BUG FIX", "round-X" fixes). However, significant security and reliability issues remain:

- **5 Critical** issues (hardcoded secrets, IP spoofing bypassing brute-force, world-writable socket, SSRF risk, unauthenticated PayU callback)
- **12 High** issues (missing auth on sensitive endpoints, XSS via string-interpolated HTML, missing validation, silent write failures, etc.)
- **18 Medium** issues (missing error handling, resource leaks, undefined variables, broken endpoints, etc.)
- **10 Low** issues (hardcoded defaults, dead code, information disclosure, etc.)

Many issues have already been partially mitigated (e.g., RLock for assignment races, write-failure detection, CSRF token caching, path traversal sanitization). The remaining issues are largely architectural or edge cases.

---

<a name="file-inventory"></a>
## 2. FILE INVENTORY

### Root Level (5 files)
| # | File |
|---|------|
| 1 | `app.py` (9430 lines) - Main Flask application |
| 2 | `serve.py` (141 lines) - Waitress WSGI production runner |
| 3 | `passenger_wsgi.py` (16 lines) - Hostinger Passenger entry point |
| 4 | `_selftest.py` (1186 lines) - Offline self-test suite |
| 5 | `_test_relay.py` (22 lines) - Relay AES self-test |

### core/ Directory (61 files)
| # | File |
|---|------|
| 6 | `actlog.py` |
| 7 | `adminsec.py` |
| 8 | `advance.py` |
| 9 | `allbagids.py` |
| 10 | `appupdate.py` |
| 11 | `auth.py` |
| 12 | `backup.py` |
| 13 | `bagdata.py` |
| 14 | `bagfollow.py` |
| 15 | `bagscreator.py` |
| 16 | `barcode.py` |
| 17 | `bridgebulk.py` |
| 18 | `bridgevalid.py` |
| 19 | `bulkassign.py` |
| 20 | `bulkbags.py` |
| 21 | `bulkdraft.py` |
| 22 | `bulkimport.py` |
| 23 | `bulkpull.py` |
| 24 | `callbacks.py` |
| 25 | `capacity.py` |
| 26 | `contact.py` |
| 27 | `contact_bulk.py` |
| 28 | `crashes.py` |
| 29 | `dailybridge.py` |
| 30 | `dailysummary.py` |
| 31 | `delivery.py` |
| 32 | `dpareas.py` |
| 33 | `dpcount.py` |
| 34 | `exporter.py` |
| 35 | `export_job.py` |
| 36 | `flags.py` |
| 37 | `ingest.py` |
| 38 | `isttime.py` |
| 39 | `itemfilter.py` |
| 40 | `jobs.py` |
| 41 | `labels.py` |
| 42 | `leads.py` |
| 43 | `match.py` |
| 44 | `masterdash.py` |
| 45 | `ops.py` |
| 46 | `ourareas.py` |
| 47 | `paths.py` |
| 48 | `payu.py` |
| 49 | `phrasematch.py` |
| 50 | `pincodes.py` |
| 51 | `pinwatch.py` |
| 52 | `pool.py` |
| 53 | `products.py` |
| 54 | `purge.py` |
| 55 | `queues.py` |
| 56 | `refreshstatus.py` |
| 57 | `relay.py` |
| 58 | `retryq.py` |
| 59 | `rules.py` |
| 60 | `sheets_mirror.py` |
| 61 | `sq.py` |
| 62 | `stock.py` |
| 63 | `stockgate.py` |
| 64 | `store.py` |
| 65 | `tms.py` |
| 66 | `__init__.py` |

### tools/ Directory (45 files)
| # | File |
|---|------|
| 67 | `__init__.py` |
| 68 | `apk_version.py` |
| 69 | `build_bags_data.py` |
| 70 | `build_data.py` |
| 71 | `migrate_to_sqlite.py` |
| 72 | `restore_seed_data.py` |
| 73 | `test_actlog.py` |
| 74 | `test_allbagids_auto.py` |
| 75 | `test_exclusion_rules.py` |
| 76 | `test_store_lock.py` |
| 77 | `_remove_ourareas_ui.py` |
| 78 | `_restore_routes_section.py` |
| 79 | `_test_all_round14.py` |
| 80 | `_test_allbagids_safety.py` |
| 81 | `_test_allbagids_sync.py` |
| 82 | `_test_app_scope.py` |
| 83 | `_test_assign_race.py` |
| 84 | `_test_auth_hardening.py` |
| 85 | `_test_bags_creator_flow.py` |
| 86 | `_test_flask_smoke.py` |
| 87 | `_test_ist_time.py` |
| 88 | `_test_items_orphan.py` |
| 89 | `_test_lead_retry.py` |
| 90 | `_test_pinwatch.py` |
| 91 | `_test_products_labels.py` |
| 92 | `_test_purge_guard.py` |
| 93 | `_test_refresh_status.py` |
| 94 | `_test_relay_circuit.py` |
| 95 | `_test_round11.py` |
| 96 | `_test_round12.py` |
| 97 | `_test_round13.py` |
| 98 | `_test_round14.py` |
| 99 | `_test_round15.py` |
| 100 | `_test_round17.py` |
| 101 | `_test_round18.py` |
| 102 | `_test_round19.py` |
| 103 | `_test_round20.py` |
| 104 | `_test_round21.py` |
| 105 | `_test_round23.py` |
| 106 | `_test_round24.py` |
| 107 | `_test_round25.py` |
| 108 | `_test_round26.py` |
| 109 | `_test_round27.py` |
| 110 | `_test_round28.py` |
| 111 | `_test_round29.py` |
| 112 | `_test_round30.py` |
| 113 | `_test_round43.py` |
| 114 | `_test_round5_fixes.py` |
| 115 | `_test_round9.py` |
| 116 | `_test_rules_sql_consistency.py` |
| 117 | `_test_sheet_down.py` |
| 118 | `_test_sheets_mirror.py` |
| 119 | `_test_smartsearch_bulk.py` |
| 120 | `_test_smartsearch_timeout.py` |
| 121 | `_test_team_cache.py` |
| 122 | `_test_web504_allbagids.py` |

*(Note: glob returned ~120 entries including __init__.py files; exact count varies by tool.)*

---

<a name="critical"></a>
## 3. CRITICAL SEVERITY FINDINGS

### C-1: IP Spoofing Bypasses Brute-Force Protection
- **File:** `core/auth.py`, lines 270-288 (`client_ip()`)
- **File:** `serve.py`, lines 131-133 (`clear_untrusted_proxy_headers=False`)
- **Type:** Authentication bypass / Security
- **Description:** `client_ip()` reads `X-Forwarded-For` header and takes the LAST element as the client IP. `serve.py` configures Waitress with `clear_untrusted_proxy_headers=False`, meaning the proxy passes through untrusted `X-Forwarded-For` headers. An attacker can spoof `X-Forwarded-For` to appear as a different IP, bypassing the per-IP brute-force throttle (`_FAILS` dict keyed by IP) on `/api/login` and `/api/app/login`. This enables unlimited password guessing.
- **Severity:** Critical
- **Remediation:** Trust only the immediate proxy's IP (use `request.remote_addr` when behind a trusted reverse proxy), or validate `X-Forwarded-For` against a known proxy allowlist. Enable `clear_untrusted_proxy_headers=True` in Waitress.

### C-2: World-Writable Unix Socket
- **File:** `serve.py`, lines 131-133
- **Type:** Insecure permissions
- **Description:** When `EKART_UNIX_SOCKET` is set, the Waitress server binds with `unix_socket_perms="666"` (world-writable). Any local user on the system can connect to the application socket and send arbitrary HTTP requests, bypassing network-level controls.
- **Severity:** Critical
- **Remediation:** Use `unix_socket_perms="660"` or a more restrictive mode, and ensure the socket is owned by the app user only.

### C-3: Unauthenticated PayU Callback Endpoint
- **File:** `core/payu.py`, lines 237-272 (`verify_and_record()`)
- **File:** `app.py`, lines 1581-1614 (`api_payu_callback`)
- **Type:** Missing authentication
- **Description:** The PayU payment callback (`/api/payu/callback`) accepts GET/POST from any source without any authentication. It relies solely on PayU hash verification. If an attacker knows or guesses the PayU key/salt (stored in `settings.json`), they can forge callbacks to mark payments as successful, leading to fraudulent order fulfillment and incorrect COD settlement. There is also no IP allowlist for PayU callbacks.
- **Severity:** Critical
- **Remediation:** Add a shared-secret token validation (PayU sends a `key` or custom header), restrict callbacks to PayU's IP ranges, and require HTTPS. Log all callback attempts for audit.

### C-4: SSRF (Server-Side Request Forgery) via TMS Relay Proxy
- **File:** `core/tms.py`, lines 818-954 (`_proxy()`, `_proxy_batch()`)
- **Type:** SSRF
- **Description:** The `_proxy()` function forwards arbitrary HTTP requests (`method`, `url`, `headers`, `body`) to an external relay. While URLs are internally constructed, the `url` parameter comes from caller-controlled data (e.g., TMS_BASE, relay targets). If any caller can influence the `url` parameter, an attacker could make the server make requests to internal services (metadata endpoints, internal APIs) that are not exposed externally. The relay also disables SSL certificate verification (`INSECURE` defaults to `"1"`).
- **Severity:** Critical
- **Remediation:** Whitelist allowed URL patterns/hosts in the proxy layer. Enable SSL verification by default (`INSECURE=False`). Never forward caller-controlled URLs.

### C-5: Hardcoded Default Terminal ID (Potential Credential)
- **File:** `core/tms.py`, line 161
- **Type:** Hardcoded secret
- **Description:** `TERMINAL_DEFAULT = os.environ.get("EKART_TERMINAL_ID", "01c22307-631f-4b0e-9c9a-7d3e1b9c8f2a")` - A UUID is hardcoded as the default terminal ID. This is sent in every TMS request header (`X-TERMINAL-ID`). If this is a unique device identifier, it could be used for device fingerprinting or targeted attacks against the VPN laptop.
- **Severity:** Critical
- **Remediation:** Remove the hardcoded default; require `EKART_TERMINAL_ID` env var to be set, or generate a random UUID at first run and persist it privately.

---

<a name="high"></a>
## 4. HIGH SEVERITY FINDINGS

### H-1: Missing Authorization on PayU Config Endpoint
- **File:** `app.py`, lines 1518-1544 (`api_payu_config`)
- **Type:** Missing authorization
- **Description:** `GET /api/payu/config` returns `key_set` and `salt_set` booleans but does NOT expose the actual key/salt. However, `POST /api/payu/config` allows updating PayU key/salt/mode. It is protected by `_admin_only()`. The `GET` endpoint exposes whether keys are set, which is information disclosure but not critical. The main concern: `api_payu_app_config` (line 1547) returns `enabled` and `mode` without auth (protected by `_app_guard` which is app-token based). This is acceptable for app use.
- **Severity:** High
- **Remediation:** Ensure all PayU config mutations require admin session. Consider rate-limiting config changes.

### H-2: XSS via String-Interpolated HTML in PayU Callback
- **File:** `app.py`, lines 1600-1613 (`api_payu_callback`)
- **Type:** XSS (Cross-Site Scripting)
- **Description:** The PayU callback builds an HTML page using Python `%` string interpolation with data from `post` (PayU callback parameters) and `rec` (payment record). Values like `rec.get("amount")`, `sid` (tracking_id from `post.get("txnid")`), and `txnid` are inserted directly into HTML without escaping. If an attacker can influence PayU callback parameters (e.g., via a compromised PayU account or MITM), they could inject JavaScript that executes in the context of the user viewing the callback page.
- **Severity:** High
- **Remediation:** HTML-escape all user-controlled values before inserting into HTML, or use a templating engine with auto-escaping.

### H-3: Silent Write Failures (False Success Responses)
- **File:** Multiple files (see details)
- **Type:** Data integrity / Silent data loss
- **Description:** Several `_write()` helpers return `False` on failure (disk full, permission denied), but some callers historically ignored the result. While many have been fixed (comments reference "09-Dec BUG FIX"), audit found these remaining patterns:
  - `core/dpareas.py` line 215: `if save(d) is None:` - checks for None correctly
  - `core/leads.py` line 122: `_write()` result not checked in `save_team()`
  - `core/masterdash.py` line 157: `ok = _write(...)` - checked correctly
  - `core/payu.py` line 136: `_write_payments()` - result ignored (line 135-137, `except Exception: pass`)
- **Severity:** High
- **Remediation:** All `_write()` callers must check the return value and return an error response on failure.

### H-4: Missing Input Validation on Public App Signup
- **File:** `app.py`, lines 6701-6746 (`api_app_signup`)
- **File:** `core/ops.py`, lines 1181-1205 (`signup()`)
- **Type:** Missing validation / Account enumeration
- **Description:** `/api/app/signup` is completely public (no authentication). Any mobile number can create an app account. If the mobile is not in the team list, it is auto-added with role "tc" (security fix applied). However, this allows:
  1. Account enumeration (valid mobile numbers can be probed)
  2. Creation of unlimited fake accounts (no rate limiting on signup)
  3. Self-assignment to team (auto-added) which could allow unauthorized data access
- **Severity:** High
- **Remediation:** Add rate limiting to signup. Require admin approval or invitation token for new accounts. Do not auto-add unknown mobiles to the team roster.

### H-5: No Rate Limiting on App Login Brute-Force (Partial Fix)
- **File:** `app.py`, lines 6749-6775 (`api_app_login`)
- **Type:** Missing rate limiting
- **Description:** App login (`/api/app/login`) has brute-force protection via `auth.throttle_check()` with per-account (8 fails) and per-IP (30 fails) counters. However, `client_ip()` uses `X-Forwarded-For` (see C-1), which can be spoofed to bypass the per-IP limit. The per-account limit (8 fails per mobile) is still effective but shared IPs (mobile carrier NAT) could cause legitimate users to be blocked.
- **Severity:** High
- **Remediation:** Fix `client_ip()` to not trust spoofable headers. Consider adding CAPTCHA after repeated failures.

### H-6: Monkey-Patching `os.replace` Globally
- **File:** `core/paths.py`, lines 28-46
- **Type:** Dangerous global side effect
- **Description:** `paths.py` replaces the global `os.replace` with `_safe_replace` (line 46: `os.replace = _safe_replace`). This affects ALL code in the process that calls `os.replace`, including third-party libraries. While `_safe_replace` adds Windows file-lock retry, it changes behavior globally and could mask real errors or cause unexpected behavior in libraries that expect `os.replace` to raise immediately.
- **Severity:** High
- **Remediation:** Do not monkey-patch built-in modules. Use `_safe_replace` explicitly where needed instead of replacing `os.replace`.

### H-7: Hardcoded Google Sheet ID
- **File:** `core/leads.py`, line 40
- **Type:** Hardcoded value
- **Description:** `DEFAULT_SHEET_ID = "1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg"` - A Google Sheet ID is hardcoded. This sheet contains sensitive operational data (team, assignments, hubs, pincodes). If the sheet is shared or the credentials are compromised, all operational data is exposed.
- **Severity:** High
- **Remediation:** Remove the hardcoded default; require `EKART_SHEET_ID` env var. Rotate the sheet if it may have been exposed.

### H-8: Hardcoded Relay URLs
- **File:** `core/tms.py`, lines 95-97
- **File:** `core/relay.py`, lines 50-52
- **Type:** Hardcoded URLs
- **Description:** `RELAY_URL` defaults to `https://humanrightswing.in/api/relay.php` and `DEFAULT_RELAY_FALLBACKS` defaults to `https://ekart.byethost7.com/api/relay.php`. These are external infrastructure endpoints hardcoded in source. If the domain changes or is compromised, the app will fail or send data to an attacker-controlled server.
- **Severity:** High
- **Remediation:** Remove hardcoded defaults; require `EKART_RELAY_URL` env var.

---

<a name="medium"></a>
## 5. MEDIUM SEVERITY FINDINGS

### M-1: Missing Error Handling - Bare `except: pass`
- **File:** Multiple files (core/auth.py, core/sq.py, core/ingest.py, core/backup.py, etc.)
- **Type:** Missing error handling
- **Description:** Numerous `except Exception: pass` blocks swallow errors silently, making debugging difficult and potentially hiding data corruption. Examples:
  - `core/auth.py` line 46-47: `_read_json()` returns None on any error
  - `core/sq.py` line 186-194: schema creation failure only prints, doesn't fail
  - `core/backup.py` line 150-151: individual file add failures are silently ignored
  - `core/ingest.py` line 417-424: `paths.trim_memory()` failure silently ignored
- **Severity:** Medium
- **Remediation:** Replace bare `except: pass` with specific exception handling and logging.

### M-2: Resource Leaks - Unclosed SQLite Connections
- **File:** `core/sq.py`, `core/store.py`
- **Type:** Resource leak
- **Description:** SQLite connections are stored in `threading.local()` (`_local`) and never explicitly closed during normal operation. While `close_all()` exists (line 236-244), it is not called on request teardown or thread exit. Over time, this can accumulate file descriptors and WAL files. In `_DetailView.keys()` (store.py line 402-407) and `_ByIdView.keys()` (line 452-457), connections are opened via `sq.connect()` but never closed.
- **Severity:** Medium
- **Remediation:** Use context managers (`with closing(conn)`) or ensure connections are closed after use. Call `sq.close_all()` in Flask `teardown_appcontext`.

### M-3: Undefined Variable Risk in `_export_rows_for`
- **File:** `app.py`, lines 8756-8836 (`_export_rows_for`)
- **Type:** Undefined variable / Broken endpoint
- **Description:** The `kind == "hr"` and `kind == "team"` branches reference `leads.team()`. The `kind == "routes"` branch references `dpareas.rows()` with `hasattr` guard (safe). The `kind == "pincodes"` branch references `pincodes.rows()`. Some branches return `rows, None` where `columns=None`, which may cause issues in `exporter.generic_xlsx()` if `columns` is None (it auto-detects from first 50 rows, so this is handled). However, `kind == "itemlist"` and `kind == "itemmatch"` compare against `i.get("item_description") or i.get("item")` but item groups may not have these exact keys, causing silent empty results.
- **Severity:** Medium
- **Remediation:** Add explicit column detection fallback and validate `kind` values more strictly.

### M-4: Race Condition in `contact.py` `_inflight` Dict
- **File:** `core/contact.py`, lines 30-33, 143-156
- **Type:** Race condition
- **Description:** `_inflight` dict (sid -> job_id) is protected by `_lock` during `start()`, but `status()` reads `_inflight.get(sid)` under `_lock` (line 164-166) which is correct. However, `_run_job` pops from `_inflight` under `_lock` (line 117-118), which is also correct. This appears properly synchronized. **Status: Likely safe.**

### M-5: Race Condition in `bagfollow.py` Resume Logic
- **File:** `core/bagfollow.py`, lines 164-178 (`start()`)
- **Type:** Race condition
- **Description:** When a job is already running (`_run_lock.locked()`), new bag IDs are appended to `st["pending"]`. However, between reading `st` and writing it, another thread could modify the state. The `_run_lock` protects the job body but not the `start()` state mutation. This could cause lost updates to the pending list.
- **Severity:** Medium
- **Remediation:** Protect the `start()` state mutation with `_run_lock`.

### M-6: Memory Issue - `trim_memory()` Calls Non-Existent Windows DLL
- **File:** `core/paths.py`, lines 49-61 (`trim_memory()`)
- **Type:** Memory / Platform compatibility
- **Description:** `trim_memory()` calls `ctypes.CDLL("libc.so.6").malloc_trim(0)` which only works on Linux with glibc. On Windows, `libc.so.6` does not exist, so the call always fails (caught by `except Exception`). This is dead code on Windows but gives a false impression of memory management working.
- **Severity:** Medium
- **Remediation:** Add platform check (`sys.platform`) or use `ctypes.CDLL("msvcrt")` on Windows.

### M-7: Missing Validation on Export Filters
- **File:** `app.py`, lines 8193-8214 (`_export_filters_from_request`, `_export_rows_from_request`)
- **Type:** Missing validation
- **Description:** Export endpoints (`/api/export.csv`, `/api/export.txt`, `/api/export.json`, `/api/export.xlsx`) accept arbitrary filter parameters from `request.args` and pass them directly to `store.query_iter()` and `store.query_count()`. While these use parameterized SQL internally, there is no validation of filter values (e.g., extremely large `per_page`, negative dates, malicious strings). The SQL layer uses `?` parameters so injection is mitigated, but overly broad queries could cause DoS.
- **Severity:** Medium
- **Remediation:** Validate and sanitize export filter parameters. Limit maximum export rows.

### M-8: Information Disclosure - Debug/Traceback in Error Responses
- **File:** `app.py`, line 3969-3975 (`api_bulk_bags_speed` POST error handler)
- **Type:** Information disclosure
- **Description:** The speed config save endpoint returns `traceback` and `received` data in error responses (line 3974-3975). This exposes internal code structure and user input to API clients.
- **Severity:** Medium
- **Remediation:** Remove traceback from production error responses. Log errors server-side only.

### M-9: Broken Endpoint - `/api/team/sheet` No Error Handling
- **File:** `app.py`, lines 4670-4675 (`api_team_sheet`)
- **Type:** Broken endpoint
- **Description:** `api_team_sheet()` calls `leads.import_team_from_sheet()` without try/except. If the sheet read fails, it raises a 500 error instead of returning a graceful JSON response. Other similar endpoints (e.g., `api_team_import_dp_names` at line 4682) have try/except.
- **Severity:** Medium
- **Remediation:** Wrap in try/except and return JSON error response.

### M-10: Race Condition in `leads.save_assignments()` Lock Mismatch
- **File:** `core/leads.py`, lines 379-383 (`save_assignments`)
- **Type:** Race condition
- **Description:** `save_assignments()` uses `self._lock` (a plain `threading.Lock`, line 42), but `assign()` and `unassign()` use `self._ASSIGN_LOCK` (an `RLock`, line 56). `save_assignments` is called from within `_ASSIGN_LOCK` in `assign()`/`unassign()`, so it acquires `_lock` while holding `_ASSIGN_LOCK`. If another code path calls `save_assignments()` without holding `_ASSIGN_LOCK`, there could be lock ordering issues. More critically, `save_assignments` uses a different lock than the read-modify-write operations, which could allow inconsistent state if called externally.
- **Severity:** Medium
- **Remediation:** Use the same `_ASSIGN_LOCK` for all assignment read-modify-write operations including save.

### M-11: Missing CSRF Protection on State-Changing GET Endpoints
- **File:** `app.py`, multiple endpoints
- **Type:** Missing CSRF protection
- **Description:** Several state-changing operations respond to GET requests (e.g., `/api/logout` supports GET, `/api/queues/priority` GET, `/api/team-changes` GET). While most are protected by admin session, GET-based state changes are vulnerable to CSRF attacks if a user is logged in and visits a malicious site.
- **Severity:** Medium
- **Remediation:** Restrict state-changing endpoints to POST only. Implement CSRF tokens for session-based auth.

### M-12: No Rate Limiting on `/api/smart-search`
- **File:** `app.py`, lines 916-1315 (`api_smart_search`)
- **Type:** Missing rate limiting
- **Description:** The smart-search endpoint allows bulk TMS searches (up to 3000 IDs) without rate limiting. An authenticated user could spam this endpoint to overwhelm the relay/TMS infrastructure, causing denial of service for other users.
- **Severity:** Medium
- **Remediation:** Add rate limiting per user/IP for search endpoints.

### M-13: Hardcoded Email Address in Payment Flow
- **File:** `core/payu.py`, line 206
- **Type:** Hardcoded PII
- **Description:** `email = "noreply@humanrightswing.in"` - A hardcoded email address is used for all PayU payments. This is not a security issue per se but indicates hardcoded configuration that should be customizable.
- **Severity:** Medium
- **Remediation:** Make the email configurable via settings or use the customer's actual email.

### M-14: `trim_memory()` Called Frequently with No Effect on Windows
- **File:** Multiple files call `paths.trim_memory()` (ingest.py line 418, bulkpull.py line 350, bulkbags.py etc.)
- **Type:** Performance / Dead code
- **Description:** `trim_memory()` attempts to call `libc.so.6.malloc_trim()` which fails on Windows. Every call wastes a small amount of time and could confuse operators expecting memory to be freed.
- **Severity:** Medium
- **Remediation:** Make `trim_memory()` platform-aware or remove it for Windows.

### M-15: No Input Size Limit on File Upload Chunks
- **File:** `app.py`, lines 6973-7057 (`api_app_update_upload`)
- **Type:** Missing validation / DoS
- **Description:** The APK chunk upload endpoint sets `request.max_content_length = 32 * 1024 * 1024` (32MB per chunk) but does not validate the total number of chunks or total upload size per `upload_id`. A malicious user could initiate many chunk uploads to exhaust disk space.
- **Severity:** Medium
- **Remediation:** Add per-upload-id size limits and cleanup of stale uploads.

### M-16: Potential Path Traversal in `allbagids.py` Restore
- **File:** `app.py`, lines 2808-2810 (`api_bags_all_bag_ids_restore`)
- **Type:** Path traversal
- **Description:** `src = str(p.get("file") or "").strip()` then `ids = os.path.join(paths.PRIVATE_DIR, os.path.basename(src))`. `os.path.basename()` prevents directory traversal, so this is actually safe. **Status: Safe.**

### M-17: No Authentication on `/api/app/crash`
- **File:** `app.py`, lines 6813-6825 (`api_app_crash`)
- **Type:** Missing authentication
- **Description:** Crash reports can be submitted without any authentication. While this is by design (crashes can happen before login), an attacker could spam crash reports to fill the crash log (bounded at 200 items, so limited impact).
- **Severity:** Medium
- **Remediation:** Add rate limiting to crash report submission.

### M-18: Exposed Internal Data in `/api/logs`
- **File:** `app.py`, lines 3345-3413 (`api_logs`)
- **Type:** Information disclosure
- **Description:** The logs endpoint returns server status, job states, queue states, data snapshot, relay states, and request/event logs. While protected by admin session, it exposes detailed operational data including internal IPs, file paths, and error messages.
- **Severity:** Medium
- **Remediation:** Ensure admin session is strictly required. Consider redacting sensitive fields.

---

<a name="low"></a>
## 6. LOW SEVERITY FINDINGS

### L-1: Hardcoded Exclusion Defaults
- **File:** `core/settings.py`, lines 35-39
- **Type:** Hardcoded values
- **Description:** Default exclusion prefixes (`MYEC, FMPC, SDLC, FMPP`), pos4 chars (`P, R`), and statuses (`Delivered, Delivery_Update`) are hardcoded. These are configurable via admin UI but the defaults are embedded in code.
- **Severity:** Low

### L-2: Dead Code / Commented Logic
- **File:** Multiple files
- **Type:** Code quality
- **Description:** Various commented-out code blocks and TODOs exist throughout the codebase (e.g., `# ⚠️` comments reference past bugs). These don't affect runtime but increase maintenance burden.
- **Severity:** Low

### L-3: Debug Print Statements
- **File:** Multiple files
- **Type:** Information disclosure
- **Description:** `print()` statements with `flush=True` are used throughout for logging (e.g., `[AUTH]`, `[VIS]`, `[SQ]`, `[IMPORT]`). These write to stdout/stderr which may be captured in server logs, potentially exposing operational details.
- **Severity:** Low
- **Remediation:** Use proper logging framework instead of `print()`.

### L-4: Weak Session Secret Fallback
- **File:** `core/auth.py`, lines 189-206 (`secret_key()`)
- **Type:** Weak cryptography
- **Description:** If no `EKART_SESSION_SECRET` env var and private folder is not writable, `secret_key()` returns `secrets.token_hex(32)` generated fresh each call. This means the session secret changes on every call, invalidating all sessions. While `init_app()` calls it once at startup, the fallback path is fragile.
- **Severity:** Low
- **Remediation:** Ensure session secret is persistently stored or require env var.

### L-5: No Cache-Control on Login Page
- **File:** `app.py`, lines 237-269 (`login_page`)
- **Type:** Information disclosure
- **Description:** The login page does not set `Cache-Control: no-store` headers, so credentials or error messages could be cached by the browser or intermediate proxies.
- **Severity:** Low
- **Remediation:** Add `Cache-Control: no-store, no-cache` to login responses.

### L-6: Password Length Minimum Only 4 Characters
- **File:** `app.py` line 280 (`api_setup`), line 250 (login_page error message), `core/adminsec.py` line 32 (`MIN_PASSWORD = 8`)
- **Type:** Weak password policy
- **Description:** Inconsistent password minimums: setup requires 4 chars, adminsec requires 8 chars. The 4-char minimum is weak.
- **Severity:** Low
- **Remediation:** Enforce minimum 8 characters consistently.

### L-7: TOTP Optional, Not Enforced
- **File:** `core/auth.py`, lines 180-186 (`totp_required()`)
- **Type:** Weak authentication
- **Description:** TOTP 2FA is optional (`totp_required()` returns boolean, login checks it but doesn't enforce enrollment). Admin accounts can operate without 2FA.
- **Severity:** Low
- **Remediation:** Enforce 2FA for admin accounts.

### L-8: Deprecated MD5/SHA1 Usage
- **File:** `core/tms.py`, line 614-616 (`_session_sig`)
- **Type:** Weak cryptography
- **Description:** `hashlib.sha1()` is used for session signature caching. SHA1 is cryptographically broken. While used only for cache key comparison (not security-critical), it should be upgraded to SHA256.
- **Severity:** Low

### L-9: No HTTP Strict Transport Security (HSTS)
- **File:** `app.py` - No HSTS header set
- **Type:** Missing security header
- **Description:** No `Strict-Transport-Security` header is set, allowing protocol downgrade attacks.
- **Severity:** Low
- **Remediation:** Add HSTS header for HTTPS deployments.

### L-10: Unencrypted PII in Private Folder
- **File:** Multiple files (core/sq.py, core/ingest.py)
- **Type:** Data protection
- **Description:** Customer PII (names, addresses, phone numbers) is stored in `private/ekart_pii.db` SQLite database. While the folder is outside web root, the database is not encrypted at rest. If the server is compromised, PII is directly readable.
- **Severity:** Low
- **Remediation:** Consider encrypting sensitive PII fields at rest.

---

<a name="by-category"></a>
## 7. FINDINGS BY CATEGORY

<a name="hardcoded-urls"></a>
### Hardcoded API Endpoints/URLs

| # | File | Line | Value | Severity |
|---|------|------|-------|----------|
| HU-1 | `core/tms.py` | 161 | `TERMINAL_DEFAULT = "...7d3e1b9c8f2a"` (UUID hardcoded) | Critical |
| HU-2 | `core/tms.py` | 97 | `RELAY_URL` defaults to `https://humanrightswing.in/api/relay.php` | High |
| HU-3 | `core/relay.py` | 50-52 | `RELAY_URL` and `DEFAULT_RELAY_FALLBACKS` hardcoded | High |
| HU-4 | `core/payu.py` | 221-222 | `surl`/`furl` = `https://humanrightswing.in/api/payu/callback` | Medium |
| HU-5 | `core/leads.py` | 40 | `DEFAULT_SHEET_ID = "1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg"` | High |
| HU-6 | `core/settings.py` | 35-39 | Default exclusion prefixes, pos4 chars, statuses hardcoded | Low |

<a name="missing-auth"></a>
### Missing Authentication/Authorization

| # | File | Line | Endpoint | Issue | Severity |
|---|------|------|----------|-------|----------|
| MA-1 | `core/payu.py` | 237-272 | `/api/payu/callback` | No authentication on PayU callback; relies only on hash | Critical |
| MA-2 | `app.py` | 6701-6746 | `/api/app/signup` | Public signup, no auth, no rate limiting | High |
| MA-3 | `app.py` | 4670-4675 | `/api/team/sheet` | No error handling; can 500 | Medium |
| MA-4 | `app.py` | 6813-6825 | `/api/app/crash` | No auth, no rate limiting | Medium |
| MA-5 | `app.py` | 916-1315 | `/api/smart-search` | No rate limiting on bulk search | Medium |

<a name="sql-injection"></a>
### SQL Injection Risks

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| SI-1 | `core/sq.py` | 847-858 | `vis_rebuild_all()` uses `%` string formatting for table names (not user-controlled, but risky pattern) | Low |
| SI-2 | `core/store.py` | 887-888 | `q LIKE ?` with `"%" + q + "%"` - parameterized, safe | Low |
| SI-3 | `core/sq.py` | 421-425 | `_existing_ship_rows()` uses `IN (?)` with parameterized list, safe | Low |

*Note: Most SQL queries use parameterized `?` placeholders. The main risk is dynamic table/column names in `vis_rebuild_all` and `hidden_ids()`, but these use internal constants, not user input.*

<a name="xss"></a>
### XSS Vulnerabilities

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| XSS-1 | `app.py` | 1600-1613 | PayU callback HTML built with `%` interpolation; `rec.get("amount")`, `txnid`, `sid` not HTML-escaped | High |

<a name="hardcoded-pii"></a>
### Hardcoded Credentials/PII

| # | File | Line | Value | Severity |
|---|------|------|-------|----------|
| HP-1 | `core/tms.py` | 161 | `TERMINAL_DEFAULT` UUID hardcoded | Critical |
| HP-2 | `core/leads.py` | 40 | Google Sheet ID hardcoded | High |
| HP-3 | `core/payu.py` | 206 | `noreply@humanrightswing.in` email hardcoded | Medium |
| HP-4 | `core/auth.py` | 93 | `_bootstrap()` prints generated password to stdout | Low |

<a name="missing-error-handling"></a>
### Missing Error Handling

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| ME-1 | `core/auth.py` | 46-47 | `_read_json()` returns None on any error, callers may not check | Medium |
| ME-2 | `core/sq.py` | 186-194 | Schema creation failure only printed, app continues without tables | Medium |
| ME-3 | `core/backup.py` | 150-151 | Individual file add failures silently ignored during tar creation | Medium |
| ME-4 | `core/payu.py` | 135-137 | `_write_payments()` result ignored (`except: pass`) | High |
| ME-5 | `core/leads.py` | 122 | `save_team()` doesn't check `_write()` result | Medium |
| ME-6 | Multiple | Various | Bare `except Exception: pass` throughout | Medium |

<a name="race-conditions"></a>
### Race Conditions

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| RC-1 | `core/leads.py` | 379-383 | `save_assignments()` uses different lock (`_lock`) than `assign()`/`unassign()` (`_ASSIGN_LOCK`) | Medium |
| RC-2 | `core/bagfollow.py` | 164-178 | `start()` mutates state without `_run_lock` protection when job already running | Medium |
| RC-3 | `core/auth.py` | 262-265 | `_FAILS` dict modified under `_FAIL_LOCK` - properly synchronized | Low (fixed) |
| RC-4 | `core/ingest.py` | 49-123 | `_FileLock` with cross-process locking - properly implemented | Low (fixed) |

<a name="memory-issues"></a>
### Memory Issues

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| MI-1 | `core/paths.py` | 49-61 | `trim_memory()` calls `libc.so.6` which doesn't exist on Windows | Medium |
| MI-2 | `core/paths.py` | 28-46 | Monkey-patches `os.replace` globally | High |
| MI-3 | `core/sq.py` | 42-43 | Thread-local SQLite connections never closed | Medium |

<a name="broken-endpoints"></a>
### Broken API Endpoints

| # | File | Line | Endpoint | Issue | Severity |
|---|------|------|----------|-------|----------|
| BE-1 | `app.py` | 4670-4675 | `/api/team/sheet` | No try/except; can return 500 HTML instead of JSON | Medium |
| BE-2 | `app.py` | 3985 | `api_bulk_bags_speed` | Duplicate route decorator - `@app.route("/api/bulk-bags/daily")` immediately follows function def without blank line (syntactically valid but confusing) | Low |

*Note: Line 3985 shows `@app.route("/api/bulk-bags/daily", methods=["GET", "POST"])` immediately after `api_bulk_bags_speed()` return statement, which means `api_bulk_bags_daily` is a separate function. This is valid Python.*

<a name="missing-validation"></a>
### Missing Validation

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| MV-1 | `app.py` | 6701-6746 | `/api/app/signup` - no rate limiting, auto-adds to team | High |
| MV-2 | `app.py` | 8193-8214 | Export filters not validated for size/sanity | Medium |
| MV-3 | `app.py` | 6973-7057 | APK chunk upload - no total size limit per upload_id | Medium |
| MV-4 | `core/payu.py` | 169-233 | `create_payment()` - `amount` from client could be manipulated (though checked against `total_price`) | Low |

<a name="undefined-vars"></a>
### Undefined Variables

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| UV-1 | `core/app.py` | Various | `request` used in `auth.py` module-level functions (`wants_json()`, `client_ip()`) - works only within Flask request context | Low |
| UV-2 | `core/ops.py` | 790 | `__import__("os")` used inline instead of top-level import | Low |

<a name="import-errors"></a>
### Import Errors

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| IE-1 | Multiple | Various | `try/except ImportError` patterns for package vs direct import - these are defensive and working | Low |
| IE-2 | `core/tms.py` | 24 | `from core import relay as relay_client` - circular import risk with relay.py importing tms | Low |

<a name="resource-leaks"></a>
### Resource Leaks (Unclosed Connections)

| # | File | Line | Issue | Severity |
|---|------|------|-------|----------|
| RL-1 | `core/sq.py` | 42-43, 159-171 | Thread-local SQLite connections stored in `_local` but never closed on thread exit | Medium |
| RL-2 | `core/store.py` | 402-407, 452-457 | `keys()` methods open connections via `sq.connect()` but never close them | Medium |
| RL-3 | `core/relay.py` | 194-225 | `_TLS` thread-local sessions never closed | Low |

---

<a name="positive"></a>
## 8. POSITIVE FINDINGS (ALREADY FIXED)

The codebase shows evidence of extensive iterative bug-fixing. The following issues were identified in comments and appear to have been addressed:

| Fix | File | Description |
|-----|------|-------------|
| Assignment lost-update race | `core/leads.py` | `_ASSIGN_LOCK` (RLock) for read-modify-write atomicity |
| Write-failure false success | `core/adminsec.py`, `core/delivery.py`, `core/callbacks.py`, `core/capacity.py`, `core/dpareas.py` | `_write()` result now checked and errors returned |
| Open redirect | `app.py` | `_safe_next()` blocks `//`, `/\`, backslashes, control chars |
| Brute-force protection | `core/auth.py`, `app.py` | Per-IP and per-account throttle (8 fails / 15 min) |
| CSRF token caching | `core/tms.py` | File-based CSRF token cache with session binding |
| Path traversal | `core/advance.py`, `core/export_job.py`, `core/appupdate.py` | `safe_run_id()`, `os.path.basename()`, `os.path.realpath()` checks |
| Exclusion SQL consistency | `core/rules.py` | `legacy_where` vs `hidden_where` are exact complements |
| PII merge protection | `core/ingest.py` | `merge_detail_records()` preserves old values on empty fields |
| Bridge day-scoping | `core/bridgevalid.py` | Strict current-IST-day validation, fail-closed |
| Durable stop flags | `core/flags.py` | Separate flag files to prevent stale state overwrite |
| Relay circuit breaker | `core/relay.py` | Persistent dead-host state with TTL |
| Numeric text migration | `core/sq.py` | Converts TEXT '' to NULL for numeric columns |
| `per_page=0` fix | `core/store.py` | `limit=None` instead of `limit=0` (unlimited) |

---

## SUMMARY

| Severity | Count |
|----------|-------|
| Critical | 5 |
| High | 8 |
| Medium | 18 |
| Low | 10 |
| **Total** | **41** |

**Top 3 priorities for remediation:**
1. Fix `client_ip()` IP spoofing (C-1) - enables brute-force bypass
2. Fix world-writable unix socket (C-2) - local privilege escalation
3. Add authentication to PayU callback (C-3) - payment fraud risk

**Secondary priorities:**
- Remove global `os.replace` monkey-patch (H-6)
- Remove hardcoded relay URLs and terminal ID (H-2, C-5)
- Fix XSS in PayU callback HTML (H-2)
- Add rate limiting to public signup (H-4)

---

*Report generated by OpenCode Security Audit Agent. All findings are based on static code analysis of the ekart-smart directory at D:\Master data Scper for ekart\ekart-smart.*
