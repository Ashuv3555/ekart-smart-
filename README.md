# Ekart Smart — Shipment Control

Flask web app jo TMS **bulk search** data (multi-track) aur **bulk bag search**
data ko manage karta hai — dashboard, filters, sortable tables, detail cards,
event timeline aur Excel/CSV export.

> **Data source:** VPN laptop `DESKTOP-3631OUD` → byethost relay → internal TMS
> (`10.24.1.71`). App kabhi directly TMS se nahi baat karta — sab relay ke
> through jaata hai.

---

## Features

| View | Kya hai |
|---|---|
| **Dashboard** | KPI cards, status donut, ageing buckets, hub bars, shipment mix, exception watchlist |
| **Shipments** | 48-column table — search, 7 filters, sort on any column, pagination, row-click detail modal |
| **Bags** | Bulk bag search ka poora dataset (397 bags → 19,528 shipments) + status/hub breakdown |
| **Items** | Line-item listing (1 row per item) |
| **Relay Health** | Live VPN laptop status, relay queue depth |
| **Refresh** | App se hi bulk search chalao — shipment ya bag mode (relay ke through) |

### Exports
- `/api/export.xlsx` — multi-sheet Excel (Shipments / Items / Bags / Summary)
- `/api/export.csv` — flattened CSV, UTF-8 BOM (Excel me direct khulta hai)
- Filters lagane ke baad bhi export chalta hai (same query string)

---

## Quick start (local)

```bash
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5000
```

Optional — live bulk search ke liye relay secret:
```bash
# Windows PowerShell
$env:EKART_RELAY_SECRET="<secret>"
# Linux/macOS
export EKART_RELAY_SECRET="<secret>"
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
└── private/          # ⚠️ PII — gitignored, public repo me nahi jata
    └── detail_pii.json
```

### Data regenerate karna

```bash
# shipments (raw TMS multi-track JSON se)
python tools/build_data.py --mt <raw_mt.json> --detail <raw_detail.json> --out data --public

# bags (raw TMS bag multi-track JSON se)
python tools/build_bags_data.py <raw_bags.json>
```

`--public` flag PII (customer name/address) aur payment transaction IDs hata
deta hai — public repo ke liye yahi use karo.

---

## API

| Endpoint | Description |
|---|---|
| `GET /api/meta` | overview + facets + has_detail |
| `GET /api/shipments` | filter/sort/paginate |
| `GET /api/shipments/<id>` | one shipment (+ PII detail + timeline) |
| `GET /api/bags` | bulk bag dataset + summary |
| `GET /api/bags/<bag_id>` | one bag |
| `GET /api/shipment-bags/<shipment_id>` | kis bag(s) me hai |
| `GET /api/items` | items list |
| `GET /api/facets` | filter dropdown values |
| `GET /api/export.csv` | CSV download |
| `GET /api/export.xlsx` | Excel download |
| `GET /api/status` | relay + VPN laptop health |
| `POST /api/refresh` | bulk search (`{"ids": [...], "mode": "shipments"\|"bags"}`) |

### Query parameters (`/api/shipments`)
`q` (search), `group`, `status`, `hub`, `tier`, `type`, `delivered`,
`promise`, `bag`, `attempts`, `days`, `from`, `to`, `sort`, `order`,
`page`, `per_page` (max 500).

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

---

## Deployment

- **Hostinger (Python app / Passenger):** → [`DEPLOY_HOSTINGER.md`](DEPLOY_HOSTINGER.md)
- **GitHub:** `git push` — repo me deploy files already hain
  (`passenger_wsgi.py`, `.htaccess`, `requirements.txt`)

---

## Security notes

- Relay secret **sirf env var** se — code me hard-coded nahi.
- `data/private/` (customer names, addresses) `.gitignore` me hai.
- Payment transaction IDs public build me `***REDACTED***` hote hain.
- Is app me **customer phone number** nahi hai — TMS server-side mask karta hai
  (`**********`). Customer se contact ka tareeka bridge number + PIN hai, jo
  is build me deliberately **skip** kiya gaya hai.

---

## Stack

Python 3.9+ · Flask 3 · openpyxl · vanilla JS/CSS (koi CDN nahi — har hosting
pe chalta hai) · Passenger (Hostinger) ya `python app.py` (local)
