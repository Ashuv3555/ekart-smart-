# Ekart Smart - Product flow (authoritative)

This document is the source of truth for how the system must work. Every
feature must fit into this flow; nothing else is built before it.

## 0. The chain (in order)

```
Bulk Bag IDs  ->  tracking IDs  ->  Bulk tracking search  ->  data set
      |
      v
Item list (products, count desc, checkbox)
      |
      v  (only checked items -> their shipments)
Single search (full customer record)
      |
      v
Assigned ACTIVE telecaller (bridge number already on the lead)
      |
      v
Telecaller app: call -> confirm -> submit (mobile / landmark / address / feedback)
      |
      v
Admin sees: who was called, how many attempts, delivered vs not
      |
      v
Delivery boy app: hub-wise parcels -> delivered / cancelled
```

## 1. Bulk bag search

* Input: many bag IDs at once.
* Output: every tracking ID inside those bags.
* One TMS call per chunk of **200 bags** (300+ bags makes TMS hang for 90s),
  chunks run **6 in parallel** - 600 bags in ~11s.

## 2. Bulk tracking search

* Input: many tracking IDs (the ~950 ID batch, `CMDC000641…/642…/643…`).
* Output: status, hub, item name, COD, dispatch time, promise date, attempts.
* **No bridge number and no PIN for bulk search** (requirement).
* One TMS call for up to 3000 IDs - 950 IDs in ~10s.

## 3. Item list (the selection step)

* Built from the bulk result: every product, how many shipments it has,
  total COD, hubs.
* Name matching **ignores size / pack / quantity** (same rule as Item Match).
* Sorted **by shipment count, most first** (descending).
* Every row has a **checkbox**.
* "Save selected" persists the selection and continues with **only the
  selected items' shipments**.

## 4. Single search (the customer record)

* For every shipment of the selected items: the complete record.
* The TMS gives: customer name, address1, address2, city, state, pincode,
  hub, bag, events, attempts, COD.
* The TMS does **not** give the customer mobile number - the telecaller
  collects it during the call (that is why the app has the field).
* All fields are shown, **contact details (name / address / mobile / landmark)
  at the top**, then the operational fields.

## 5. Telecaller hand-off

* Every lead has a telecaller assigned; only **active** telecallers get leads.
* The telecaller's **bridge number + PIN** are already on the lead
  (no waiting, no TMS call at assignment time).
* The telecaller app serves leads one by one: after **Submit** the status
  changes and the **next lead loads automatically**.

### Telecaller submit form (exact fields)

| Field | Meaning |
|---|---|
| Customer mobile number | confirmed on the call |
| Landmark | confirmed on the call |
| Other address | only if the customer gives one |
| Feedback | what the customer said |
| Submit | saves + moves to the next lead |

## 6. Admin call reporting

* Which leads were called, by which telecaller, **how many calls**.
* **Delivered vs not delivered** split.
* A separate list of **delivered tracking IDs**.
* A separate list of **cancelled orders**: who cancelled and the status.

## 7. Delivery boy: hub-wise work

* Delivery partners are assigned **one hub each**.
* A delivery boy sees **only the parcels of his hub** - no area sorting,
  no manual picking.
* Marking **delivered** or **cancelled** from the delivery app updates the
  admin lists immediately.

## 8. Bridge numbers

* **Telecaller**: the telecaller's own bridge number (+ PIN) on each lead.
* **Delivery boy**: the hub's delivery boy gets his bridge number on
  **every tracking ID of that hub**, with **no delay** - assigned locally
  the moment the hub assignment exists, never blocked on a TMS call.

## 9. Accounts (web app + both apps)

* **Sign up** as telecaller and as delivery boy (web app and the app itself).
* Login for both roles.
* The apps talk to the **same API** as the web app, so all reporting is
  visible in the web app.

### 9.0 Two separate apps

| App | Folder | Package | What it does |
|---|---|---|---|
| **TeleCaller App** | `Apps/TeleCallerApp` | `com.telecallerapp` | calls the customer, confirms the order, call feedback |
| **Delivery Boy App** | `Apps/DeliveryBoyApp` | `com.deliveryboyapp` | sees his parcels, marks delivered / cancelled |

The mobile number decides which app a person must use:

| Profile role | App to install | Leads seen |
|---|---|---|
| Telecaller | TeleCaller App | his calls (route order) |
| Delivery boy | Delivery Boy App | his parcels (hub + area pincode + assignment) |
| Both | both apps | both |

Each app warns you when the wrong app is used for the account.

### 9.1 Connecting a team member to the apps

The apps are **team-linked**: a person's mobile number decides what he sees.

| Step | Where | What happens |
|---|---|---|
| 1 | Web app -> **Routes & Areas** -> card **4 · Create user** | name + mobile + password + role (telecaller / delivery boy) -> profile is created |
| 2 | Same card | the table shows every team member, the app each one must use, and a `connected / not created` chip |
| 3 | The app -> **EKART SMART** tab | the person signs in with that mobile number + password |
| 4 | Or the app -> **Sign up** | sign-up works too: if the mobile is already in the team list, the role and name are taken from the team list automatically; if it is new, the person is added to the team list so leads can be assigned |

* `POST /api/app/signup` (team role + name auto-filled, new members join the
  team list).
* `POST /api/app/users` (admin creates an account / resets a password) —
  **admin session only**.
* `GET  /api/app/users` (team list + connected state) — **admin session only**.
* `DELETE /api/app/users/<mobile>` (admin removes the account **and** all its
  tokens - the person can no longer sign in) — **admin session only**.

## 10. HR section (telecallers only)

* Who is **working**, who is **idle**, who is **live**, who is **offline**.
* What each telecaller is doing (calls done, leads pending, last activity).

## 11. Hard limits (learned from production)

| Limit | Value | Reason |
|---|---|---|
| nginx front proxy timeout | **60 s** | requests above it die with 504/307 |
| App search budget | **45 s** | returns partial data + a note |
| Bag multi-track chunk | **200 bags** | 300 bags hang for 90 s |
| Chunks in parallel | **6** | relay batch limit is 15 |
| Bridge calls per bulk request | **24** | one call takes 6-10 s |
| Process age on Hostinger | **60 min** | supervisor renews at 40, app at 45 |

## 12. Implementation order (priority) - STATUS

| # | Step | Status | Where |
|---|---|---|---|
| 1 | Item list with counts + sorting + checkboxes -> single search for the selection (async job, so it cannot hit the 60 s limit) | **DONE** | `GET /api/item-list`, `POST /api/jobs/single-search`, nav "Item List" |
| 2 | Bag popup: click a bag -> Excel-like list of its shipments (item name, COD, dispatch time) + bag ID column | **DONE** | `GET /api/bags/<id>`, modal in `static/js/app.js` |
| 3 | Tracking detail view: full data, contact details on top | **DONE** | `GET /api/shipments/<id>` + detail modal |
| 4 | Bridge number on delivery-boy hub assignment (instant) | **DONE** | `core/ops.py:set_hub` -> `bridge_for_hub` (no TMS call) |
| 5 | Telecaller submit form + auto next lead; delivery app delivered / cancelled | **DONE** | `POST /api/app/submit`, `POST /api/app/status` |
| 6 | Sign up for both roles (web app + apps) + API auth for the apps | **DONE** | `/api/app/signup`, `/api/app/login`, `/portal/login`, app `src/services/ekartApi.js` |
| 7 | Admin reporting: call log, call count, delivered list, cancelled list | **DONE** | `/api/calls`, `/api/calls/summary`, `/api/delivered`, `/api/cancelled` |
| 8 | Hub-wise delivery-boy assignment and hub-filtered leads | **DONE** | `/api/hubs` (POST/GET), `GET /api/app/leads` (DP) |
| 9 | HR section for telecaller status | **DONE** | `/api/hr` + nav "HR" |
| 10 | Tracking ID prefix exclusion - hidden in every view + exports + app API | **DONE** | `GET/POST /api/prefix-filter`, `core/store.py`, Dashboard card |
| 11 | 4th-character rule (4th char = P -> FMPP / MYEP / SDLP, every prefix) | **DONE** | `exclude_pos4` setting, `store._match_id`, Dashboard checkbox |

### 12.1 New API (web app + both mobile apps)

```
POST /api/app/signup          {name, mobile, password, role}  -> token
POST /api/app/login            {mobile, password}              -> token
GET  /api/app/me                                             -> user
POST /api/app/logout
POST /api/app/heartbeat        {state, current_lead}           -> HR live
GET  /api/app/leads?limit=200                                -> TC leads / DP parcels
POST /api/app/submit           {tracking_id, customer_mobile,
                                landmark, alt_address, feedback,
                                outcome}                       -> {next: lead}
POST /api/app/status           {tracking_id, status, note}     -> DP mark
GET  /api/app/hubs                                            -> DP hubs
```

Admin side: `/api/hubs` (GET/POST), `/api/calls`, `/api/calls/summary`,
`/api/delivered`, `/api/cancelled`, `/api/hr`, `/api/lead-status`,
`/api/item-list`, `/api/jobs/single-search`, `/api/jobs/bag-shipments`.

App account admin API: `GET/POST /api/app/users`,
`DELETE /api/app/users/<mobile>`.

### 12.2 New private files (gitignored, never public)

```
data/private/calls.json        every call attempt (who / when / feedback)
data/private/lead_status.json  lead status (called / delivered / cancelled)
data/private/hubs.json         hub -> delivery partner + bridge number
data/private/app_users.json    telecaller / delivery boy accounts
data/private/app_tokens.json   app login tokens
data/private/settings.json     bridge phone + excluded tracking-ID rules
                                (exclude_prefixes, exclude_pos4)
```

### 12.3 Status values

`pending` · `called` · `confirmed` · `delivered` · `not_delivered` ·
`cancelled` · `rto`

### 12.4 Known limits

* The bag index can reference shipments that are **not in the local store**
  (bag data and shipment data come from different TMS pulls). The bag popup
  shows them as "not in local data" and offers **Fetch missing shipments**
  (background job) to fill item / COD / dispatch time.
* The TMS does **not** expose the customer mobile number - the telecaller
  collects it during the call, so it only exists in the call log.

## 13. Mobile apps (React Native)

Both apps talk to the **same** `/api/app/*` API as the web portal, so the
data in the app and the data in the admin panel are always identical.

### 13.1 The two apps are separate

| App | Folder | Package | Launcher name | Job |
|---|---|---|---|---|
| **TeleCaller App** | `Apps/TeleCallerApp` | `com.telecallerapp` | TeleCaller App | call the customer, **confirm** the order, call feedback |
| **Delivery Boy App** | `Apps/DeliveryBoyApp` | `com.deliveryboyapp` | Delivery Boy App | see **his** parcels, deliver them, update the status |

The two are **not** interchangeable - each one refuses the other's role:

* TeleCaller App + a delivery-boy account -> "Delivery Boy account - please
  use the EKART SMART Delivery Boy app".
* Delivery Boy App + a telecaller account -> "Telecaller account - please use
  the EKART SMART TeleCaller app".

### 13.2 API client

| App | Path | Login mode | What it shows |
|---|---|---|---|
| TeleCaller | `Apps/TeleCallerApp` | EKART SMART (API) / DELIVERY PARTNER (Sheets) | telecaller leads (route order), call form, auto next lead |
| Delivery Boy | `Apps/DeliveryBoyApp` | EKART SMART (API) / PARTNER LOGIN (Sheets) | hub + area-pincode + assignment parcels, Delivered / Cancel / Confirm |

Shared client: `src/services/ekartApi.js` in both apps.

```
apiLogin / apiSignup / apiLogout / apiMe    account (token in AsyncStorage)
apiLeads(limit)                             TC leads or DP hub parcels
apiSubmit(tracking, details)                TC submit -> {next: lead}
apiSetStatus(tracking, status, note)        DP delivered / cancelled / confirmed
apiHeartbeat(state, current_lead)           HR live / working status
apiHubs()                                   DP hubs
apiRowToOrder(row, index)                   API row -> app Order shape
```

The API mode is the default. The old Google Sheets login stays available
as a fallback (second tab on the login screen) for the older flow.

The base URL lives in `src/config.js` as `API_BASE`.

### 13.3 The hand-off (telecaller -> delivery boy)

1. The telecaller opens a lead and presses **Confirm**.
2. The app sends `outcome: "confirmed"` -> the lead status becomes
   `confirmed` and the call is logged.
3. The server assigns the parcel to the delivery boy of its **hub**
   (Routes & Areas card 3) and keeps the telecaller on the lead.
4. The parcel now appears in the **Delivery Boy App** - no admin action in
   between.

### 13.4 APK build

```powershell
cd Apps\TeleCallerApp\android
$env:JAVA_HOME="C:\Program Files\Eclipse Adoptium\jdk-21.0.12.101-hotspot"
$env:ANDROID_HOME="C:\Users\DELL\AppData\Local\Android\Sdk"
.\gradlew.bat assembleRelease
```

* Output: `android\app\build\outputs\apk\release\app-release.apk`
  (copied to `APK\TC_App_v1.50.apk` and `APK\DeliveryBoyApp-v3.0.apk`).
* `arm64-v8a` only, ~25 MB.
* The release build signs with `android/app/debug.keystore` **on purpose** -
  the old installed app has the same signature, so the new APK installs over
  it as an update. For a Play Store build use `-PuseReleaseKeystore=true`
  (the production keystore + `android/keystore.properties` are ready; that
  variant needs one uninstall first).
* `android/app/build.gradle` holds the version - keep `versionCode` higher
  than the APK already installed on the phones.
* The app folders contain a Google service-account key: **never push them to
  a public remote** (they have no remote on purpose).
* Build **one app at a time** - the machine has 4 cores and ~12 GB RAM.

## 14. PII protection (customer detail)

Customer names / addresses live **only** in the private store
`private/detail_pii.json` (gitignored, never in the public repo).

* `POST /api/reload` re-reads the data files from disk (no restart needed).
* A TMS pull merges **field by field**: an empty customer block in the new
  payload never overwrites a stored name / address / pincode.
* The detail view and the app lead rows read the contact block from there,
  so the customer details always show on top of the lead.

## 15. Tracking ID prefix exclusion (dashboard)

The admin can hide tracking IDs from the dashboard with two rules:

| Rule | Example | What it hides |
|---|---|---|
| **Prefix list** | `FMPP` | every ID starting with `FMPP` |
| **4th character** | `P` | every ID whose **4th character is P** - `FMPP…`, `MYEP…`, `SDLP…` (any prefix) |

The 4th-character rule is the one that matters: it covers every prefix
without typing them one by one. IDs like `CMDC…`, `GOKC…`, `FMPC…` have
`C` at position 4, so they stay visible.

* The rules live in the **private** settings file
  (`data/private/settings.json`, keys `exclude_prefixes` and
  `exclude_pos4`) - never in the public repo.
* Matching is **case-insensitive** (`FMPP`, `fmpp`, `FMPP ` behave the same).
* The filter is applied **everywhere**, not in one table:
  Dashboard KPIs, Shipments, Search, Items, Item List, Item Match, Bags
  (list + popup), Leads, Hubs, Call Reports, Delivered / Cancelled lists,
  HR, all exports (CSV / TXT / JSON / XLSX) and the app API
  (`/api/app/leads`).
* Excluded IDs return **404** on their detail URL, are not fetched by the
  "Fetch missing shipments" job and do not appear in search results
  (the response carries a note with the hidden count).
* The raw data stays on disk - clearing the filter brings every tracking
  ID back.

```
GET  /api/prefix-filter          -> {prefixes, pos4, hidden, visible, total}
POST /api/prefix-filter {prefixes:"FMPP", pos4:"P"}   -> save + state
POST /api/prefix-filter {exclude_pos4_p:true}          -> shorthand
```

UI: Dashboard -> **Tracking ID Prefix Exclusion** (prefix input + Apply +
Clear all, and a checkbox for the 4th-character rule).

## 16. Bulk pull (all bag-linked tracking IDs)

The bag search gives bag IDs; every shipment inside a bag is a tracking ID.
The pull fetches **all of them** in one background run:

| Phase | Call | What it fills | Speed |
|---|---|---|---|
| 1 | `multi-track` (chunk 1000) | status, items, COD, hubs, bag | ~1000 IDs / 8 s |
| 2 | per-ID `track` (20 workers) | customer name / address / pincode, events | ~1.7 IDs / s |

* `GET  /api/pull`  -> progress (`phase`, `multi_done`, `detail_done`,
  `pending_detail`, `errors`).
* `POST /api/pull`  -> start the pull (background job, returns immediately).
* Progress is checkpointed in the **private** file
  `private/pull_state.json`. The web app restarts every ~45 min (host limit),
  so the pull **resumes itself** after every restart - nothing is lost.
* Non-delivered shipments are detailed first, so telecaller leads are ready
  before the delivered ones are fetched.
* Customer data is merged **field by field** and stored compact (no event
  history) in `private/detail_pii.json` - the public repo stays PII-free.
* Raw data is never deleted by the pull; the exclusion rules keep working on
  top of it (hidden IDs are counted, not fetched again).

## 17. Automatic Advance Filter (the 5-minute routine)

One screen (`Advance Filter` in the left nav) replaces the daily
1-2 hour manual routine. Paste bag IDs, press **Run**, and the whole chain
runs in the background:

| Step | What happens | Where |
|---|---|---|
| 1 | bag IDs -> tracking IDs (local store first, TMS only for unknown bags) | `core/advance.py` |
| 2 | prefix exclusion - global 4th-char rule **+** module prefixes | `store.filter_ids` + config |
| 3 | bulk search (`multi-track`, chunk 1000) | TMS via relay |
| 4 | **permanent data asset** saved | `private/advance/assets/<run>.json` |
| 5 | pincode-wise filter = **the main working data** | serve pincodes from `core/dpareas.py` (Routes & Areas) |
| 6 | single search (full customer record) for the working rows | `tms.track_many` |
| 7 | automatic **pincode-wise delivery-boy assignment** (one file write) + **equal call distribution** among telecallers | `core/leads.py` |
| 8 | bridge numbers - telecaller side **and** delivery-boy side | `private/bridge_sides.json` |

### API

| Route | Method | Purpose |
|---|---|---|
| `/api/advance` | GET | config + run history + bridge table |
| `/api/advance/config` | POST | save settings (prefixes, toggles) |
| `/api/advance/run` | POST | start a run (background job - never hits the 60 s limit) |
| `/api/advance/rows` | GET | working data (pincode-wise rows) |
| `/api/advance/pincodes` | GET | pincode-wise counts + the delivery boy of each pincode |
| `/api/advance/asset/<run_id>` | GET | download the permanent data asset (JSON) |
| `/api/advance/export.csv` | GET | working data as CSV |
| `/api/advance/bridge` | POST | bridge number for a side (`tc` / `dp`) |

### Automatic delivery hook

The moment a lead is marked **confirmed / delivered / succeeded**
(`/api/app/status`, `/api/app/submit`, `/api/lead-status`):

1. a delivery boy is assigned:
   * **hub-wise first** (Routes & Areas card 3 - the hub's delivery boy),
   * then **pincode-wise** (the delivery-boy area map),
   * then **round robin** in route order (last fallback);
2. bridge numbers are generated in the background for **both** sides.

A **confirmed** order (the telecaller confirmed the call) is the hand-off
point: it goes to the delivery boy of its hub automatically, so the parcel
appears in the Delivery Boy App without anyone touching the web app.

| Outcome (app) | Lead status | What happens next |
|---|---|---|
| `confirmed` | `confirmed` | hub-wise delivery boy gets it + bridge numbers |
| `delivered` | `delivered` | order closed |
| `not_delivered` | `not_delivered` | stays with the telecaller for the next call |
| `cancelled` / `rto` | same | order closed |
| `callback` | `called` | call again later |

### Rules

* The **global prefix exclusion applies everywhere** - the Advance Filter
  never works on a hidden tracking ID.
* The data asset is **permanent** - it stays on disk and can be downloaded
  again any time.
* All customer data stays in the **private** folder (gitignored) - the public
  repo never sees a name, address or payment transaction ID.

## 18. Delivery Routes (areas · pincodes · hubs) — its own section

There is **no separate "serve pincode" list**. A delivery boy's **area** is
the set of pincodes he serves, and the union of all active areas **is** the
serve-pincode list - so the pincode-wise filter and the assignment always
agree.

The whole thing lives in its **own screen** (`Routes & Areas` in the left
nav, right before `Advance Filter`), so it is set up **once** and the
Advance Filter never has to be touched again. Adding or removing a pincode
or a hub later is a two-click job in that section.

| Card | What it does |
|---|---|
| **1 · Delivery boys** | add a new delivery boy (name + mobile + route pincodes) or remove one - the app signup list and the team list update immediately; a removed delivery boy's leads go to the next delivery boy in the route order; the **App login** column shows whether the person has an app profile and gives a one-click **Create login** |
| **2 · Areas & routes** | the pincodes of every delivery boy + drag to set the route (calling) order; **Apply to current leads** refreshes the working data and the assignment without any TMS call |
| **3 · Hubs** | hub -> delivery boy + bridge number; add a new hub or remove one (the old `Hubs` tab was merged here) |
| **4 · Create user** | the app profile (login) of every person: name + mobile number + password + role (Telecaller / Delivery boy / Both). The table lists the whole team with the app each one must use and a `connected / not created` chip; **Reset password** and **Remove** are one click |

| Item | Where | Notes |
|---|---|---|
| area list + drag order | `private/dp_areas.json` | private, gitignored |
| module | `core/dpareas.py` | save / delete / order / pincode map / add+remove delivery boy |
| API | `/api/routes` (GET), `/api/routes/dp` (POST, DELETE), `/api/routes/area` (POST), `/api/routes/area/order` (POST), `/api/routes/area/<mobile>` (DELETE), `/api/routes/hub` (POST, DELETE), `/api/routes/apply` (POST) | `/api/advance/areas*` still works as an alias |
| app profiles | `POST /api/app/users` (admin), `GET /api/app/users` (admin), `DELETE /api/app/users/<mobile>` (admin) | **admin session only** - the app-token auth of `/api/app/*` does not open these three |
| UI | `Routes & Areas` in the left nav | drag the grip to reorder |

Rules:

* **Drag order = route order = calling order.** The first area in the list is
  called first, the second area second, and so on. The working-data table is
  sorted in the same order, and the telecaller app lists the leads in that
  order too.
* An **inactive** area is not served at all - its pincodes leave the filter.
* A delivery boy added from this screen is added to the team list as well, so
  assignment and the apps see him immediately.
* The pincode -> delivery-boy map from the areas wins over the old sheet map.
* **Apply to current leads** re-runs only the working-data + assignment step
  on the permanent asset (no TMS search): new pincodes get their delivery
  boy and telecaller at once, and calls already in progress keep their
  telecaller. A delivery boy / telecaller who has **no bridge number yet**
  gets one made in the background (TMS) by the same button.
* Calls are **always split equally** among all telecallers (round robin);
  the bridge number is then made for each telecaller and each delivery boy -
  there is no "telecaller mobile" setting anywhere.
* **Hub-wise hand-off:** a **confirmed** order goes to the delivery boy of its
  hub (card 3) even if the pincode map had picked somebody else. The
  telecaller **keeps** the lead (the call is not moved to another
  telecaller). If the hub has no delivery boy yet, the pincode map decides,
  and the route order is the last fallback.


## 19. Reports

| Tab | Endpoint | What it shows |
|---|---|---|
| Call log | `/api/calls` | every call attempt |
| Call count per lead | `/api/calls/summary` | calls + the lead status per tracking ID |
| **Confirmed orders** | `/api/confirmed` | the confirmed hand-off list - hub, pincode, delivery boy, confirmed by |
| Delivered list | `/api/delivered` | delivered (app + TMS) |
| Cancelled orders | `/api/cancelled` | cancelled orders with the reason |

Every report also returns `status_counts` (the KPI cards on top), which now
includes **Confirmed** - the number of orders waiting with a delivery boy.


## 20. Bulk import - 50,000 to 100,000 tracking IDs

The old bulk search stopped at 3,000 IDs (nginx has a 60-second hard
timeout). The new **Bulk import** card in Smart Search takes a pasted list
or an uploaded `.txt` / `.csv` file with up to **200,000** IDs
(`EKART_IMPORT_MAX_IDS`) and runs it as a background job.

| Step | What happens |
|---|---|
| 1 | The IDs are cleaned (header rows, short numeric rows and duplicates are dropped). A TSV paste from Excel is read as **first column only**. |
| 2 | The list is saved in `private/bulk_import_ids.txt` (gitignored). |
| 3 | The job searches in chunks of **1000** (`multi-track`) and merges every chunk into **All Shipments** as it arrives - the screen updates while the job runs. |
| 4 | Optional phase: per-ID customer detail (name / address / pincode) for the IDs that were found. |
| 5 | The page can be closed - the job keeps running on the server and the checkpoint survives the 45-minute app restart. |

* If the relay / TMS does not answer, the import **pauses** (it does not mark
  the IDs as "not found"). Press **Resume** to continue from the same point.
* The old customer-detail pull stops automatically while an import is running
  - the new import gets the relay capacity first.
* Cancel / Resume / Clear are in the card (`/api/bulk-import/cancel`,
  `/api/bulk-import/resume`, `/api/bulk-import/clear`).

API: `GET /api/bulk-import`, `POST /api/bulk-import` (`{ids, with_detail}`).


## 21. Auto customer contact (single tracking ID)

When a shipment is opened and the customer details are missing, the app
**fetches them by itself** - no manual search is needed.

* `GET /api/shipments/<id>` answers immediately and reports
  `contact_pending: true`.
* A background job pulls the detail from the TMS and stores it in the private
  `detail_pii.json` (customer name / address / city / state / pincode).
* The window polls `GET /api/shipments/<id>/contact` and **refreshes itself**
  when the data arrives.
* A failed fetch puts a 180-second cooldown in place, so one shipment can
  never spam the relay.


## 22. Bag search fills All Shipments

A single or bulk **bag ID** search now pulls the shipments of those bags as
well.

* The bag record gives the shipment IDs; the ones that are not in the app yet
  are fetched in the background (chunks of 1000) and added to **All Shipments**
  with their status / item / COD / hub / pincode.
* The "Bag -> Shipments" card in Smart Search shows the progress
  (`GET /api/bag-follow`), and the bag popup refreshes itself when the data
  arrives.
* The job is checkpointed in `private/bag_follow_state.json` and resumes after
  the app restart.


## 23. Pagination, bulk filtering and delete in every list view

Every list (shipments, bags, items, item list, item match, leads, hubs,
reports, HR, team, routes, app access) has:

* **pagination** - server side, 50 rows per page (max 500),
* **bulk filtering** - `?q=` free text plus `?f_<field>=` exact match,
* **delete** - delete the selected rows, or delete by tracking-ID prefix.

Delete by prefix (`POST /api/data/purge`) needs the prefix to be typed again
as the confirmation, the prefix must be at least 2 characters, and a backup of
the deleted records is written to `private/purged_<timestamp>.txt` before
anything is removed. The customer PII, the bridge numbers, the lead statuses,
the assignments and the call log of the deleted IDs are removed with them.

The same delete works on selected tracking IDs
(`POST /api/data/delete-ids`) and on selected bags
(`POST /api/data/delete-bags`), each with a preview endpoint.


## 24. Team: add with app login, active / inactive, delete

* **Add a member + app login in one action** - `POST /api/team/connect`
  (name, mobile, password, role `tc` / `dp` / `both`). The team list, the app
  account and the route entry are created together.
* **Active / inactive** - `POST /api/team/active`. An inactive member is
  hidden from the app login and marked inactive everywhere in the web app.
* **Delete** - `DELETE /api/team/<mobile>` removes the person, their
  assignments, their app account and their tokens.


## 25. TOP 15 advanced features - Admin & Tools

All 15 features live in one new web section: left nav **Admin & Tools**
(`#view-admin`, badge `#badgeAdmin`). Every list inside it has pagination,
bulk filtering and delete, like every other list in the app.

| # | Feature | Backend | Endpoint | UI card |
|---|---------|---------|----------|---------|
| 1 | Bulk customer contact fill | `core/contact_bulk.py` | `GET /api/contact-missing`, `POST /api/contact-bulk` (+`/resume`, `/cancel`) | 1 |
| 2 | Contact-missing queue | `core/contact_bulk.py` | `GET /api/contact-missing` | 1 |
| 3 | Bulk assign telecaller + delivery boy | `core/bulkassign.py` | `POST /api/bulk-assign`, `POST /api/bulk-assign/preview` | 2 |
| 4 | Callback queue | `core/callbacks.py` | `GET/POST /api/callbacks`, `POST /api/callbacks/<id>/done`, `POST /api/app/callbacks/<sid>/done` | 3 |
| 5 | Daily summary (text file + optional webhook) | `core/dailysummary.py` | `GET /api/summary/daily`, `POST /api/summary/send`, `GET /api/summary/list` | 7 |
| 6 | Export selected rows to Excel | `core/exporter.py` | `POST /api/export/rows` (15 list kinds) | every list (Export button) |
| 7 | Delivery proof-of-delivery photo | `core/delivery.py` | `POST /api/app/delivery`, `GET /api/app/delivery/<id>`, `GET /api/delivery/pod/<sid>/<name>` | 6 + Delivery Boy app |
| 8 | COD collection entry | `core/delivery.py` | `POST /api/app/delivery` (`cod_amount`), `GET /api/delivery/settlement` | 6 + Delivery Boy app |
| 9 | Pincode to team mapping tool | `core/pincodes.py` | `GET/POST /api/pincode-team`, `POST /api/pincode-team/apply`, `DELETE /api/pincode-team/<pincode>` | 4 |
| 10 | Relay auto-retry queue (backoff 60s-2h, 6 tries) | `core/retryq.py` | `GET /api/retry-queue`, `POST /api/retry-queue/pump`, `POST /api/retry-queue/clear` | 10 |
| 11 | Nightly backup (tar.gz, 7 day rotation) | `core/backup.py` | `GET /api/backup`, `POST /api/backup` | 8 |
| 12 | Nightly Google Sheets snapshot | `core/sheets_mirror.py` | `GET/POST /api/sheets-mirror` | 9 |
| 13 | Failed-delivery reason + re-attempt date | `core/delivery.py` (11 reasons) | `POST /api/app/delivery` (`status=failed`, `reason`, `reattempt_at`) | 6 + Delivery Boy app |
| 14 | Delivery-boy capacity limit + overflow | `core/capacity.py` | `GET/POST /api/dp-capacity` | 5 |
| 15 | Admin password change + TOTP 2FA | `core/adminsec.py` | `GET /api/admin/security`, `POST /api/admin/password`, `POST /api/admin/totp/setup|enable|disable` | 11 |

How the pieces fit together:

* **Card 1** shows every shipment whose customer contact is still missing.
  "Fetch all" runs the bulk fill in the background (6 workers, 5,000 IDs per
  run, checkpointed in `private/contact_bulk_state.json`), "Fetch selected" runs
  it for the checked rows only.
* **Card 2** assigns a telecaller and/or a delivery boy to many rows at once.
  The preview shows the exact diff before anything is written.
* **Card 3** is the callback queue. A callback is added from the web app or
  from a call, the telecaller app shows a red **CALL BACK** badge and a
  **CALL BACK DUE** banner, and the telecaller closes it with
  **CALLBACK DONE** (which does not change the lead status).
* **Card 4** maps a delivery pincode to a delivery boy and can apply the map to
  the current leads without re-running the filter.
* **Card 5** sets the daily parcel limit per delivery boy. When the limit is
  reached the overflow parcels go to the next delivery boy in the route order.
* **Card 6** is the delivery record list (COD, failed reason, re-attempt date,
  proof photos) and exports to Excel.
* **Cards 7-10** are the daily summary, the backup list, the Google Sheets
  mirror and the relay retry queue. The schedulers run them automatically at
  08:30 (summary), 03:00 (backup), 04:00 (sheet mirror) and every 60 s (retry
  queue). Set `EKART_SCHEDULERS=0` to switch them off.
* **Card 11** changes the admin password (stored hashed in
  `private/admin_sec.json`) and can switch on TOTP two-factor authentication.
  When 2FA is on, `/api/login` asks for the 6-digit code first.

### Mobile app changes for the TOP 15

* **Delivery Boy app** (`Apps/DeliveryBoyApp`, `com.deliveryboyapp`):
  proof-of-delivery photo from the camera, COD amount entry, failed-delivery
  reason chips and a re-attempt date/time picker. Everything is sent to
  `POST /api/app/delivery` and shown again in the app from
  `GET /api/app/delivery/<tracking_id>`.
* **Telecaller app** (`Apps/TeleCallerApp`, `com.telecallerapp`): callback
  badge, a **Callbacks** filter chip, the **CALL BACK DUE** banner and the
  **CALLBACK DONE** button (`POST /api/app/callbacks/<tracking_id>/done`).

### Data safety (added after the production incident)

The shipment data file used to be written by several background workers
(bulk import, bag follow-up, bulk pull) through one fixed `.tmp` file. Two
writers at the same time corrupted the file and the next read failed, which
emptied the dataset. Now:

* every writer uses its own tmp file (`<file>.<pid>.<thread>.tmp`),
* `core/ingest.py` takes a file lock while it merges,
* a shipment file that cannot be read is **never** overwritten,
* a merge can never reduce the number of rows.

`python _selftest.py` proves it (sections 29 and 30): 8 parallel merges keep
all 45 rows, a corrupt file is refused, and the Resume button works again
after an app restart.

## 26. SQLite data layer (the "0 shipments" fix)

**Symptom:** the dashboard showed **0 shipments** although 68,104 rows were
on disk. The app loaded the whole dataset into RAM (`shipments.json` = 80 MB,
`items.json` = 35 MB, plus ~106k customer records) - that is ~700 MB RSS and
a 4 GB virtual-memory peak. The app process hit its memory limit
(`MemoryError`) and served empty lists.

**Fix:** the data layer is now **SQLite** (`core/sq.py`):

| File | What | Where |
|---|---|---|
| `data/ekart.db` | shipments + items (indexed columns + full row JSON) | web root (public rows only, no PII) |
| `private/ekart_pii.db` | customer contact (PII) | **outside** the web root |

* The app never loads the whole dataset - list views are SQL `LIMIT/OFFSET`
  queries, counts are `COUNT(*)`, filters are indexed.
* `core/store.py` keeps the same public API (`load`, `all_shipments`,
  `items`, `get`, `detail`, `query`, `facets`, `overview`) but returns lazy
  views instead of Python lists.
* Every merge (`ingest.merge_shipments`) is an UPSERT inside a transaction -
  parallel writers can never lose a row.
* `tools/migrate_to_sqlite.py` converts the old JSON files once. The app also
  runs it automatically in a **separate process** on the first boot, so the
  app process never holds the big JSON in RAM.
* The nightly backup checkpoints the WAL first, so the archive always holds
  the complete database.

```
python tools/migrate_to_sqlite.py            # migrate (one time)
python tools/migrate_to_sqlite.py --verify   # counts
python tools/migrate_to_sqlite.py --json-backup
```

## 27. MPHub = Marked RTO + status-wise exclusion

**Rule:** every hub whose name contains **`MPHub`** (`UttamNagarMPHub_DEL`,
`MakranaMPHub_MAK`, …) means the parcel is already **returned** - its status
is shown as **Marked RTO** and its status group becomes **RTO**. The original
TMS status is kept in `tms_status`.

* The rule is a **derived** status: it is computed while the row is written
  and again in every SQL query, so the 68k existing rows are covered without
  re-importing anything.
* **RTO / Marked RTO orders are not useful** - they are excluded from the
  working data by default (toggle in the UI).
* The admin can exclude **any other status** as well (status-wise exclude):
  every unwanted status disappears from all views.

```
GET  /api/status-filter
     -> {statuses:[], exclude_rto:true, marked_rto:42, hidden:1200,
         total:68104, visible:66904, available:[{status,count},…]}
POST /api/status-filter {statuses:"Undelivered_Not_Attended, Not_Received"}
POST /api/status-filter {exclude_rto:false}
```

* The rules live in the **private** settings file
  (`private/settings.json`, keys `exclude_statuses` and `exclude_rto`).
* They are applied **everywhere** - Dashboard KPIs, Shipments, Items, Item
  List, Item Match, Bags, Leads, Hubs, Reports, exports and both mobile apps
  (`/api/app/leads`).
* Excluded shipments are not assigned to a telecaller or a delivery boy, and
  they never reach the apps.

UI: Dashboard -> **Status Exclusion** (checkbox for RTO / Marked RTO, a
status text field and a clickable status list with counts).

## 28. Reports (CSV / TXT / JSON / Excel) - streaming

The four report downloads (Dashboard -> *Download* menu) always contain the
**whole matching dataset** - never only the visible page.

| Format | Endpoint | Notes |
|---|---|---|
| CSV | `GET /api/export.csv` | UTF-8 + BOM (Excel me seedha khulta hai) |
| Plain text | `GET /api/export.txt` | tab separated, one shipment per line |
| Raw JSON | `GET /api/export.json` | every field of every shipment, nothing dropped |
| Excel | `GET /api/export.xlsx` | 4 sheets: Shipments, Items, Bags, Summary |

All four accept the current dashboard filters (`q`, `status`, `group`, `hub`,
`tier`, `type`, `delivered`, `promise`, `bag`, `attempts`, `days`, `from`,
`to`, `sort`, `order`).

* Rows **stream from SQLite** (`store.query_iter()`), so the export never
  holds the whole dataset in RAM.
* The Excel file is written with openpyxl in **`write_only`** mode - the old
  code styled every single cell (1.7 million cells) and hit the 60 second
  nginx timeout. Colours are now file-level conditional formatting rules
  (green = delivered, yellow = not delivered, red = not found).
* A **big** Excel report (> 20,000 rows) is built in a **background job**
  (`core/export_job.py`, file -> `private/exports/`), because it needs more
  than the 60 second nginx timeout. The response then contains
  `{async:true, job_id}` and the UI polls
  `GET /api/export/xlsx/status?job_id=…` until the file is ready, then
  downloads it from `GET /api/export/xlsx/download?file=…`.
* Only one Excel export runs at a time (`_export_lock`); a second request
  gets a clear "another export is running" message instead of piling up.

## 29. Dashboard speed (30-second cache)

`/api/meta` used to run 8-9 full SQL scans (overview + facets + item-match
groups) - about 7 seconds on 68k shipments. Now:

* `store.overview()`, `store.facets()` and the item-match groups are cached
  for **2 minutes** (`store._cache`).
* The cache is dropped immediately when the data changes (a TMS import or a
  purge) or when an exclusion rule changes - so the numbers are never wrong,
  only at most 2 minutes old.
* The cache is also **warmed up at server start** (`serve.py`), so the first
  user after a restart does not wait for the 8 SQL scans.
* Every list view (Shipments, Items, Leads, Hubs, Bags) is a SQL
  `LIMIT/OFFSET` query and answers in ~0.2 seconds.

## 30. Sidebar redesign (easy for everyone)

The sidebar is now grouped so that a new user can find any option without
guessing:

```
OPERATIONS      Dashboard · Smart Search · Shipments · Bags · Leads
ITEMS           Items · Item Search
TEAM & ROUTING  Team Members · Routes & Areas · Advance Filter
REPORTS         Call Reports · HR
SYSTEM          Relay Health · Admin & Tools
```

Every page starts with a plain-English description (what the page is for)
and every card is numbered (`1 ·`, `2 ·`, `3 ·` …) so the order of work is
obvious.

### 30.1 Team Members = its own section

`Team Members` was moved out of `Routes & Areas` and now has its own page
with three cards:

1. **Add a person** - name + mobile + role (`dp` / `tc` / `both`) + optional
   app password. One action adds the team member *and* creates the app
   login.
2. **Team member list** - search, role filter, status filter, pagination,
   per-row checkbox, *Select all* and **Delete selected** (bulk delete).
   Per row: *Create login / Reset password*, *Make active / Make inactive*,
   *Delete*.
3. **App logins** - create a login for someone who is already in the team,
   or reset a lost password.

`Routes & Areas` keeps only the routing work: **1 · Areas & routes** and
**2 · Hubs**.

### 30.2 Bulk delete of team members

```
POST /api/team/bulk-delete
     {"mobiles":["…","…"], "remove_app":true, "keep_assignments":false}
     -> {"ok":true,"deleted":[…],"failed":[{"mobile":…,"error":…}],
         "deleted_count":2,"failed_count":1}
```

* Each member is deleted one by one - one failure never stops the rest
  (partial result + error list).
* A deleted member loses his assignments, his app login (so the app can no
  longer be used) and his route/area.
* The shipment data is **not** touched.
* The single-row endpoint is unchanged:
  `DELETE /api/team/<mobile>?app=0&keep=1`.

### 30.3 Item Match replaced by manual keyword search

The automatic **Item Match** section is gone. The admin now searches
products himself:

```
GET /api/item-list?kw=shoe,black,sandal
```

* Keywords are separated by `,` `;` `|` or a new line.
* **Every** keyword must be present in the item name (AND logic).
* **Size, pack and quantity are ignored** - only the product words matter.
* The result is the same product list as before, so *Select all on page*,
  *Clear selection*, *Delete selected data*, *Export* and **Single search
  for selected items** all keep working.
* `store.item_groups(keywords=[…])` does the matching; `q=` (simple text
  filter) still works for the API.

## 31. Mobile app stability (TeleCaller App + Delivery Boy App)

Both mobile apps were hardened so that a network problem or a JavaScript
error can never look like a "crashed app" again.

### 31.1 Network timeout (20 seconds)

`src/services/ekartApi.js` used a plain `fetch()` with **no timeout**. On
weak mobile data (or a blocked network) the request never returned, so the
app stayed on **"Loading orders…"** forever - users saw it as a crash.

Now every request uses an `AbortController`:

```js
const controller = new AbortController();
const timer = setTimeout(() => controller.abort(), 20000);
res = await fetch(API_BASE + path, {...rest, headers, signal: controller.signal});
```

* Timeout -> `The server did not respond. Check your internet connection
  and try again.`
* Other network error -> `No connection to the server. Check your internet
  and try again.`

### 31.2 Error message + Try again (instead of an endless spinner)

`loadData()` no longer swallows the error (`catch (e) {}`). The error text
is stored in `loadError` and a clear screen is shown:

```
Could not load your work
<error text>
[ Try again ]
```

### 31.3 Global Error Boundary (no more white screens)

`index.js` now wraps the app in an `ErrorBoundary`:

* any JavaScript error shows **"Something went wrong" + the error text +
  a "Try again" button** instead of a blank screen,
* the error is reported to the server.

### 31.4 Crash reports reach the server

| Source | Endpoint | What is sent |
|---|---|---|
| JavaScript error (ErrorBoundary) | `POST /api/app/crash` | app, mobile, role, where, message, stack |
| Network / load error | `POST /api/app/crash` | same, `where = load-data` |
| **Native crash** (Kotlin/Java) | `POST /api/app/crash` | `where = native-crash`, full stack trace |

The native handler is installed in `MainApplication.kt`
(`Thread.setDefaultUncaughtExceptionHandler`) - it sends the stack trace
and then lets the system close the app as usual.

Reports are stored in the **private** file `private/app_crashes.json`
(last 200) and shown in the web app:

```
Admin & Tools -> 12 · Mobile app crash reports
```

with a filter (TeleCaller App / Delivery Boy App) and a *Clear all*
button. The endpoint needs an admin session:

```
GET  /api/app/crashes?limit=100&app=telecaller
POST /api/app/crashes/clear
```

This is the fastest way to see the **exact** reason of the next crash
instead of guessing from the phone.

### 31.5 The two real crash causes (found on the emulator)

Both apps were tested on an Android emulator and the **real** crash
reasons were found and fixed:

#### A. Delivery Boy App - app name mismatch (crash right at launch)

```
Invariant Violation: "eKartDelivery" has not been registered
FATAL EXCEPTION: mqt_v_native
com.facebook.react.common.JavascriptException
```

React Native needs **one and the same name** on both sides:

| Side | File | Value before | Value now |
|---|---|---|---|
| Native | `MainActivity.getMainComponentName()` | `eKartDelivery` | `DeliveryBoyApp` |
| JS | `app.json` -> `name` | `DeliveryBoyApp` | `DeliveryBoyApp` |

If they differ, the native side asks for a component that the JS bundle
never registered -> the app closes immediately after the splash screen.

**Fix** (`Apps/DeliveryBoyApp/android/app/src/main/java/com/deliveryboyapp/MainActivity.kt`):

```kotlin
override fun getMainComponentName(): String = "DeliveryBoyApp"
```

**Safety net** (`Apps/DeliveryBoyApp/index.js`): the old name is also
registered, so a name mismatch can never crash the app again:

```js
AppRegistry.registerComponent(appName, () => AppRoot);
if (appName !== 'eKartDelivery') {
  AppRegistry.registerComponent('eKartDelivery', () => AppRoot);
}
```

#### B. TeleCaller App - `null` order on every render

```
TypeError: Cannot read property 'tracking_id' of null
```

The detail screen was built **on every render**, even when no order was
selected:

```tsx
// BEFORE - crashed as soon as selectedOrder was null
<TCOrderDetail key={sf(selectedOrder!.tracking_id)} order={selectedOrder!} ... />

// AFTER - the detail screen is only built when an order is selected
const orderDetailComponent = selectedOrder ? (
  <TCOrderDetail key={sf(selectedOrder.tracking_id)} order={selectedOrder} ... />
) : null;
```

The same fix was applied to the Delivery Boy App
(`Apps/DeliveryBoyApp/App.tsx`).

### 31.6 Test result after the fixes

| App | Before | After |
|---|---|---|
| TeleCaller App | crash on the dashboard (`tracking_id` of null) | **0 crashes**, dashboard + orders + profile OK |
| Delivery Boy App | crash at launch (`eKartDelivery` not registered) | **launches normally**, all screens OK |

Both apps were built for `x86_64` (emulator), installed, logged in and
every screen was opened while watching `adb logcat` - no
`FATAL EXCEPTION` and no `ReactNativeJS` error was left.


## 32. Sidebar menu scrolling (fixed)

The sidebar menu did not scroll. The nav list was a flex child without
`overflow-y:auto`, so on a short screen (or on a phone) the items below
the fold - **Shipments, Team Members, Admin & Tools** - were cut off and
could not be reached at all.

**Fix** (`static/css/app.css`):

```css
.sidebar{ ... height:100vh; max-height:100vh; overflow:hidden; }
.nav{ flex:1 1 auto; min-height:0; overflow-y:auto; overflow-x:hidden;
      overscroll-behavior:contain; -webkit-overflow-scrolling:touch; }
```

The brand (top) and the footer (Download Excel / Logout) stay fixed -
only the menu list scrolls.

On a phone the drawer now also has:

* a dark backdrop (`#navBackdrop`) - tapping outside closes the menu,
* `body.nav-open{overflow:hidden}` so the page behind does not scroll,
* `height:100dvh` so the drawer fits the real phone viewport.

Tested: on a 700 px window the nav list (798 px of items) scrolls and the
last item **Admin & Tools** becomes fully visible.


## 33. Bulk Search 50K-100K (separate section) + list auto-save

### 33.1 The big search has its own section

The 50,000 - 1,00,000 tracking-ID search was a card inside **Smart
Search**. It is now its own navigation entry:

```
OPERATIONS
  Dashboard
  Smart Search          <- up to 3,000 IDs per request
  Bulk Search 50K-100K  <- the big list, background job
  Shipments / Bags / Leads
```

The section has two cards:

1. **Tracking ID list** - paste the IDs or upload a `.txt` / `.csv`,
   start / stop / resume the background search, progress bar.
2. **Saved lists** - the auto-saved list plus the named lists.

### 33.2 The list is saved automatically

Pasting 100,000 IDs and losing them to a reload is painful. The list is
now saved on the server in **private** storage - the user does not have
to do anything:

| What | How | Where |
|---|---|---|
| **Auto draft** | saved ~2.5 s after the user stops typing / pasting | `private/bulk_drafts/auto.txt` |
| **Named list** | "Save this list" button (gives it a name) | `private/bulk_drafts/<id>.txt` |

The auto draft is restored into the text box the next time the page is
opened - even after a browser restart or a dropped connection.

### 33.3 API

```
GET    /api/bulk-draft            -> overview (auto info + named lists)
GET    /api/bulk-draft/auto       -> the auto-saved list (text)
POST   /api/bulk-draft/auto       -> save now   {"ids": "...", "mode": "tracking"}
DELETE /api/bulk-draft/auto       -> forget the auto draft
POST   /api/bulk-draft/list       -> save with a name {"name": "...", "ids": "..."}
GET    /api/bulk-draft/list/<id>  -> load a named list
DELETE /api/bulk-draft/list/<id>  -> delete a named list
```

Module: `core/bulkdraft.py`. Index file: `private/bulk_drafts.json`
(PRIVATE - never in the public repo).

Self-test section **39** covers the module and all endpoints
(`PASS=421, FAIL=0`).


## 34. Super Bulk Bag IDs (10,000+ bags, background) + Advance Filter big lists

### 34.1 The bag version of the big background search

The **Bulk Search 50K-100K** section has a third card now:

```
1 - Tracking ID list      (50k-100k tracking IDs, background)
2 - Saved lists           (auto draft + named lists)
3 - Super bulk bag IDs    (10,000 - 1,00,000 bag IDs, background)
```

Card 3 works like card 1 but for **bag IDs**:

* paste the bag IDs (or upload `.txt` / `.csv`),
* the list is auto-saved (mode `bag`) - a reload does not lose it,
* **Start bulk bag search** runs a background job,
* optional: also pull the shipments of those bags into *All Shipments*,
* optional: also fetch the customer contact (PII) for those shipments.

Module: `core/bulkbags.py`. Phases: `multi` (bag records) -> `follow`
(shipments of those bags) -> `detail` (customer contact).

**A second list while a search is running** is *queued*, not dropped: it
is stored in `private/bulk_bags_next.txt` and starts automatically when
the running search finishes (its results are added to the same
found/missing set). Before this, a new list was silently ignored while
the old job was active and the page still said "started" - the user never
knew that the list had not run. The web app now shows the queued list
(next list: N bag IDs) and says so in the message.

### 34.2 Why it is safe for 1 lakh bags

| Concern | How it is handled |
|---|---|
| nginx 60 s limit | the job runs in a background thread - the browser only polls |
| relay batch limit 15 | one call = 300 bag IDs (`BAG_CHUNK`), 6 chunks in parallel (`QUEUE_PARALLEL`) |
| host kills background processes after 60 min | the checkpoint file is written after every round; the job resumes on boot |
| worker (VPN laptop) offline | the job pauses with a clear message and resumes automatically when the worker is back |

### 34.2.1 Relay priority lane (`private/relay_priority.json`)

The VPN laptop executes **one TMS request at a time**. When several jobs
(pull / import / contact / bag-follow / bulk bags) call TMS together,
every request queues up behind the others and the call times out
(2-4 min) - no data at all.

So the bulk bag search takes an **exclusive lane** on the relay:

* while the job runs it writes `private/relay_priority.json`
  (`{"owner": "bulkbags", "at": <ts>}` - the timestamp is refreshed on
  every call, the reservation expires after 20 min),
* every other job waits at the relay before it pushes a request
  (background jobs wait longer, a web request waits max 30 s because
  nginx cuts it at 60 s),
* when the job finishes / pauses the reservation is released, so the
  other jobs continue.

The relay queue itself is also cleaned every 5 min
(`proxy_cleanup`): requests that were pushed while the VPN laptop was
off stay `PENDING` for ever and would otherwise block every new call.

Checkpoint files (PRIVATE):

```
private/bulk_bags_state.json    status + counters + cursor
private/bulk_bags_ids.txt       the original bag list
private/bulk_bags_found.txt     bag IDs whose record was found
private/bulk_bags_next.txt      the list queued behind the running search
private/bulk_bags_next.json     its options (shipments / detail)
```

### 34.3 API

```
GET    /api/bulk-bags           -> status (phase, done, found, cursor...)
POST   /api/bulk-bags           -> start   {"bag_ids": "...", "with_shipments": true}
POST   /api/bulk-bags/cancel    -> stop (data stays)
POST   /api/bulk-bags/resume    -> continue from the checkpoint
POST   /api/bulk-bags/clear     -> forget the history (shipment data stays)
```

### 34.4 Advance Filter also works with 10k+ bags

The Advance Filter used to load every bag into RAM and died on a big
list. It is now chunked and resumable:

* `tracking_ids_from_bags()` works in rounds (`BAG_ROUND = 1200`) with a
  deadline (`BAG_DEADLINE = 40 s`) so no HTTP request runs into the
  nginx timeout,
* the run keeps a checkpoint in `private/advance/work/<run_id>.json`
  (bag cursor, kept IDs, search chunk index, found counter),
* the asset is written as parts (`private/advance/assets/<run_id>.d/`)
  so a 1 lakh-record asset never sits in RAM,
* the bag list itself is stored in a file when it is bigger than 500
  bags (`private/advance/assets/<run_id>.bags.txt`),
* `advance.resume_if_needed()` continues an interrupted run after the
  app restarts.

The Advance Filter bag box also auto-saves now (mode `advbag`) and can
load a bag list saved in the Bulk Search section.

Self-test section **42** covers the bulk-bag engine and the chunked /
resumable Advance Filter (`PASS=445, FAIL=0`).


## 35. Mobile app auto-update (download + install from inside the app)

### 35.1 Server side

Module: `core/appupdate.py`. The APK files live in **private** storage
(`private/updates/<app>/`) and are never in the public repo.

```
GET  /api/app/update?app=telecaller&version_code=26
       -> {ok, update: true/false, latest: {version_code, version_name,
          notes, mandatory, size, sha256}, download_url}

GET  /api/app/update/download/<app>/<file>   -> the APK file
GET  /api/app/updates                         -> admin: published updates
POST /api/app/update/publish                  -> admin: upload a new APK
POST /api/app/update/remove                   -> admin: withdraw an update
```

The **version code and version name are read from the APK itself**
(`tools/apk_version.py` parses the binary `AndroidManifest.xml`), so
nothing has to be typed by hand. The admin form still allows an
override.

The web panel gets a new card: **Admin & Tools -> 13 - Mobile app
auto-update**. Select the app, choose the `.apk`, write what is new,
press **Publish update**. From the next app start the phone is offered
the new version.

### 35.2 App side (both apps)

* native module `AppUpdaterModule.kt` - `getVersionInfo()`,
  `canInstall()`, `openInstallPermission()`, `install(path)`,
* `src/services/appUpdate.js` - check + download (`react-native-fs`,
  with a progress bar) + install,
* `src/UpdatePrompt.tsx` - the modal: *Update available -> Download &
  install -> Installing…*,
* `REQUEST_INSTALL_PACKAGES` permission + a **FileProvider**
  (authority `<package>.updatefileprovider` - the RN WebView provider
  already owns `<package>.fileprovider`, a duplicate authority would
  break the install),
* Profile screen shows the installed version and a **CHECK FOR
  UPDATES** button,
* the check also runs 2.5 s after the app starts - on the login screen
  as well, so a forced update is shown before the user logs in.

Self-test section **40** covers publish / check / download / remove and
the path-traversal guard.

### 35.3 Big APK download - the native downloader (why RNFS failed)

The first live test on the phone failed with **"unexpected end of
stream"**: the app wrote 41,847,408 bytes of a 41,847,440 byte file -
32 bytes lost in the middle of the stream. RNFS 2.20 on Android uses a
plain `HttpURLConnection` (`Downloader.java`, 8 KB buffer) and has **no
Range/resume support** (`resumable` is not implemented there), so a
single dropped chunk kills the whole download.

`AppUpdaterModule.kt` now does the download itself
(`download(url, dest, sha256)`):

1. `Accept-Encoding: identity` - the byte count stays exact,
2. a short read is **resumed** with `Range: bytes=<written>-`
   (`Content-Range` start is checked - a wrong range restarts the file),
3. **SHA-256 is verified** against the hash the server published
   (`latest.sha256`). A mismatch deletes the file and downloads again -
   this catches the "stale file from an older download got mixed in"
   case, where the size was right but the content was not,
4. a file left over from an earlier download is **deleted** before the
   first attempt (it may belong to a different APK version),
5. `HTTP 416` (range not satisfiable) is handled: if the file is
   complete it is verified, otherwise it is deleted and re-downloaded,
6. last check: the file must be a real APK (ZIP header `PK` + End-Of-
   Central-Directory),
7. 6 attempts, then the error is shown in the update modal.

`src/services/appUpdate.js` calls the native downloader first and keeps
RNFS only as a fallback (old phones without the module).

### 35.4 Block checksums - the download that repairs itself

The native downloader above could still only say **"the whole file is
wrong"**. It could not say *which* part was wrong, so the only repair was
to throw the file away and download all 41 MB again. On a flaky mobile
connection that loop never ends.

The server now publishes a **SHA-256 for every 64 KB block** of the APK:

```
GET /api/app/update/manifest/telecaller
-> {"ok":true,"size":41848112,"block_size":65536,"block_count":639,
    "blocks":["<sha1>","<sha2>",...]}
```

The hashes are computed when the APK is published (`core/appupdate.py`,
`BLOCK_SIZE = 64 * 1024`) and stored with the update record.

The app (`AppUpdaterModule.download(url, dest, sha256, manifestJson)`):

1. fetches the manifest (JS side - `fetchManifest()` in
   `src/services/appUpdate.js`),
2. downloads the file in **256 KB windows**,
3. verifies **every 64 KB block** against the manifest while writing it,
4. a block whose hash does not match is fetched **again on its own**
   (a 64 KB range - small requests arrive intact far more often),
   up to 6 tries,
5. after the last block the **whole-file SHA-256** is verified as well
   (plus the APK/ZIP sanity check).

So a cut or corrupted transfer heals itself: only the damaged block is
re-fetched, the rest of the file is kept. If the server has no manifest
(published by an older version) the app falls back to the single-stream
downloader of **35.3**.

Why 64 KB: measured on an Android emulator, transfers above ~1 MB came
back with a few bytes missing (the emulator's own NAT stack - a real
phone uses a normal TCP stack, which is reliable). 64 KB blocks keep the
repair requests small and cheap.

**The proxy must keep Range alive.** The repair works with HTTP range
requests (`Range: bytes=a-b` -> `206 Partial Content`). The PHP proxy in
front of the app (`front.php`) used to drop the upstream `Content-Length`,
so the web server (LiteSpeed) no longer knew the response length, ignored
the client's `Range` and sent the **whole APK** for every block request -
the app then failed every block hash. `front.php` now forwards the
upstream `Content-Length` (only when it matches the body length), so the
range reaches the app and the client gets a correct `206` with
`Content-Range`.

Self-test section **40** covers the manifest endpoint, the block hash and
the range request (`PASS=464, FAIL=0`).


## 36. TeleCaller app - one lead at a time (single-lead queue)

The telecaller used to see a long list. Now the app works as a queue:

* the dashboard has a big **START CALLING** button (and the bottom nav
  **Leads** tab opens the same thing),
* only **one lead** is on the screen at a time,
* after the status is changed the **next lead loads automatically**
  (the server returns it in the submit response),
* a lead is shown **only once** - as soon as its status is set it leaves
  the queue (a callback-due lead comes back on purpose),
* the full list is still available (the **ALL** button in the header and
  *View All* on the dashboard) for searching and filtering.

Server side:

```
GET  /api/app/leads?fresh=1     -> only the leads that were never called
POST /api/app/submit             -> response contains the next lead
```

The fresh rule (`core/lead_status`): a lead is fresh when no status was
set yet (`pending`); `called`, `confirmed`, `not_delivered`, `rto`,
`delivered` and `cancelled` leaves leave the queue. Callbacks are the
only exception.

Bug fixed along the way: the 5-second poll used to replace the API
data with the old Google-Sheets data - the app now always reads the
Ekart Smart API in API mode.

Self-test section **41** covers the queue rules (`PASS=438, FAIL=0`).


## 37. Bulk bags - QUEUE engine + TMS "all-or-nothing" fix

### 37.1 The real problem (TMS ka behaviour)

TMS ka `bag/multi-track` endpoint **all-or-nothing** hai. Live relay
store se proof (988 bag IDs, 4 calls):

```
sent=300  -> 200, got=16
sent=300  -> 200, got=69
sent=300  -> 200, got=52
sent=88   -> 200, got=11
```

Aur kabhi kabhi:

```
sent=1..5 -> 500 {"code":"INTERNAL_ERROR","message":"Bags not found!!"}
```

Matlab: batch me ek bhi unknown bag ID ho to poora batch fail ho
sakta hai (500), ya TMS sirf existing bags wapas deta hai (200 with
partial data). Purana code 500 par **same chunk dobara retry** karta
tha aur phir **sequentially aadhe me todta** tha - 2^n calls, bahut
slow, aur 45 second ki deadline khatam hone par sirf 30-40 bags hi
dikhte the.

### 37.2 The fix (core/tms.py)

`bag_multi_track()` (aur `multi_track()`) ab:

* **300 IDs per call** (TMS ka max) - pehle 200 tha,
* 500 + "Bags not found" aaye to chunk **aadhe me todo** aur dono
  halves **parallel** me chalao (ek missing ID poori batch ko nahi
  duba deti),
* 200 par partial data aaye to jo mila wo rakho, baaki ko
  **missing** report karo (double work nahi),
* size 1 par bhi fail -> wo ID "missing" list me,
* **VPN OFF / relay down** par `TmsSearchError` - job PAUSE ho jata
  hai, data safe rehta hai.

### 37.3 The QUEUE (core/bulkbags.py)

Poora kaam ek persistent queue me chalta hai:

```
private/bulk_bags_state.json      queue (chunks) + counters
private/bulk_bags_ids.txt         original bag list
private/bulk_bags_found.txt       jinke record mil gaye
private/bulk_bags_missing.txt     jo TMS me nahi mile
private/bulk_bags_shipments.txt   un bags ke shipment IDs
```

Queue ka har item = ek chunk (300 bag IDs). Worker 6 chunks ek saath
chalaata hai, har chunk ke baad:

1. result turant save (found / missing / shipments),
2. chunk `done` mark + state file save,
3. next chunk uthata hai.

Is liye:

* app 45 min par restart ho jaye to queue **wahi se** aage chalta hai,
* ek chunk fail ho to sirf wo chunk pending rehta hai - baaki kaam
  nahi rukta,
* VPN laptop offline ho to job PAUSE (message clear) - wapas aate hi
  queue aage chalta hai,
* `bags.json` sirf har 6 chunk me dobara likha jata hai (poora file
  rewrite bahut mehnga hota 1 lakh bags par).

UI par queue live dikhta hai: pending / done / failed chunks, TMS calls,
split count aur "not in TMS" count. Missing IDs ki list
**Download not-found IDs** button se nikal sakti hai.

### 37.4 Excel upload

`.xlsx` / `.xlsm` file bhi seedha upload ho sakti hai - server par
`openpyxl` se saare cells ka text nikal kar bag IDs parse hote hain.
(file RAW bytes me jaati hai - `multipart/form-data` front.php (PHP)
nahi bhej sakta.)

### 37.5 Live test (2026-12-04)

User ke 988 bag IDs (`bulk bags ids.xlsx`) ka live test:

```
upload (xlsx)      -> 988 IDs parsed
4 chunks (300/300/300/88) -> 20 TMS calls, 0 split
bags found         -> 148      (baaki 840 sach me TMS me nahi hain)
shipments          -> 4,683 added to All Shipments
errors             -> 0
shipments total    -> 69,487 -> 73,773 (+4,286)
```

Self-test section **42** cover karta hai: queue (4 chunks), missing
reporting, worker-offline pause aur 500-par-split ka fix.

### 37.6 TMS ka PARTIAL data - asli reason (partial = missing nahi)

Live relay store + direct probes se pata chala ki TMS **200 (success) par
sirf PARTIAL data** deta hai - request me poore 300 bag IDs bheje, par
response me sirf 16 / 52 / 69 bags aaye:

```
sent=300  -> 200, got=16
sent=300  -> 200, got=69
sent=300  -> 200, got=52
sent=88   -> 200, got=11
sent=10   -> 200, got=10   (chhota batch = poora data)
```

Relay DB me raw response dekha to confirm kiya:

```json
{"status":"success","count":1,"results":[{"data":[ ...16 items... ]}]}
```

Yani problem "all-or-nothing 500" hi nahi - TMS bade batch me **data
chhota kar deta hai** (bahut bade bags / timeout / internal limit).

Is liye pehle ka code galat report kar raha tha: jo IDs response me nahi
aaye unhe "missing" (not in TMS) maan liya jata tha. Live 988-ID test
me 840 IDs "missing" mark hue, jabki unme se kai (jaise
`EBMLDEL-130127`) TMS me EXIST karte hain - wo sirf 10-ID ke chhote
batch me dikhte hain.

**Fix (core/tms.py):**

| situation | pehle | ab |
|---|---|---|
| 200 + sab IDs mila | ok | ok |
| 200 + kuch IDs nahi mile | "missing" ❌ | `partial` (unconfirmed) ✅ |
| 200 + single ID nahi mila | missing | missing (confirmed) ✅ |
| 500 "Bags not found" | split | split ✅ |
| 500 (TMS internal error) | split → "failed" | `partial` (retry) ✅ |
| VPN OFF / relay down | pause | pause ✅ |

`partial` IDs chhote chunk me **dobara check** hote hain (ladder):

```
300  ->  75  ->  15  ->  5  ->  1
```

size 1 par bhi data nahi aaya = ID confirmed "not in TMS".

**Queue me re-check (core/bulkbags.py):**

Job ka queue ab 3 cheezein track karta hai:

* `queue` - asli chunks (300 IDs each),
* `queue` me **re-check items** (`ids` + `step`) - jinke liye TMS ne
  data nahi diya; ye chhote chunk me wapas queue me daal diye jaate
  hain,
* `missing` file - sirf wo IDs jinke liye TMS ne SUCCESS diya aur
  single-ID probe par bhi data nahi mila.

Is liye job **kabhi data kho nahi deta** - jo confirm nahi hua wo
pending re-check ke roop me queue me rehta hai, app restart par bhi
(state file me saved), aur chhote chunk me dobara try hota hai.

UI par naya KPI: **Re-check** (kitne IDs abhi dobara check ho rahe
hain) + Queue / Ship queue / Not in TMS / TMS calls.

Self-test section 42 me 3 naye checks: partial re-check, partial IDs
missing nahi, transient 500 par missing nahi.

### 37.7 CSRF token - asli blocker (205 EBADCSRFTOKEN)

Live relay store me raw responses dekh kar pata chala ki jo bade
`bag/multi-track` calls "error" de rahe the, wo asal me **HTTP 205**
the:

```json
{"csrfError":{"message":"invalid csrf token","code":"EBADCSRFTOKEN"}}
```

Yani TMS POST (multi-track) ko **36-char page csrf-token** chahiye
(config me jo 24-char `csrfSecret` hai wo kaam nahi karta). Token 1
ghante me stale ho jata hai aur relay ka session JWT bhi expire ho
sakta hai - tab har batch POST 205 pe fail hota tha (isiliye user ko
"30-40 bags hi aate" wala behaviour dikhta tha).

**Fix (`core/tms.py::_api`):**

1. POST se pehle session JWT expire hua hai to **pehle hi** naya
   session le lo (VPN laptop se `SESSION REFRESH`).
2. 205 + "csrf" aaye to: cached token clear -> page se naya token
   scrape -> **ek baar dobara try**.
3. phir bhi 205 -> naya SESSION (JWT) le lo aur next attempt.
4. 205/401/403 par chunk **split nahi** hota (wahi chunk dobara
   try hota hai) - warna calls 2x ho jate the.
5. 205 par koi ID "missing" nahi hota - sirf "unconfirmed" (queue
   usse baad me dobara check karegi).

Isi waqt same time ke shipment **track** (GET) calls 200 de rahe
the - matlab TMS chala tha, sirf POST ka token stale tha.

User side: Accops HySecure ka session VPN laptop
(`DESKTOP-3631OUD`) par login hona chahiye; sirf worker heartbeat
ka aana kaafi nahi - Accops session + VPN tunnel dono chahiye.

## 38. Queue Manager (menu) + Google Sheet ka naya format (05-Dec-2026)

### 38.1 Queue Manager - saari background queues ek jagah

Menu me **System** group ke andar ek **Queues** view hai. Ye 5 background
queues dikhata hai (status, progress %, found, missing, errors, last error,
last update) aur har row me **Stop** / **Resume** button:

| queue | engine | kaam |
|---|---|---|
| Super bulk bag search | `core/bulkbags.py` | 10,000+ bag IDs (300 per relay call) |
| Bulk import - tracking IDs | `core/bulkimport.py` | 50,000 - 1,00,000 tracking IDs |
| Bulk pull - linked shipments | `core/bulkpull.py` | bag se linked missing tracking IDs |
| Customer contact fill | `core/contact_bulk.py` | missing customer details (name/address) |
| Bag shipments follow | `core/bagfollow.py` | bag ke saare shipments + details |

**Stop = PAUSE, delete nahi.** Checkpoint file aur jo data aa chuka hai
wo safe rehta hai; Resume button se queue wahi se chalta hai. Panel me
**Stop all queues** button hai (confirm ke saath).

Admin ka stop **respect** hota hai: app restart par ya worker wapas aane
par wo queue apne aap restart nahi hota (`resume_if_needed()` aur worker
watchdog dono `cancelled by admin` ko check karte hain) - sirf Resume
button se.

API:

```
GET  /api/queues            -> {queues: [...]}
POST /api/queues/stop       {"kind": "bulk-bags"}
POST /api/queues/stop-all   {}
POST /api/queues/resume     {"kind": "bulk-bags"}
```

`core/queues.py` ek hi jagah se har engine ka state padhta hai
(`status()`), stop/resume karta hai (`cancel()` / `resume()`) aur jo
engine me stop nahi ho sakta uske liye button hide karta hai.

### 38.2 Google Sheet - A = bag ID, B = ek tracking ID per row

Sheet tabs `bag_list` aur `bags_ids` me ab **har tracking ID apni row
me** hai (column A = bag ID, column B = tracking ID). Pehle ek bag ki
saare IDs ek cell me comma se aati thi - wo format badla gaya hai.

Data **raw** le liya jaata hai - dashboard ke exclusion rules (FMPC /
MYEC prefix, position-4 `P`, RTO / Delivered status) sheet par apply
nahi hote, kyunki sheet me "saare tracking IDs" chahiye.

Naya endpoint (admin only):

```
GET /api/sheet-pairs -> {pairs: [[bag_id, tracking_id], ...], count, ...}
```

2 sources merge hote hain:

1. bulk bag search ka result - har bag ke apne shipment IDs,
2. poora shipment table - har shipment + uska current `bag_id`.

Ek tracking ID = ek row. Agar dono sources alag bag batate hain to
bulk-bag-search wala bag rakha jaata hai (user ke search ka result) aur
`conflicts` count report hota hai.

Sync script (repo ke bahar): `tools/bulk_sync_sheet.py sync` - likhne se
pehle purana data CSV backup hota hai (`private/`), aur background
watcher job khatam hone par sheet **automatically** refresh karta hai.

### 38.3 BUG FIX - nayi list par purani list ka data wipe ho raha tha

Nayi bag list start hote hi `found` / `missing` / `shipments` files
overwrite ho jati thi - iska matlab purani list ka **"not in TMS" list
hamesha ke liye kho jata tha** (988 list ke 49 missing IDs isi wajah se
gayab hue).

Ab (`core/bulkbags.py::archive_current`):

* nayi list start hone se **pehle** purani list archive hoti hai:
  `private/bulk_bags_history/` me `last_found.txt`, `last_missing.txt`,
  `last_shipments.txt`, `last_ids.txt` + har list ka timestamped copy
  (`ids_*.txt`, `missing_*.txt`, ...) + `index.json`,
* "Clear history" button bhi pehle archive karta hai,
* queue status me purani list dikhti hai (`prev_total`, `prev_missing`),
* not-in-TMS download purani list ke saath:
  `GET /api/bulk-bags/missing?history=1`.

Self-test section 42 me naya check: "nayi list par purani list archive
(missing list wipe nahi hoti)".

## 39. Queue Stop ka durable marker + "Status" tab live TMS sync (05-Dec-2026)

### 39.1 BUG FIX - admin ka Stop undo ho raha tha

Website se **Stop all queues** dabane ke baad bhi `bulk-bags`, `bulk-pull`
aur `contact-bulk` **apne aap restart** ho jaate the. Woh background job
relay ka lane pakad lete the - isliye interactive search (aur sheet sync)
500s+ tak atak jaate the.

**Root cause:** engines admin-stop ko sirf `st["error"] = "cancelled by
admin"` me store karte the. Par har phase me `st["error"] = ""` likha jata
tha (progress update ke time) - **marker wipe** ho jata tha. Auto-resume
(`resume_if_needed()`) aur worker watchdog usi field ko dekh kar job dobara
chala dete the.

**Fix:** naya **durable** flag `admin_stopped` state me - koi bhi phase ise
wipe NAHI kar sakta:

| engine | change |
|---|---|
| `core/bulkbags.py` | `cancel()` flag set + lane release; `_phase_multi` / `_phase_shipments` `error` wipe nahi karte; `resume_if_needed()` flag check |
| `core/bulkpull.py` | same (`cancel()` / `resume()` / `resume_if_needed()`) |
| `core/bulkimport.py` | same |
| `core/contact_bulk.py` | same |
| `core/bagfollow.py` | same |
| `core/queues.py` | `stop_all()` ke baad relay lane owner clear |

Flag sirf **admin ke Resume** par clear hota hai (`resume()` me
`admin_stopped = False`). `cancel()` par `tms.release_priority(LANE)` bhi
chalta hai - lane turant free ho jata hai.

Live verify (deploy ke baad): `POST /api/queues/stop-all` -> 3 queues
stopped; 8 second baad re-check me **koi queue restart nahi hui**.

Commit `ab22d8f` (pushed + deployed). Self-test: PASS=484 FAIL=0.

### 39.2 "Status" tab - live TMS data (Google Sheet project)

Root folder me naya project: **`google sheet project/`** (repo ke bahar -
credentials / relay secret kabhi GitHub pe nahi jaate).

Flow: `tracking_ids` tab (column A) -> **fresh read every run** -> TMS se
live data (relay -> VPN laptop -> TMS) -> `Status` tab (1 tracking ID = 1 row).

```
google sheet project/
├── sheet_status_sync.py   main script
├── run_daily.bat          daily runner (+ log)
├── install_task.bat       Task Scheduler me daily schedule register
├── README.md              usage + options + safety
├── data/records.json      local mirror (safe cache - crash se data nahi jaata)
├── data/last_run.json     last run summary
└── logs/                  run logs
```

Data source **LIVE TMS** hai - dashboard / website ka data use nahi hota.
Script `core/tms.py` ka relay client reuse karta hai (session, CSRF, challenge
solve, VPN detection - sab already tested code).

**Status tab - 39 columns:** tracking_id, status, status_group, is_delivered,
tier_type, shipment_type, total_price, delivery_pincode, delivery_hub,
current_hub, first_assigned_hub, first_receive_time, last_receive_time,
latest_update_time, customer_promise_date, logistics_promise_date,
promise_met, hours_to_promise, days_in_transit, hours_since_update,
number_of_attempts, bag_id, bag_status, items_count, item_names, item_ids,
cs_notes, hub_notes, on_hold_by_ops_reason, reverse_shipment_id,
forward_reverse_type, pay_state, pay_mode, pay_vendor, pay_channel,
pay_txn_status, pay_amount, fetched_at, source.

(Payment transaction ID aur customer PII nahi likhe jaate.)

**Safety:** har chunk ke baad mirror save (crash safe), relay fail par
4-retry + backoff + circuit-breaker reset, VPN/relay down par ruk jata hai
(kuch wipe nahi), TMS me na mile ID delete nahi hoti - agle run me retry.

**Speed (live):** chunk 1000 = ~20-25 s per 1000 IDs; chunk 500 = ~600 s
(bahut slow) - isliye default 1000. Full sheet (31,959 IDs) = ~10-15 min.

**Daily:** `install_task.bat` se Windows Task Scheduler me register
(`SheetStatusSync`, daily 04:00 AM).

