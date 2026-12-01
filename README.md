# Ekart Smart — Shipment Control

Flask web app jo TMS **shipment + bag search** (single & bulk), **item matching**
aur **delivery boy / telecaller lead assignment** ko ek jagah manage karta hai —
light-theme dashboard, filters, sortable tables, detail cards, event timeline,
Google Sheet sync aur Excel/CSV export.

> **Data source:** VPN laptop `DESKTOP-3631OUD` → byethost relay → internal TMS
> (`10.24.1.71`). App kabhi directly TMS se nahi baat karta — sab relay ke
> through jaata hai.

---

## Hosting (Hostinger) — deployment notes

| Layer | Kya hai |
|---|---|
| Web server | LiteSpeed (`public_html` = git auto-deploy target) |
| Front controller | `front.php` — har dynamic request Python app tak UNIX socket se |
| App server | `waitress` (`serve.py`) — socket: `<domain>/app.sock` |
| Private data | `<domain>/private` (web root ke bahar) — `.htaccess` se bhi block |
| Restart | `front.php` khud app + supervisor start karta hai (auto-heal) |
| Supervisor | `supervise.sh` — har 20s socket check, crash par restart |

### Auto-heal (site khud apna aap wapas aata hai)

Hostinger par **har background process ~60 minute baad host ke dusra kar
diya jaata hai** — SSH se start kiya ho ya PHP se, koi farak nahi padta
(live measure: ek PHP-spawned marker daemon bhi exactly 60 minute pe ruka).
Isi wajah se pehle site ek ghante se zyada down rehti thi.

Ab do cheezein saath me kaam karti hain:

1. **Process 60-minute limit tak pahunchte hi nahi** — `supervise.sh` 40
   minute baad apna successor ko handover kar deta hai (lock ke through,
   isliye na gap banta hai na do supervisor), aur app 45 minute baad refresh
   ho jaata hai. Chain chalta rehta hai, site 24x7 zinda rehti hai.
2. **Web context se self-heal** — `front.php` app + supervisor ko
   `pcntl_fork` + `pcntl_exec` se khud start karta hai (`exec` /
   `shell_exec` / `proc_open` is host par disabled hain). Isliye crash ya
   reboot ke baad **pehla visitor** hi site theek kar deta hai — koi cron
   job ki zaroorat nahi.

> Live test: app + supervisor + socket sab maar ke ek hi request se site
> **4.16s** me wapas aa gaya.

> Server par `start_sock.sh` / `supervise.sh` domain root me (web root ke
> bahar) rehte hain; repo me `deploy/` folder me version-controlled hain.
> `front.php` har request par repo wale scripts domain root me sync kar deta
> hai (mtime compare + atomic replace), isliye script ka naya version bina
> manual copy ke server tak pahunchta hai.

### Deploy ke baad app khud restart hota hai

Git auto-deploy sirf files replace karta hai — running Python process ke
memory me purana code rehta hai. Isliye naye route deploy ke baad 404 dete
(the app restart hone tak).

`start_sock.sh` har 20s par app code ka **naya mtime** compare karta hai
last app-start timestamp se; agar code naya hai to app restart ho jaata
hai. Isliye **push → deploy → restart** apne aap hota hai, manual step
ki zaroorat nahi.

> Static files (CSS / JS) bhi cached rehte hain — isliye unke URL par
> file-mtime based `?v=` lagta hai, jisse naya push turant dikhta hai.


### Search latency (kahan time jaata hai)

App → relay → VPN laptop → TMS ka chain 4 stages se guzarta hai. Har stage
optimize kiya gaya hai:

| Stage | Pehle | Ab |
|---|---|---|
| App → relay (TLS handshake) | 0.6s / call | **0.2s** (keep-alive `requests.Session`) |
| Relay → VPN laptop (claim) | **30-60s** (worker ka cycle) | **~2s** (worker me dedicated proxy-poller thread) |
| CSRF token | har config refresh par 20s page fetch | **session-bound cache** (1 ghanta) |
| TMS call | — | 4-5s (asli server time) |

Result: single tracking ID **~7s**, 950-ID bulk **~10s**, 100 bags **~6s**.

> Worker ka `relay_worker.py` (VPN laptop pe chalta hai) is repo me nahi hai —
> wo `hosting_relay/` folder me hai aur relay se `push_update` se distribute hota hai.

Notes:
- `.htaccess` me LiteSpeed ka `[P]` reverse-proxy **kaam nahi karta** (302 deta hai),
  isliye PHP front-controller + UNIX socket use kiya gaya hai.
- Site PHP me `exec` / `proc_open` **disabled** hain — isliye `composer.json`
  mat add karein (Hostinger ka deploy composer step fail ho jata hai).
  `pcntl_fork` + `pcntl_exec` available hain, wahi app start karne ke liye
  use hote hain.
- Host har background process ko ~60 minute baad maar deta hai (SSH ya PHP,
  dono me) — isliye supervisor aur app dono time-limit se pehle renew hote
  hain, aur app **web request se** start hota hai.
- `data/*.json` `.gitignore` me hai → Hostinger publish inhe overwrite nahi karta,
  isliye server par saved TMS results deploy ke baad bhi safe rehte hain.
  Fresh clone / naye domain ke liye seed dataset yahan se laao:
  `python tools/restore_seed_data.py` (git history se sanitize dataset).

---

## Features

| View | Kya hai |
|---|---|
| **Dashboard** | KPI cards, status donut, ageing buckets, hub bars, shipment mix, exception watchlist |
| **Smart Search** | 4 modes — Single Tracking ID · Bulk Tracking IDs · Single Bag ID · Bulk Bag IDs. Optional **bridge number + PIN**. Result app data me merge hota hai |
| **Shipments** | 48-column table — search, 7 filters, sort on any column, pagination, row-click detail modal |
| **Bags** | Bulk bag search ka poora dataset (397 bags → 19,528 shipments) + status/hub breakdown |
| **Items** | Line-item listing (1 row per item) |
| **Item Match** | Same-item groups — **size / quantity / pack ignore** hote hain. Har group me shipment count, COD, hubs, status split |
| **Leads** | Delivery boy (DP) + Telecaller (TC) assignment board, bulk assign/clear, auto-assign (pincode map + round-robin), Google Sheet sync, CSV export |
| **Relay Health** | Live VPN laptop status, relay queue depth |

### Smart Search modes

| Mode | TMS call | Limit |
|---|---|---|
| `shipment_single` | `multi-track` + per-ID `/track` (parallel) | 20 IDs, dono calls ek saath |
| `shipment_bulk` | `POST /v1/shipment/multi-track` | 3000 IDs / 1 call |
| `bag_single` | `POST /v1/loadservice/bag/multi-track` (1 ID) | 20 IDs |
| `bag_bulk` | `POST /v1/loadservice/bag/multi-track` | 150 bags / call (300 → HTTP 500) |

Bridge number + PIN ke liye **telecaller ka registered mobile** chahiye —
Smart Search me daal kar **Save** dabao (private config me store hota hai).

### Exports

Top bar ke **Export** menu se 4 format milte hain (filters ke saath bhi):

| Format | Route | Kya hai |
|---|---|---|
| Excel | `/api/export.xlsx` | multi-sheet workbook (Shipments / Items / Bags / Summary) |
| CSV | `/api/export.csv` | flattened CSV, UTF-8 BOM (Excel me direct khulta hai) |
| TXT | `/api/export.txt` | plain-text report, tab-separated, one shipment per line |
| JSON | `/api/export.json` | raw JSON — har shipment ka har field, kuch drop nahi |

- `/api/assignments.csv` — DP/TC assignment sheet
- Filters lagane ke baad bhi export chalta hai (same query string)
- Export hamesha **saare matching rows** deta hai (pagination nahi lagti)

---

## Quick start (local)

```bash
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5000
```

### Admin login — 3 tarike (priority order)

1. **Env vars** (hosting ke liye recommended):
   ```bash
   # Windows PowerShell
   $env:EKART_ADMIN_ID="<admin-id>"
   $env:EKART_ADMIN_PASS="<password>"

   # Linux/macOS
   export EKART_ADMIN_ID="<admin-id>"
   export EKART_ADMIN_PASS="<password>"
   ```
2. **First-run setup screen** — env vars set nahi kiye to pehli baar app
   kholne par login page par **"Pehli baar setup"** form aata hai. Apna
   Admin ID + password khud set karo (`data/private/admin.json` me save).
   Ye sabse aasaan tarika hai — SSH/FTP ki zaroorat nahi.
3. **Private file** — `data/private/admin.json` me `{"id": "...", "pass": "..."}`
   manually likh do (gitignored hai).

Baaki env vars:

```bash
export EKART_RELAY_SECRET="<relay-secret>"
export EKART_SESSION_SECRET="<long-random>"
```

`config.example.env` me saare env vars documented hain. `.env` kabhi commit
mat karo (`.gitignore` me hai).

---

## Data files

```
data/
├── shipments.json    # bulk search (multi-track) ka flattened data
├── items.json        # 1 row per item
├── bags.json         # bulk bag search data + shipment→bags index
├── meta.json         # counts + status breakdown
└── private/          # ⚠️ PII + staff data — gitignored, public repo me nahi jata
    ├── detail_pii.json    # customer name / address
    ├── admin.json         # admin login id + password
    ├── settings.json      # telecaller bridge phone
    ├── relay_secret.txt   # TMS relay secret (env var ki jagah)
    ├── credentials.json   # Google Sheet service account
    ├── team.json          # delivery boys + telecallers
    ├── assignments.json   # DP/TC assignments
    ├── bridge.json        # bridge number + PIN
    └── session.key        # Flask session secret
```

> `data/private/relay_secret.txt` de kar env var ki zaroorat nahi — FTP se
> upload kar sakte ho. Priority: `EKART_RELAY_SECRET` env > private file.

### Data regenerate karna

```bash
# shipments (raw TMS multi-track JSON se)
python tools/build_data.py --mt <raw_mt.json> --detail <raw_detail.json> --out data --public

# bags (raw TMS bag multi-track JSON se)
python tools/build_bags_data.py <raw_bags.json>
```

`--public` flag PII (customer name/address) aur payment transaction IDs hata
deta hai — public repo ke liye yahi use karo.

### App se data merge (recommended)

App andar se search karte hi naye results **merge** hote hain — dataset kabhi
overwrite nahi hota, sirf badhta hai:
- `core/ingest.py` → `merge_shipments()`, `merge_bags()`, `merge_bridge()`

---

## API

| Endpoint | Description |
|---|---|
| `GET /api/meta` | overview + facets + item-match summary + assigned count + bridge phone |
| `GET /api/shipments` | filter/sort/paginate |
| `GET /api/shipments/<id>` | one shipment (+ PII detail + timeline + bridge) |
| `GET /api/bags` | bulk bag dataset + summary |
| `GET /api/bags/<bag_id>` | one bag |
| `GET /api/shipment-bags/<shipment_id>` | kis bag(s) me hai |
| `GET /api/items` | items list |
| `GET /api/facets` | filter dropdown values |
| `GET /api/item-match` | same-item groups (size/qty ignored) |
| `GET /api/team` | delivery boys + telecallers |
| `POST /api/team` | member add |
| `POST /api/team/import` | paste se bulk team import |
| `POST /api/team/sheet` | Google Sheet `Login` tab se team import |
| `GET /api/leads` | lead board (shipment + DP/TC) |
| `GET /api/assignments` | assignments list |
| `POST /api/assign` | `{"ids": [...], "dp": "mobile", "tc": "mobile"}` |
| `POST /api/unassign` | `{"ids": [...]}` |
| `POST /api/auto-assign` | pincode map + round-robin auto assign |
| `POST /api/sheet-sync` | assignments → Google Sheet `Print` tab (col K = DP, col N = TC) |
| `GET /api/assignments.csv` | assignment CSV |
| `GET /api/export.csv` | CSV download |
| `GET /api/export.txt` | plain-text report download |
| `GET /api/export.json` | raw JSON report download |
| `GET /api/export.xlsx` | Excel download |
| `GET /api/status` | relay + VPN laptop health |
| `POST /api/smart-search` | `{"mode": ..., "ids": ..., "with_bridge": true, "save": true}` |
| `POST /api/bridge/<id>` | on-demand bridge number + PIN |
| `GET/POST /api/settings` | private settings (bridge phone) |
| `POST /api/admin/credentials` | admin id/pass change |
| `POST /api/refresh` | bulk search (`{"ids": [...], "mode": "shipments"\|"bags"}`) |
| `POST /api/login` / `POST /api/logout` | session login/logout |

### Query parameters (`/api/shipments`)
`q` (search), `group`, `status`, `hub`, `tier`, `type`, `delivered`,
`promise`, `bag`, `attempts`, `days`, `from`, `to`, `sort`, `order`,
`page`, `per_page` (max 500).

---

## Google Sheet (team + leads)

Sheet id: `1lBo4JQRdefOSTroyWVCg_TijT4J-Hk5tBKkRhx8N3eg`

| Tab | Use |
|---|---|
| `Login` | team import — col A id, B pass, C name, D active, N approved, O role (`dp` = delivery boy, blank = telecaller) |
| `hubs` | auto-assign pincode map — col A pincode, C user, D mobile |
| `Print` | assignment sync — **col K = DELIVERY PARTNER**, **col N = Telecaller Partner** |

`DeliveryBoyApp` aur `TeleCallerApp` bhi `Print` tab se hi padhte hain, isliye
sync karne ke baad dono apps me hi assignment dikhega.

Service-account credentials `EKART_SHEET_CREDENTIALS` env se ya
`credentials_python.json` se (gitignored) padhi jaati hain.

---

## TMS bulk-search limits (measured)

| Endpoint | Chunk | Notes |
|---|---|---|
| `POST /v1/shipment/multi-track` | **3000 IDs / 1 call** | 950 IDs = 16 KB request → 41 s, 950/950 found |
| `POST /v1/loadservice/bag/multi-track` | **150 bags / call** | 300 bags pe server **HTTP 500** deta hai — 150 safe hai |

Dono endpoints chunk fail hone par **aapne aap half-split** karke retry karte
hain, isliye bada batch bhi safe hai.

Bag multi-track response me har bag ke 8 fields aate hain:
`bag_tracking_id`, `bag_status`, `shipment_ids[]`, `consignment_id`,
`source_hub_name`, `destination_hub_name`, `current_hub_name`,
`bag_receive_time`.

### Session / CSRF

TMS BFF ko `session` cookie + asli `csrf-token` chahiye. App ye relay ke
`get_config` se leta hai aur cache karta hai. Token expire (HTTP 401) hone par
app **khud** VPN laptop ko `SESSION REFRESH` command bhej ke naya session laata
hai — user ko kuch nahi karna padta.

### VPN off?

VPN down hone par relay job **pending** reh jata hai (koi error nahi aata).
Isliye app har search se pehle relay se VPN laptop ka live status check karta
hai (2-3 second) aur VPN OFF hua to **turant clear message** dikhata hai —
3 minute tak wait karne ki zaroorat nahi.

Worker `VPN ON (server HTTP 500)` dikha raha ho to matlab **tunnel up** hai,
error TMS server-side hai (expired session) — app us case me khud
**SESSION REFRESH** karke dubara try karta hai.

---

## Item matching (size / quantity ignore)

`core/match.py` item name ko normalise karta hai:

| Hataya jata hai | Example |
|---|---|
| pack / quantity | `(Pack of 2)`, `pack of 3`, `x2`, `3 Women's T-Shirts` |
| volume / weight | `500ml`, `2 kg`, `12 inch` |
| freebie | `Buy 1 Get 1 Free`, `free` |
| size tokens | `M`, `L`, `XL`, `XXL`, `Large`, `Small`, `Medium`, `Size: M` |
| bracket groups | `(Black & Grey, M)`, `[A-127]` |

Isliye *"Lycra Men's Track Pants"*, *"Lycra Men's Track Pants./"* aur
*"Lycra Men's Track Pants (Black & Grey, M) (Pack of 2)"* — teenon **ek hi
group** me aa jaate hain aur shipment count jod di jaati hai.

---

## Deployment

- **Hostinger (Python app / Passenger):** → [`DEPLOY_HOSTINGER.md`](DEPLOY_HOSTINGER.md)
- **GitHub:** `git push` — repo me deploy files already hain
  (`passenger_wsgi.py`, `.htaccess`, `requirements.txt`)

---

## Security notes

- Relay secret **sirf env var** se — code me hard-coded nahi.
- Admin password code me nahi — env var ya `data/private/admin.json` me.
- `data/private/` (customer names, addresses, staff mobiles, assignments,
  bridge numbers) `.gitignore` me hai.
- Payment transaction IDs public build me hata diye jaate hain
  (`core/ingest.py::_sanitize_public`).
- GitHub repo **private** hai (`Ashuv3555/ekart-smart-`) — phir bhi PII
  kabhi commit nahi hota, defense-in-depth ke liye data sanitize rahega.
- Is app me **customer phone number** nahi hai — TMS server-side mask karta hai
  (`**********`). Customer se contact ka tareeka **bridge number + PIN** hai.

---

## Tests

```bash
python _selftest.py
```

Offline self-test — koi real Chrome nahi, koi real Telegram message nahi, koi
Accops login nahi. Compile + data integrity + item matching + team/assignments
+ AES challenge solver + API contract + secret scan cover karta hai.

---

## Stack

Python 3.9+ · Flask 3 · openpyxl · vanilla JS/CSS (koi CDN nahi — har hosting
pe chalta hai) · Passenger (Hostinger) ya `python app.py` (local)
