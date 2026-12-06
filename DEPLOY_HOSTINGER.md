# Hostinger Deployment — Ekart Smart

Hostinger shared hosting pe do options hain. Dono me `git` se deploy hota hai
(GitHub repo already push ho chuka hai).

---

## Option A — Python App (Passenger) · RECOMMENDED

Ye zaroori hai agar aapko **live search** chahiye (Smart Search / Refresh) —
wo relay secret env var se chalti hai.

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
EKART_RELAY_SECRET  = <relay secret>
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
EKART_SESSION_SECRET= <long random string>
EKART_BRIDGE_PHONE  = <telecaller mobile for bridge numbers>
EKART_SHEET_CREDENTIALS = /home/<user>/credentials_python.json
PORT                = 5000
```

> Ye **saare** sensitive hain — GitHub repo me kabhi na hon.
> `EKART_SESSION_SECRET` ke liye: `python -c "import secrets;print(secrets.token_hex(32))"`

**Env vars ke bina bhi app chal sakta hai** (FTP upload wala flow):
- relay secret → `data/private/relay_secret.txt`
- admin ID/pass → pehli baar ka setup screen
- session secret → auto-generate (`data/private/session.key`)
- bridge phone → Smart Search me Save button
- Sheet credentials → `data/private/credentials.json`

Bas `EKART_RELAY_SECRET` + `EKART_SESSION_SECRET` env me daal do — baaki
optional hai.

### 4. Admin login
- **Sabse aasaan:** app pehli baar kholo → login page par **"Pehli baar setup"**
  form aayega → apna Admin ID + password daal do → set ho jayega
  (`data/private/admin.json` me, gitignored).
- Ya env vars se set karo (recommended production):
  `EKART_ADMIN_ID` / `EKART_ADMIN_PASS`.
- App start hote hi server log me `[AUTH] ...` line aati hai — yahan se bhi
  pata chal jata hai ki credentials set hain ya nahi.
- Password baad me change karna ho → app kholo → `POST /api/admin/credentials`
  `{"id": "...", "pass": "..."}`.

> ⚠️ `data/private/` folder **writable** hona chahiye, warna setup save nahi
> hoga. Check: `chmod -R 775 public_html/data/private`.

### 5. Google Sheet (team + leads)
- `credentials_python.json` (service account) ko `data/private/` ya app root me
  rakho, ya `EKART_SHEET_CREDENTIALS` env se path do.
- App me **Leads → Import Google Sheet** dabao → `Login` tab se team import
  (68 members: 13 delivery boy + 55 telecaller).
- Assignment ke baad **Leads → Sync Sheet** → `Print` tab me col K (DP) aur
  col N (Telecaller) update — `DeliveryBoyApp` / `TeleCallerApp` wahi padhte hain.

> `data/private/` repo me nahi hota (gitignored) — server pe ye khud banana
> padta hai:
>
> ```bash
> mkdir -p public_html/data/private
> chmod -R 775 public_html/data/private
> # sheet credentials (optional)
> cp credentials_python.json public_html/data/private/
> ```
>
> Jo private files GitHub pe nahi jaate: `admin.json`, `settings.json`
> (bridge phone), `team.json`, `assignments.json`, `bridge.json`,
> `detail_pii.json` (customer names/addresses), `session.key`.
>
> Server pe chalu karne ke baad:
> - Admin → login page par **setup form** se ID/password set karo
> - Smart Search → **bridge phone** daal kar **Save** dabao
> - Leads → **Import Google Sheet** → **Auto-assign all** → **Sync to Sheet**

### 6. Verify
```
https://<your-app-url>/health        → {"ok":true,"shipments":950}
https://<your-app-url>/               → login page (admin login zaroori)
https://<your-app-url>/api/meta       → dashboard JSON (login ke baad)
```

### Common issues

| Problem | Fix |
|---|---|
| `ModuleNotFoundError: flask` | `pip install --user -r requirements.txt` deploy command me chalao |
| 500 on every request | startup file `passenger_wsgi.py` exactly likha ho? |
| Data khaali dikh raha hai | `data/` folder upload hua ya nahi — `ls public_html/data` check karo |
| Login page par "Galat ID ya password" | env vars set karo + Python app **restart** (env change ke baad restart zaroori) |
| Refresh button "relay secret set nahi" | env var set karo (step 3) + Python app restart |
| Permission error (data/private likhne me) | `chmod -R 755 public_html/data` ya `chmod -R 775 public_html/data/private` |
| Search par "VPN OFF" message | VPN laptop `DESKTOP-3631OUD` ka VPN on nahi hai — app wait karega, koi login nahi karna |
| Relay `certificate has expired` | app apne aap unverified fallback use karta hai; cert renew ho jaye to verification wapas on ho jata hai |

---

## Option B — Static-only (PHP/HTML hosting)

Agar plan me **Python support nahi** hai, app ka dashboard static data
(`data/*.json`) se chalega:

1. `data/shipments.json`, `data/items.json`, `data/bags.json`, `data/meta.json`
   aur `static/` + `templates/index.html` upload karo.
2. `.htaccess` me Python wala `<IfModule mod_passenger.c>` block hata do.
3. Bas `/api/*` endpoints kaam nahi karenge (no Flask) — filters ke liye
   `data/shipments.json` directly fetch karna padega.

Is option me **live search**, **login**, **leads** aur **item match API**
nahi chalega — sirf snapshot data.

---

## Data refresh (server pe)

Naya data lane ke liye options:

**A) App ke andar** — Smart Search ya Refresh → relay → save → dashboard turant
update. (Python app me hi kaam karta hai.)

**B) Local machine se** — relay wahi hai jo Hostinger se reachable hai, to
local se bhi chala sakte ho:
```bash
# local (Windows)
set EKART_RELAY_SECRET=<secret>
python _bulk_bag_search.py        # bags
# phir data/ files server pe upload
```

**C) Git auto-deploy** — `data/` folder repo me hai (PII ke alawa), to GitHub
push karte hi Hostinger ka `git pull` naya data le aayega.

> ⚠️ `data/private/` **repo me nahi** hai — assignments, team, PII aur bridge
> numbers server pe local rehte hain. Git se deploy karte waqt ye files
> server pe manually create/sync karne padenge.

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

### Ya ZIP upload (domain ke bina)

`ekart-smart-deploy.zip` (repo root me) me poora app hai — `data/` public
files ke saath, `data/private/` aur secrets ke bina.

1. hPanel → **File Manager** → `public_html` → **Upload** → ZIP
2. Extract karo (ya app ko `ekart-smart/` folder me rakho)
3. `data/private/` folder banao aur writable karo (`chmod 775`)
4. Python App → startup file `passenger_wsgi.py`, root `public_html/ekart-smart`
5. App kholo → setup screen par admin ID/password set karo
