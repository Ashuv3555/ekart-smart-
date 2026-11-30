# Hostinger Deployment — Ekart Smart

Hostinger shared hosting pe do options hain. Dono me `git` se deploy hota hai
(GitHub repo already push ho chuka hai).

---

## Option A — Python App (Passenger) · RECOMMENDED

Ye zaroori hai agar aapko **live bulk search** chahiye (app ke andar se
Refresh button) — wo relay secret env var se chalti hai.

### 1. hPanel → Python App
- hPanel → **Advanced** → **PHP & Python** → **Python App**
- **Python version:** 3.11 ya 3.12
- **Application root:** `~/domains/<domain>/public_html` (ya app ka folder)
- **Application URL:** `ekart-smart.<domain>` (ya `<domain>/ekart-smart`)
- **Application startup file:** `passenger_wsgi.py`

### 2. Code upload
**hPanel → Git** tab me:
- Repository: `https://github.com/Ashuv3555/ekart-smart-.git`
- Branch: `main`
- **Deployment command:**
  ```bash
  cd ~/domains/<domain>/public_html && git pull origin main && \
  pip install --user -r requirements.txt
  ```

Ya manual (hPanel File Manager → upload ZIP → extract), ya SFTP/FTP.

### 3. Environment variables
hPanel → Advanced → PHP & Python → Python App → **Environment variables**:

```
EKART_RELAY_SECRET = <relay secret>
EKART_RELAY_URL    = https://ekart.byethost7.com/api/relay.php
EKART_PREFER_HOST  = DESKTOP-3631OUD
EKART_TMS_BASE     = http://10.24.1.71
EKART_MAX_CHUNK    = 3000
EKART_BAG_MAX_CHUNK= 150
EKART_DATA_DIR     = ./data
PORT               = 5000
```

> `EKART_RELAY_SECRET` hi ek sensitive value hai — GitHub repo me kabhi na ho.

### 4. Verify
```
https://<your-app-url>/health        → {"ok":true,"shipments":950}
https://<your-app-url>/api/meta       → dashboard JSON
```

### Common issues

| Problem | Fix |
|---|---|
| `ModuleNotFoundError: flask` | `pip install --user -r requirements.txt` deploy command me chalao |
| 500 on every request | startup file `passenger_wsgi.py` exactly likha ho? |
| Data khaali dikh raha hai | `data/` folder upload hua ya nahi — `ls public_html/data` check karo |
| Refresh button "relay secret set nahi" | env var set karo (step 3) + Python app restart |
| Permission error | `chmod -R 755 public_html/data` |

---

## Option B — Static-only (PHP/HTML hosting)

Agar plan me **Python support nahi** hai, app ka dashboard static data
(`data/*.json`) se chalega:

1. `data/shipments.json`, `data/items.json`, `data/bags.json`, `data/meta.json`
   aur `static/` + `templates/index.html` upload karo.
2. `.htaccess` me Python wala `<IfModule mod_passenger.c>` block hata do.
3. Bas `/api/*` endpoints kaam nahi karenge (no Flask) — filters ke liye
   `data/shipments.json` directly fetch karna padega.

Is option me **live refresh** nahi hoga, sirf snapshot data.

---

## Data refresh (server pe)

Bulk search naya data lane ke liye options:

**A) App ke andar** — Refresh button → `POST /api/refresh` → relay → save →
dashboard turant update. (Python app me hi kaam karta hai.)

**B) Local machine se** — relay wahi hai jo Hostinger se reachable hai, to
local se bhi chala sakte ho:
```bash
# local (Windows)
set EKART_RELAY_SECRET=<secret>
python _bulk_search_big.py        # shipments
python _bulk_bag_search.py        # bags
# phir data/ files server pe upload
```

**C) Git auto-deploy** — `data/` folder repo me hai (PII ke alawa), to GitHub
push karte hi Hostinger ka `git pull` naya data le aayega.

---

## Troubleshooting: SSH se deploy

Is account ka shell `/sbin/nologin` hai (exec_command + SFTP dono blocked), is
liye **FTP** use karo:

```bash
# Hostinger FTP host hamesha ftp.<domain> hota hai
ftp ftp.<your-domain> 21
# user: u753709245
# password: <account password>
```

Ya hPanel → File Manager → File Manager → Upload.

> FTP/SFTP ke liye **domain** chahiye — IP pe login nahi hota (virtual host
> check hota hai). Domain pata karne ke liye hPanel → Domains dekho.
