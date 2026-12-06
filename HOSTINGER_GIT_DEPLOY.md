# Hostinger Deploy — GitHub Auto-Deploy (screen-by-screen)

Repo ab **PUBLIC** hai, isliye koi GitHub token ki zaroorat nahi.

```
Repo URL : https://github.com/Ashuv3555/ekart-smart-.git
Branch   : main
```

---

## Step 1 — hPanel me Python App banao

1. hPanel kholo → **Advanced** (left menu) → **PHP & Python**
2. **Python App** → **Create Python App**
3. Ye fields bharo:

| Field | Value |
|---|---|
| Python version | **3.11** (ya 3.12) |
| Application root | `~/domains/<domain>/public_html` |
| Application URL | `<domain>` (ya `ekart.<domain>`) |
| Application startup file | **`passenger_wsgi.py`** |

4. **Create** dabao. Python app ban jayega (2-3 min lagte hain).

---

## Step 2 — Git connect karo (auto-deploy)

1. **Advanced → Git** tab
2. **Add repository**:
   - **Repository URL**: `https://github.com/Ashuv3555/ekart-smart-.git`
   - **Branch**: `main`
   - **Repository path**: `~/domains/<domain>/public_html/ekart-smart`
3. **Deployment command**:

   ```bash
   cd ~/domains/<domain>/public_html/ekart-smart && \
   git pull origin main && \
   pip install --user -r requirements.txt
   ```

4. **Save** / **Deploy** dabao → hPanel pull karega + deps install karega.

> Auto-deploy ON karne ke liye same Git screen me checkbox
> **"Enable auto-deploy"** rakho.

---

## Step 3 — Environment variables

**Advanced → PHP & Python → (your app) → Environment variables**

Ye 2 zaroori hain:

```
EKART_RELAY_SECRET  = <relay secret>
EKART_SESSION_SECRET= <random 64-hex>
```

Random secret: `python -c "import secrets;print(secrets.token_hex(32))"`

Optional (bina inke bhi app chalta hai):

```
EKART_RELAY_URL     = https://humanrightswing.in/api/relay.php
EKART_RELAY_FALLBACKS = https://ekart.byethost7.com/api/relay.php
EKART_PREFER_HOST   = DESKTOP-3631OUD
EKART_TMS_BASE      = http://10.24.1.71
EKART_MAX_CHUNK     = 3000
EKART_BAG_MAX_CHUNK = 150
EKART_PROXY_WAIT    = 120
EKART_CSRF_TTL      = 900
EKART_DATA_DIR      = ./data
EKART_ADMIN_ID      = <admin login id>
EKART_ADMIN_PASS    = <admin password>
EKART_BRIDGE_PHONE  = <telecaller mobile>
EKART_SHEET_CREDENTIALS = /home/<user>/credentials_python.json
```

> Env change ke baad app **restart** zaroori hai (hPanel → app → Restart).

---

## Step 4 — `data/private/` folder banao

Ye folder repo me nahi hota (gitignored), isliye server pe khud banana padega.
Git se nahi milega — FTP ya File Manager se:

```
public_html/ekart-smart/data/private/
```

Inside (optional but useful):

| File | Kya hai |
|---|---|
| `credentials.json` | Google Sheet service account (team import + lead sync) |
| `detail_pii.json` | customer names/addresses (950 shipment ka private store) |
| `relay_secret.txt` | relay secret — env var ki jagah (same value) |
| `admin.json` | `{"id":"...","pass":"..."}` — env nahi diya to setup screen se |
| `team.json` | 68 team members (13 DP + 55 TC) |
| `assignments.json` | 950 DP/TC assignments |

Permissions: `chmod -R 775 public_html/ekart-smart/data/private`

---

## Step 5 — Verify

```
https://<your-app-url>/health   →  {"ok":true,"shipments":950}
https://<your-app-url>/          →  login page (pehli baar setup form)
```

1. Login kholo → **"Pehli baar setup"** form aayega → admin ID + password
   set karo (jo aapne choose kiya) → app andar.
2. **Smart Search** → telecaller mobile daal kar **Save** (bridge number ke liye)
3. **Leads** → **Import Google Sheet** → **Auto-assign all** → **Sync to Sheet**

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "ModuleNotFoundError: flask" | deploy command me `pip install --user -r requirements.txt` chalao |
| Git pull fail | repo public hai — token mat daalo. "Force pull" toggle ON karo |
| 500 har request par | startup file exactly `passenger_wsgi.py` hona chahiye |
| Data khaali | `data/` folder `public_html/ekart-smart/data` me hai? `git pull` ke baad dekho |
| Search par "VPN OFF" | VPN laptop `DESKTOP-3631OUD` ka VPN on nahi — wait karo |
| Login page par "Galat ID ya password" | env vars set karke app restart karo |
| `data/private` likhne me error | `chmod -R 775` lagao |
| Sheet sync nahi ho raha | `credentials.json` upload + `EKART_SHEET_CREDENTIALS` path check karo |

---

## Git se kya aata hai / kya nahi

**Aata hai:** app code, templates, static, `data/shipments.json`,
`data/items.json`, `data/bags.json`, `data/meta.json`, `requirements.txt`,
`.htaccess`, `passenger_wsgi.py`

**Nahi aata (gitignored, private):** `data/private/` ke saare files,
`.env`, `credentials_python.json`, logs
