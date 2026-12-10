# Hardware / USB Integration, Custom API & Secured GCP Migration Roadmap

> Branch: `docs/gcp-hardware-usb-roadmap` (created from `master`; `master` is deployed — docs only, no push)
>
> Companion docs: [ROADMAP.md](./ROADMAP.md), [ROADMAP-DETAILS.md](./ROADMAP-DETAILS.md),
> [SECURITY-REVIEW.md](./SECURITY-REVIEW.md), [WEIGHING-PRINTER-INTEGRATION.md](./WEIGHING-PRINTER-INTEGRATION.md)
>
> Scan date: 2026-12-09 (Windows workstation). Sources: local USB/PnP enumeration,
> `feat/hardware-rs232-api` bridge + ERP API code, `deploy.sh`, `cloudbuild.yaml`,
> `backend/app/main.py`, and the existing roadmap/security docs.

---

## 1. Scope and guardrails

This document consolidates three things that were previously spread across files:

1. **Hardware attached over USB** — what is actually connected to this workstation, and how
   USB/serial adapters relate to the ERP hardware integration.
2. **Custom hardware API details** — the machine-ingestion endpoints the bridge talks to.
3. **Secured, layer-wise GCP environment migration** — architecture components, layered
   security controls, and a progress-tracked roadmap from local to production.

Guardrails (unchanged from the existing docs):

- `master` is deployed; this branch contains **documentation only** — no code or schema changes.
- Never commit `.env`, tokens, passwords, or service-account JSON. Use Secret Manager.
- The Kalika logo (`frontend/public/kalika-logo.jpeg`) is read-only.
- The hardware API was ported from `feat/hardware-rs232-api` into this branch; deployed `master`
  still does **not** contain `backend/app/routers/production_records.py`. Promoting the API to a
  deployed environment requires a reviewed merge/PR, not just a deploy of `master`.

---

## 2. USB hardware attached to this workstation (observed)

Collected with `Win32_PnPEntity`, `Win32_USBController`, `Win32_SerialPort` and
`Get-PnpDevice -Class Ports`. This is the **local bridge host**, not the plant weighbridge.

| Device | VID/PID or instance | Status | Relevance |
|--------|---------------------|--------|-----------|
| FTDI USB Serial Port (COM3) | `FTDIBUS\VID_0403+PID_6001+FTB6SPL3A` | Unknown | **Best candidate** for RS232 indicator/gateway serial capture; repo prefers FTDI over CH340 |
| USB-SERIAL CH340 (COM4) | `USB\VID_1A86&PID_7523` | Unknown | Alternative USB-serial adapter; validate stability before production use |
| Communications Port (COM1) | `ACPI\PNP0501\0` | OK | Native onboard serial (not USB) |
| Realtek Bluetooth Adapter | `USB\VID_0BDA&PID_C820&MI_00` | OK | Radio interface; no ERP role |
| Realtek 8821CU Wireless LAN 802.11ac USB NIC | `USB\VID_0BDA&PID_C820&MI_02` | OK | Network path to `192.168.0.7` gateway possible, but wired is preferred |
| USB Composite Device (Realtek radio) | `USB\VID_0BDA&PID_C820` | OK | Parent composite device |
| USB Input Device | `USB\VID_10C4&PID_0005` | OK | Silicon Labs VID; identify exact device before assigning a role |
| USB Composite Device / HID interfaces | `USB\VID_1A2C&PID_2124` (+ `MI_00`, `MI_01`) | OK | Input/HID class; no ERP role |
| USB Input Device | `USB\VID_0483&PID_0011` | OK | STMicroelectronics VID; identify before assigning a role |
| USB Root Hub (USB 3.0) ×3 | `USB\ROOT_HUB30\...` | OK | Host controller hubs |
| AMD USB 3.10 eXtensible Host Controller ×3 | `Generic USB xHCI Host Controller` | OK | USB 3.x host controllers |

Reading the result:

- `Status = Unknown` on the serial adapters means the driver node exists but the device is not
  actively presenting a stream — verify with `bridge/check_connection.ps1` and a loopback test
  before treating either port as a live scale input.
- The ERP integration does **not** consume USB directly in the cloud. USB-serial adapters are a
  **local edge concern**: the indicator speaks RS232, a serial-to-Ethernet gateway (or a PC with
  a USB-serial adapter) converts it to TCP/TLS before it reaches GCP.
- Keep the cable away from AC/motor lines; prefer FTDI; prefer gateway USB or TCP over raw COM
  for printer output. Do not power the printer from the indicator.

Re-run the scan:

```powershell
Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPDeviceID -like 'USB\*' } |
  Select-Object Name, Manufacturer, Status, PNPDeviceID | Format-Table -AutoSize
Get-PnpDevice -Class Ports | Select-Object FriendlyName, Status, InstanceId | Format-Table -AutoSize
```

---

## 3. Hardware → ERP topology (repo integration)

The confirmed topology from `bridge/README.md` is a **USR-TCP232-302** serial-to-Ethernet
gateway (MAC `D4:AD:20:DB:E8:C9`, IP `192.168.0.7`, TCP Server mode) feeding the Windows
bridge. The weighing/printer design in `WEIGHING-PRINTER-INTEGRATION.md` adds the indicator
and the TSC TTP-244 Pro label printer on the same edge host.

```
 +-------------------+  RS232 / load-cell   +--------------------------+
 | Weighing indicator|  (baud/parity TBD)   | USR-TCP232-302 gateway   |
 | + platform        |<-------------------->| 192.168.0.7 : <USR port> |
 +-------------------+                      | TCP Server, MAC bound    |
          |                                 +------------+-------------+
          | (optional direct USB-serial:               | TCP / TLS (future)
          |  COM3 FTDI or COM4 CH340)                   v
          |                                 +--------------------------+
          +------------------------------->| Windows edge bridge       |
                                           | - frame buffer / parser   |
                                           | - SQLite retry queue      |
                                           | - heartbeat + diagnostics |
                                           +------+-----------+--------+
                                                  |           |
                                    Bearer JWT API|           |JSONL logs
                                                  v           v
                                        +-------------------+  +----------------+
                                        | Cloud Run ERP API |  | Cloud Storage  |
                                        | (FastAPI)         |  | gs://kalisoftai|
                                        +---------+---------+  | -datahub/Logs  |
                                                  |             +----------------+
                                                  v
                                        +-------------------+
                                        | Cloud SQL (PG)    |
                                        | weighing_transactions,
                                        | machine frames, audit|
                                        +-------------------+

 Printer path: edge bridge/host --USB/RAW--> TSC TTP-244 Pro (100 mm gap labels, TSPL-EZ)
 Key rule: weight is frozen at capture, stored in ERP, then printed. Reprints use stored weight.
```

Bridge modes: `tcp_client` (confirmed topology), `tcp_server` (optional), `simulation` (local
dev). Parser modes: `raw` (capture only — safe default until the real frame format is known),
`regex` (after a verified sample frame), `simulation`. `DRY_RUN=true` keeps readings out of ERP
until approved.

---

## 4. Custom hardware API details

All machine endpoints are under the `production_records` router
(`APIRouter(prefix="/production", tags=["production-records"])`). Auth is a least-privilege
JWT sent as `Authorization: Bearer <token>` by the bridge; interactive ERP routes use the
existing `CurrentUser` / `AllStaff` / `ManagerOrAdmin` dependencies.

| Method | Path | Purpose | Notes |
|--------|------|---------|-------|
| `POST` | `/auth/login` | Obtain JWT (`access_token`) | Used only when no dedicated `ERP_TOKEN` is issued |
| `POST` | `/production/machine/transactions` | Submit a parsed weighing transaction | Required: `size`, `box_number`, `gross_weight`; optional: `product_id`, `product`, `item_code`, `grade`, `micron`, `production_date`, `barcode`, `remark`, `transaction_id`, `machine_id`. Returns `PROCESSED` / `DUPLICATE`; `422` is non-retryable |
| `GET` | `/production/machine/transactions` | List / triage received transactions | Supports dedup + failed-transaction grouping |
| `POST` | `/production/machine/frames` | Store raw frame telemetry | Non-blocking; `ERP_FRAME_REPORT_MODE = all \| parsed \| errors \| none` |
| `GET` | `/production/machine/frames` | Read captured frames | Used by `/machine-bridge` diagnostics |
| `POST` | `/production/machine/heartbeat` | Report device health + counters | Health values: `CONFIG_ERROR`, `DISCONNECTED`, `CONNECTING`, `CONNECTED_NO_DATA`, `RECEIVING_UNPARSED`, `CONNECTED_STALE`, `UNSTABLE`, `STABLE`, `DEVICE_ERROR` |
| `GET` | `/production/machine/status` | Combined connection, diagnostics, error breakdown | Returns `diagnostics`, `error_breakdown.bridge/frames/transactions`, `recent_errors` |
| `PUT` | `/production/machine/config` | Update bridge config from ERP | Server-side config source |
| `POST` | `/production/machine/scan` | Trigger a scan/ingest cycle | Operator action |
| `POST` | `/production/machine/simulate` | Generate a simulated reading | Development / UAT only |
| `GET/POST/PATCH/DELETE` | `/production/settings/tare-weights[/{id}]` | Tare-weight settings | CRUD for approved tare values |
| `GET/POST` | `/production/records[/{id}]` | Box-wise production records from weighments | `POST /records/{id}/retry-sync` re-syncs a failed record |
| `GET` | `/production/records/summary`, `/size-summary`, `/daily-summary`, `/sizes`, `/report/csv` | Reporting views over weighing data | Read-only |
| `GET` | `/machine-bridge` (frontend route) | Operator UI for health, raw frames, inbox | Polls every 2 s; never mutates production records |

Example transaction payload (bridge → ERP):

```json
{
  "size": "400mm",
  "box_number": "BOX-20261209-001",
  "gross_weight": "26.500",
  "barcode": "SIM-9f3c1a2b4d5e",
  "transaction_id": "9f3c1a2b4d5e",
  "machine_id": "BS44"
}
```

ERP-side path (when promoted to master):

1. Register `production_records.router` in `backend/app/main.py` (the deployed main.py currently
   imports 30 routers but **not** `production_records`).
2. Ensure tables from `backend/app/models.py` (`weighing_transactions`, frame/heartbeat tables)
   are created idempotently — see `backend/app/services/machine_integration.py` and
   `backend/app/services/weighing_service.py`.
3. Run with `DRY_RUN=true` first; switch to live only after a signed frame spec and UAT.

> The API names in `WEIGHING-PRINTER-INTEGRATION.md` (`/devices`, `/weighments`, `/print-jobs`)
> are a **proposed** design; the implementation on `feat/hardware-rs232-api` uses the
> `/production/machine/*` surface above. Treat the latter as authoritative.

---

## 5. Architecture components (standard)

```
+-----------------------------------------------------------------------------------+
| OPERATOR / PLANT EDGE (on-prem, Windows bridge host)                              |
|  indicator -> RS232 -> USR gateway -> TCP -> bridge (parser, queue, heartbeats)    |
|  TSC printer <- USB/RAW <- edge host      logs -> GCS (background uploader)        |
+----------------------------------------+------------------------------------------+
                                         | HTTPS / Bearer JWT (mTLS later)
+----------------------------------------v------------------------------------------+
| GCP - asia-south1 (deploy.sh defaults)                                            |
|                                                                                   |
|  Cloud Build + Artifact Registry  -->  Cloud Run (kalika-erp, non-root)           |
|       | image scan                       | FastAPI + React SPA, /health           |
|       v                                  v                                        |
|  Secret Manager                     Cloud SQL PostgreSQL (private IP)             |
|   (db pass, JWT, mail)               + audit_logs + weighing_transactions         |
|                                                                                   |
|  IAM service accounts (cloudsql.client, storage.objectViewer/objectAdmin)         |
|  Cloud Logging + Cloud Monitoring   Cloud Storage (docs, reports, JSONL logs)     |
+-----------------------------------------------------------------------------------+
```

Current deploy facts (`deploy.sh`, `cloudbuild.yaml`):

- Region `asia-south1`, service `kalika-erp`, Artifact Registry repo `kalika-erp`, image
  `<region>-docker.pkg.dev/<project>/kalika-erp/app:<tag>`.
- Cloud Run: `--allow-unauthenticated`, `--port=8080`, `--memory=1Gi`, `--cpu=1`,
  `--min-instances=0`, `--max-instances=3`, `--timeout=120`, Cloud SQL attachment.
- Secrets: DB password via `--set-secrets`; `JWT_SECRET` and `MAIL_PASSWORD` still partly
  env-based (see layered fixes below). Logs bucket: `kalisoftai-datahub`.

---

## 6. Secured layer-wise GCP environment

Each layer has an explicit control set and an owner gate. This is the security refinement of
`SECURITY-REVIEW.md` — the HIGH findings are prerequisites for moving past Layer 3.

```
+===================================================================================+
| L7  SUPPLY CHAIN        pinned deps | Artifact Registry on-push scan | pip-audit    |
|     Build provenance    cloudbuild.yaml | no build tools in runtime image           |
+-----------------------------------------------------------------------------------+
| L6  OBSERVABILITY       structured JSON logs | audit_logs on every mutation        |
|     Cloud Logging       GCS JSONL archive | alerts on queue DEAD / device DEVICE_ERROR|
+-----------------------------------------------------------------------------------+
| L5  DATA                Cloud SQL private IP | backups + PITR | least-priv SA roles |
|     Secret Manager      DB pass, JWT_SECRET, MAIL_PASSWORD — never env/plain       |
+-----------------------------------------------------------------------------------+
| L4  RUNTIME             non-root container | disable /docs,/redoc,/openapi in prod  |
|     Cloud Run           explicit CORS methods | body-size cap on uploads (413)      |
|                         no path traversal in SPA catch-all (_serve_frontend)       |
+-----------------------------------------------------------------------------------+
| L3  IDENTITY            IAP / authenticated Cloud Run for prod (no --allow-unauth)  |
|     IAM                 per-env service accounts | JWT secret via Secret Manager    |
|                         fail startup on default JWT secret in prod                 |
+-----------------------------------------------------------------------------------+
| L2  NETWORK             VPC + Serverless VPC Access | Cloud Armor rate limiting     |
|     Perimeter           static IP for gateway 192.168.0.7 + MAC/DHCP binding        |
|                         lock down COM/serial access to the bridge host only        |
+-----------------------------------------------------------------------------------+
| L1  EDGE / DEVICE       FTDI USB-serial preferred | PARSER_MODE=raw until verified   |
|     Hardware            DRY_RUN=true gate | local SQLite queue + bounded retries    |
|                         MAC/IP reservation | no printer power from indicator        |
+===================================================================================+
```

Layer-to-finding mapping:

| Layer | Security-review item | Status |
|-------|----------------------|--------|
| L5 | HIGH-1: `JWT_SECRET` passed via `--set-env-vars` in `deploy.sh:132-144` | Open — move to `--set-secrets` with `kalika-jwt-secret:latest` |
| L4 | HIGH-2: path traversal in `_serve_frontend` (`main.py:585`) | Open — resolve + `is_relative_to(_FRONTEND_DIST)` guard |
| L3 | M1 login throttling, M7 default JWT secret | Open — Cloud Armor / lockout + startup guard |
| L4 | M2 password policy, M3 public docs, M4 upload cap, M5 CORS | Open — see `SECURITY-REVIEW.md` |
| L5 | M6 `MAIL_PASSWORD` env var | Partially addressed (`MAIL_SECRET_ARG` exists, verify deployed env) |
| L7 | on-push scanning + `pip-audit` in CI | Open |
| L1 | bridge token least privilege, no committed `.env` | In progress — `ERP_TOKEN` placeholder in `.env.example` only |

---

## 7. GCP environment migration roadmap (progress tracked)

Environments: **local → dev → staging → prod**. Each gate must pass before the next.
Legend: `[##]` done, `[##..]` in progress, `[....]` planned, `[!!!!]` blocked.

```
PHASE / ENVIRONMENT        LOCAL      DEV        STAGING    PROD       GATE
0  Hardware discovery      [####]     [....]     [....]     [....]     Signed config sheet
1  Edge + bridge bench     [##..]     [....]     [....]     [....]     Stable frames 8h
2  Custom API promotion    [##..]     [....]     [....]     [....]     Router registered + tests
3  Security HIGH fixes     [....]     [##..]     [....]     [....]     Both HIGH items closed
4  Hardened dev deploy     [....]     [##..]     [....]     [....]     L3-L5 controls pass
5  Staging UAT             [....]     [....]     [....]     [....]     UAT + quality sign-off
6  Production cutover      [....]     [....]     [....]     [....]     Traffic 100% latest rev
7  SOP + support handover  [....]     [....]     [....]     [....]     First shift no escalation
```

| Phase | Deliverables | Exit criteria |
|-------|--------------|---------------|
| **0 — Discovery** | Confirm USB-serial port (COM3 FTDI preferred), USR TCP port, indicator protocol, capacity/division, label height/gap, printer quantity | All `NA` cells in `WEIGHING-PRINTER-INTEGRATION.md` replaced; signed config sheet |
| **1 — Edge bench** | USB-serial loopback, `check_connection.ps1`, raw-frame capture, `PARSER_MODE=raw`, `DRY_RUN=true` | 8-hour soak, zero missed stable frames; unplug/replug recovers |
| **2 — API promotion** | Merge `feat/hardware-rs232-api` → reviewed PR → register router → idempotent tables | `/production/machine/*` tests pass in dev; stored weight equals displayed weight |
| **3 — Security fixes** | Secret Manager for JWT/mail, SPA path guard, prod docs off, CORS explicit, upload cap, throttling | Both HIGH + M1–M7 closed or formally accepted |
| **4 — Hardened dev** | Per-env service accounts, VPC access, Artifact Registry scan, GCS log archive | No plaintext secrets in revision YAML; scan clean |
| **5 — Staging UAT** | Full flow with simulated + one live device, printer alignment, queue recovery | Operations + quality sign UAT; 50 consecutive labels scan clean |
| **6 — Production cutover** | `--allow-unauthenticated` removed / IAP, Cloud Armor, 100% traffic to latest revision | `/health` green, audit log complete, rollback revision ready |
| **7 — Handover** | SOPs in `frontend/docs/sops/`, spares, monitoring alerts, support rota | First production shift without escalation |

Progress today: discovery is partially evidenced by the USB scan and the confirmed USR
gateway binding; the bridge and API exist on a feature branch; security HIGH fixes and any
staging/prod migration are **not** done. This branch records the plan only.

---

## 8. File path index

### 8.1 Docs and deployment (this branch / master)

| Path | Role |
|------|------|
| `HARDWARE-USB-GCP-MIGRATION-ROADMAP.md` | This consolidated document |
| `ROADMAP.md` | Feature roadmap + progress tracker |
| `ROADMAP-DETAILS.md` | Code-level specification (quotes, VCI, SOPs) |
| `SECURITY-REVIEW.md` | Security findings and fixes |
| `WEIGHING-PRINTER-INTEGRATION.md` | Indicator/RS232/printer design |
| `WORKING_FLOW_DIAGRAM.md` | Business workflow diagrams |
| `BRANCHES.md` | Branch inventory |
| `README.md`, `dashboard.md` | Project overview / dashboard |
| `deploy.sh` | Cloud Run + Cloud SQL deployment (env vars, secrets, IAM) |
| `cloudbuild.yaml` | Artifact Registry image build substitutions |
| `Dockerfile`, `.dockerignore`, `.gitignore` | Container and secret hygiene |

### 8.2 Backend (master)

| Path | Role |
|------|------|
| `backend/app/main.py` | FastAPI app, CORS, migrations, SPA catch-all, router registration |
| `backend/app/config.py` | Settings / JWT defaults / CORS origins |
| `backend/app/database.py`, `backend/app/models.py`, `backend/app/crud.py`, `backend/app/schemas.py`, `backend/app/auth.py`, `backend/app/logging_setup.py` | Core ORM, schemas, auth, logging |
| `backend/app/routers/*.py` | 30 registered REST routers on master |
| `backend/app/services/email_service.py`, `backend/app/services/pdf_service.py` | Email + branded PDF generation |
| `backend/requirements.txt` | Pinned Python dependencies |
| `backend/tests/*.py` | Existing pytest suites |

### 8.3 Hardware API + bridge (ported from `feat/hardware-rs232-api`; not on deployed `master`)

| Path | Role |
|------|------|
| `backend/app/routers/production_records.py` | `/production/machine/*` + `/production/records/*` endpoints |
| `backend/app/services/machine_integration.py` | Frame/heartbeat/transaction storage, health statuses |
| `backend/app/services/weighing_service.py` | Box-wise production records from weighments |
| `backend/app/services/validation_v2.py`, `backend/app/services/migration_v2.py` | Dedup + business validation |
| `backend/app/models.py` (branch version) | `weighing_transactions` + related tables |
| `backend/app/schemas.py` (branch version) | `MachineHeartbeatIn`, frame/transaction schemas |
| `frontend/src/pages/MachineBridge.jsx` | Operator diagnostics UI (`/machine-bridge`) |
| `bridge/main.py` | Runtime loop, health, queue drain, reconnect |
| `bridge/config.py` | Validated settings from `bridge/.env` + repo `.env` |
| `bridge/device_client.py` | TCP client/server + simulation device sources |
| `bridge/parser.py` | Framing and raw/regex/simulation parsers |
| `bridge/erp_client.py` | JWT/password login, transaction/telemetry calls |
| `bridge/queue_store.py` | Durable SQLite queue, retries, dead letters |
| `bridge/logging_setup.py` | JSON logs, rotation, optional GCS upload |
| `bridge/check_connection.ps1`, `bridge/run_bridge.ps1` | Windows preflight + startup |
| `bridge/.env.example`, `bridge/requirements.txt`, `bridge/README.md` | Template, deps, bridge docs |

### 8.4 Getting the complete path list

```powershell
git ls-tree -r --name-only HEAD                 # all files on this branch
git ls-tree -r --name-only master                # all deployed files
git ls-tree -r --name-only feat/hardware-rs232-api   # hardware API + bridge files
git diff --name-only master...HEAD              # files changed by this branch
```

---

## 9. USB barcode hardware and the current pipeline

The attached USB hardware is **not** consumed directly by the cloud ERP. The confirmed
barcode path is a serial frame from the indicator/gateway; a USB keyboard-wedge scanner
would need a separate reader on the edge host and is **not** implemented.

```
 USB barcode scanner (HID, unconfirmed) --typed digits--> edge host
              OR scanner -> indicator RS232 -> USR-TCP232-302 (TCP Server)
                                      |
                                      v
                    Windows bridge: FrameBuffer -> parser (raw/regex/simulation)
                    allowed fields include: barcode, size, box_number,
                    gross_weight, transaction_id, machine_id
                                      |
                                      v
                    SQLite retry queue -> POST /production/machine/transactions
                                      |
                                      v
                    validation -> dedupe (transaction_id, then barcode)
                    -> tare snapshot -> net = gross - tare
                    -> ProductionRecord -> inventory (NET once per box)
                                      |
                        +-------------+--------------+
                        v                            v
              machine_frames / txn inbox      JSONL logs -> GCS
              /machine-bridge UI              (audit trail, no secrets)
```

Pipeline rules:

- The bridge never invents product, batch, lot, tare or net values.
- `transaction_id` is the dedupe anchor; the barcode is the fallback anchor.
- Duplicate transactions/barcodes never create duplicate records or stock.
- First live shift stays `PARSER_MODE=raw` and `DRY_RUN=true` until a real frame is approved.

---

## 10. API and UI changes implemented on this branch

| Area | Change | Files |
|------|--------|-------|
| Machine API | Ported 4 commits: receiving endpoints, dedupe/tare/net service, models, schemas, tests | `backend/app/routers/production_records.py`, `backend/app/services/{machine_integration,weighing_service}.py`, `backend/app/models.py`, `backend/app/schemas.py`, `backend/tests/test_production_records.py` |
| Router registration | `production_records.router` included **before** `production.router` so static `/production/machine/*` paths win | `backend/app/main.py` |
| Durable API logging | Startup/shutdown GCS uploader, HTTP request middleware, barcode/transaction detail fields | `backend/app/logging_setup.py`, `backend/app/main.py`, `backend/app/config.py` |
| Security | JWT secret via Secret Manager only; production default-secret guard; SPA path-traversal guard | `deploy.sh`, `backend/app/main.py` |
| GCS deploy config | `APP_ENV`, `LOG_DIR`, `GCS_LOG_*` env vars and `roles/storage.objectAdmin` for the Cloud Run SA | `deploy.sh` |
| Operator UI | `/machine-bridge` route + nav entry and health/inbox/raw-frame screen | `frontend/src/App.jsx`, `frontend/src/components/Layout.jsx`, `frontend/src/pages/MachineBridge.jsx` |
| Edge bridge | TCP client/server/simulation, parser, SQLite queue, JSONL + GCS uploader, Windows scripts | `bridge/*` |
| Local pre-deploy | Credential-free readiness check (routes, log fields, pipeline tests, GCS path) | `backend/scripts/predeploy_check.py` |
| Review gate | Human review tracker + continuous learning log | `REVIEW-LEARNING-LOG.md` |

---

## 11. GCS log storage contract

Both processes emit newline-delimited JSON and upload on a background thread. Uploads are
disabled locally and enabled in staging/prod; the Cloud Run and bridge service accounts need
`roles/storage.objectAdmin` on bucket `kalisoftai-datahub`.

| Producer | Object pattern | Key fields |
|----------|----------------|------------|
| Bridge | `gs://kalisoftai-datahub/Kalika_inventory/Logs/weighing/<environment>/<device_id>/YYYY/MM/DD/bridge.jsonl` | `timestamp`, `level`, `component`, `event`, `device_id`, `host`, `port`, `connection_id`, `sequence`, `correlation_id`, `barcode`, `transaction_id`, `gross_weight`, `parser_status`, `health_status` |
| ERP API | `gs://kalisoftai-datahub/Kalika_inventory/Logs/api/<APP_ENV>/YYYY/MM/DD/kalika-erp.jsonl` | `timestamp`, `event`, `request_id`, `http_method`, `http_path`, `http_status`, `duration_ms`, `user_id`, `user_role`, `medium`, `intent`, `barcode`, `transaction_id`, `device_id`, `machine_id`, `parser_status`, `gcs_object` |

Machine events written by the API: `machine.heartbeat.received`, `machine.frame.received`,
`machine.transaction.received` — each carries the barcode/transaction id captured from the
frame. Tokens, passwords and full environment dumps are never logged.

Enable locally without GCP credentials (object path is verified, not uploaded):

```powershell
python backend/scripts/predeploy_check.py
```

---

## 12. Local pre-deploy and human review

- Pre-deploy uses a temporary SQLite `DATABASE_URL`, `DEBUG=true`, a test-only `JWT_SECRET`,
  and `GCS_LOG_UPLOAD_ENABLED=false` — no credentials, no cloud writes.
- Gate: `git diff --check` → `npm run lint --prefix frontend` → pipeline pytest →
  `predeploy_check.py` → human diff review.
- Every increment is tracked `DRAFT → IN_REVIEW → APPROVED` in
  **[REVIEW-LEARNING-LOG.md](./REVIEW-LEARNING-LOG.md)**; this branch is held for review
  and is **not** pushed after the code changes.

---

## 13. Open decisions

- Which USB-serial port is the real indicator feed: COM3 (FTDI, preferred) or COM4 (CH340)?
- Actual USR TCP Server Local Port Number (9000 is only a placeholder).
- Confirm printer quantity — the source text lists the TSC line twice.
- Approve `PARSER_MODE=regex` only after a real frame exposes stable/barcode/size/box/weight.
- Decide prod exposure: authenticated Cloud Run + IAP vs Cloud Armor in front of public service.
- Schedule the security HIGH fixes before any staging/prod promotion.
