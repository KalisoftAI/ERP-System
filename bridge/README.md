# Kalika Weighing Machine Python Bridge

Standalone Windows Bridge for the Galaxy BS44 → USR-TCP232-302 → Kalika ERP workflow.

The Bridge is deliberately thin:

```text
Galaxy BS44
  → RS232
  → USR-TCP232-302 TCP Client
  → Office Windows PC:8234
  → Python Bridge
  → local SQLite queue
  → authenticated HTTPS POST
  → Cloud Run ERP
  → Cloud SQL
```

## Authority boundary

The Bridge may:

- receive raw TSPL/TSPL2 bytes;
- reassemble complete XPML jobs;
- derive the product suffix core size (`S=6`, `M=8`, `L=10`, `XL=12`);
- persist raw frames and parsed payloads locally;
- retry HTTPS delivery;
- report queue health.

The Bridge must never:

- calculate tare or net weight as a business decision;
- create ProductionRecords;
- post inventory;
- write to Cloud SQL;
- import ERP models, `SessionLocal`, routers, or `weighing_service.py`.

Cloud Run ERP remains the only authority for dedupe, tare lookup, net calculation,
ProductionRecord creation, inventory posting, reporting, and audit.

## Existing implementation conflict

`backend/app/services/weighing_tcp.py` is an ERP-process-local receiver intended
for development/testing. It directly imports ERP config, database models, and
business services, and it cannot be used as a standalone Windows Bridge.

It was left unchanged. The standalone Bridge has its own TCP receiver and uses
the dedicated Bridge API endpoint instead.

## Data flow

1. Converter connects to the Bridge on TCP `8234`.
2. Only the configured converter IP is accepted.
3. Each connection gets its own `TspFrameBuffer`.
4. A complete frame ends at `<xpml><end/></xpml>`.
5. The Bridge computes a deterministic UID from raw bytes:
   `BRIDGE_ID-<sha256(raw)[:24]>`.
6. The raw frame and parsed payload are committed to SQLite **before** forwarding.
7. A worker POSTs the payload to the ERP Bridge endpoint with exponential backoff.
8. ERP dedupes on `transaction_id`, resolves exact `(film_size, core_size_mm)`
   tare, creates the ProductionRecord, and posts inventory once.
9. `PROCESSED` and `DUPLICATE` are terminal successes for the local queue.
   Business failures go to `FAILED_REVIEW` for operator action.

## ERP API and authentication

Endpoint:

```http
POST /production/machine/bridge/transactions
```

There is no `/api` prefix on the backend itself; the frontend dev server rewrites
`/api` only for local development.

Headers:

```http
Authorization: Bearer <bridge-service-token>
X-Bridge-Id: office-pc-bs44
Content-Type: application/json
```

The body is the existing `WeighingTransactionIn` schema.

The ERP accepts either:

- `WEIGHING_BRIDGE_TOKEN` — service token string, or
- `WEIGHING_BRIDGE_TOKEN_SHA256` — preferred SHA-256 hex digest of the token.

Both are read from Cloud Run environment variables populated from Secret Manager
by `deploy.sh`. If both are present (during rotation), either value is accepted.
A malformed digest is reported as a `503` service misconfiguration, not a `401`
against the Bridge. Comparisons use UTF-8 bytes, so non-ASCII tokens are safe.
No human ERP account or personal token is used.

Create the preferred digest secret before deploying:

```bash
printf '%s' '<bridge-service-token>' | sha256sum | cut -d' ' -f1 | tr -d '\n' \
  | gcloud secrets create kalika-weighing-bridge-token-sha256 \
      --replication-policy=automatic --data-file=- --project=<PROJECT_ID>
```

`deploy.sh` reads the digest (or a raw-token secret named
`kalika-weighing-bridge-token`), validates/exposes it only through
`--set-secrets`, and never prints the value. Override the names with
`WEIGHING_BRIDGE_TOKEN_SHA256_SECRET` / `WEIGHING_BRIDGE_TOKEN_SECRET`.

## Configuration

Copy `config.example.toml` to:

```text
C:\ProgramData\Kalika\WeighingBridge\config.toml
```

Security notes:

- `environment = "production"` is the default in `config.example.toml` and
  requires HTTPS, TLS verification, `token_provider = "env"` or `"dpapi"`, no
  inline `erp.token`, and `dry_run = false`. Set `"development"` only on an
  isolated laptop/test network.
- Use `token_provider = "env"` for the Windows Service. The installation script
  sets the machine-level `KALIKA_BRIDGE_TOKEN` variable (or `-TokenEnvVar`);
  the name must match `erp.token_env` in the config.
- `token_provider = "dpapi"` decrypts a base64 DPAPI blob from `token_file`.
- `token_provider = "text"` is for laptop testing only and is rejected in
  production.
- Never commit a config containing a live token.

The Bridge starts the TCP receiver and SQLite queue even if the ERP credential
is missing or expired. Frames are durably queued first; the forwarder reloads
the credential lazily and retries on `401`/`403`, so token rotation does not
require a service restart or manual requeue.

## Laptop testing

From the repository root:

```bat
python backend\tests\test_tspl_parser.py
python backend\tests\test_production_records.py
python backend\tests\test_weighing_tcp.py
python backend\tests\test_bridge_auth.py
python bridge\tests\test_bridge_unit.py
python bridge\tests\test_local_flow.py
```

`test_local_flow.py` uses an in-memory SQLite ERP database and a local uvicorn
server. It never touches production Cloud SQL. The Bridge unit tests include
static/registration checks for the Windows Service; they do **not** claim that
service installation, start, or stop was verified on Windows.

To run the Bridge manually in console mode:

```bat
cd bridge
python -m kalika_weighing_bridge --config path\to\config.toml run
python -m kalika_weighing_bridge --config path\to\config.toml status
python -m kalika_weighing_bridge --config path\to\config.toml queue-status --items
```

For the local ERP itself:

```bat
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Use `http://localhost:5173/login` for the ERP UI if the frontend dev server is
also running.

## Windows Service installation

Requirements on the office Windows PC:

- Python 3.11+ and `pywin32` in the virtual environment (`pip install -r
  bridge/requirements.txt`);
- static LAN IP, e.g. `192.168.0.201`;
- outbound HTTPS to the Cloud Run ERP endpoint;
- PowerShell run **as Administrator** to create a machine environment variable
  and service.

Install (secret is prompted for, not placed in shell history):

```powershell
cd C:\Path\To\ERP-System\bridge
$token = Read-Host "Bridge service token" -AsSecureString
.\install-windows-service.ps1 -ConfigPath C:\ProgramData\Kalika\WeighingBridge\config.toml -BridgeToken $token
```

If `erp.token_env` is not `KALIKA_BRIDGE_TOKEN`, also pass `-TokenEnvVar`. For
DPAPI, set `erp.token_file` in the config and omit `-BridgeToken`.

Update:

```powershell
.\update-windows-service.ps1
```

Both scripts check native exit codes and the final service state; a failure
exits non-zero. The install script restricts the install/data/config ACLs to
SYSTEM and Administrators, sets auto-start and failure actions, and verifies
`Running` via `Get-Service` plus the Bridge `status` command. The update script
stops the service first, backs up the full data directory (including SQLite
`-wal`/`-shm` files), the installed package, and requirements, then rolls all
of them back on failure before restoring the previous service state.

The service:

- starts automatically at boot;
- restarts after crashes via `sc.exe failure`;
- writes rotating logs to `logging.directory`;
- handles graceful Windows stop/shutdown with SCM checkpoints/wait hints;
- recovers `IN_FLIGHT` queue rows after restart.

Manual service commands:

```bat
python -m kalika_weighing_bridge --config C:\ProgramData\Kalika\WeighingBridge\config.toml install
python -m kalika_weighing_bridge --config C:\ProgramData\Kalika\WeighingBridge\config.toml update
python -m kalika_weighing_bridge start
python -m kalika_weighing_bridge stop
python -m kalika_weighing_bridge restart
```

## Network requirements

Converter:

```text
Baud: 9600
Data bits: 8
Parity: None
Stop bits: 1
Flow control: None
RFC2217: Off
Mode: TCP Client
Destination: office PC static IP
Port: 8234
PackLen: 400
```

Windows firewall:

```text
Inbound TCP 8234: allow only 192.168.0.7/32 (converter IP)
Outbound TCP 443: Cloud Run ERP
DNS and NTP: approved internal sources
```

No inbound internet port forwarding is needed. Do not add port `8234` to Cloud
Run or the ERP container.

## Queue behavior

SQLite queue path is configured by `queue.db_path`. Main states:

| Status | Meaning |
|---|---|
| `PENDING` | Waiting for first attempt or retry |
| `IN_FLIGHT` | Claimed by the forwarder; reset on restart |
| `ACKED` | ERP returned `201 PROCESSED` |
| `ACKED_DUPLICATE` | ERP returned `200 DUPLICATE`; no new record/stock |
| `ACKED_DRY_RUN` | Local test only; never sent |
| `FAILED_REVIEW` | Business/validation/auth failure requiring review |
| `PARSE_FAILED_REVIEW` | Raw frame saved but TSPL parse failed |

Retry is enabled for network errors, timeouts, `429`, and `5xx`. It uses
exponential backoff with jitter. Business failures are not retried blindly.
SQLite uses `journal_mode=WAL` with `synchronous=FULL` so committed frames
survive power loss.

Only acknowledged rows are purged: `queue.retention_days` (default `30`) and
`queue.retention_max_rows` (default `10000`); `0` disables either rule.
Review rows are never removed automatically. Run
`python -m kalika_weighing_bridge --config ... purge` for manual cleanup.
A `PARSE_FAILED_REVIEW` row is not retried until `requeue` reparses the saved
raw frame; a raw frame without a payload is never looped endlessly.

A complete frame is always processed even if a later unterminated chunk in the
same TCP segment exceeds `max_frame_bytes`; only the oversized tail is dropped
and counted.

A re-send after ERP acceptance returns `DUPLICATE`. To complete a missing-tare
record, configure the tare in ERP and use the existing Retry Sync action; do not
replay the raw frame expecting a new calculation.

## Business rules

- `STRETCH FILM - S` → core `6 mm`
- `STRETCH FILM - M` → core `8 mm`
- `STRETCH FILM - L` → core `10 mm`
- `STRETCH FILM - XL` → core `12 mm`
- Film Size and Core Size are separate fields.
- Tare lookup is exact `(film_size, core_size_mm)`.
- Missing tare stays `PENDING`; no zero or borrowed tare.
- Barcode payload is audit-only and never the transaction ID.
- One common existing `STRETCH FILM` product master is reused.
- Inventory is posted only by ERP business logic.

## Remaining production blockers

Before office installation/go-live:

1. Manually review and apply `backend/migrations/2026_11_27_tare_core_size.py`
   to the verified Cloud SQL database. It is prepared only and was not executed.
2. Confirm one common `STRETCH FILM` product master in production.
3. Configure production tare rows: `500/6`, `500/10`, `500/12`.
   Leave `500/8` unset until the real value is supplied.
4. Create the Bridge token/digest secret in Secret Manager, then deploy the new
   ERP Bridge endpoint with `deploy.sh` (it wires the secrets automatically).
5. Provision the office PC static IP, power/UPS, NTP, logging location, and
   restricted service account.
6. Configure the Windows firewall and converter settings.
7. Install/start the Windows Service on Windows with `pywin32` and verify
   queue/ERP health. The repository test suite does not perform this step.

No migration, firewall change, converter change, Cloud Run deployment,
production database change, service installation, commit, or push is performed
by this package.


## Heartbeat (Machine Integration dashboard)

The Bridge sends a health heartbeat to the ERP every 30 seconds
(erp.heartbeat_interval_seconds, default 30; must be 5-3600).

Endpoint: `POST /production/machine/bridge/heartbeat`
Authentication: same `Authorization: Bearer <token>` + `X-Bridge-Id` as the
transaction endpoint. Heartbeat requests NEVER create transactions, records or
stock movements.

Payload fields (all UTC):

- `bridge_version`, `service_running`, `tcp_listener_running`
- `tcp_host`, `tcp_port`, `connected_client_ips`
- `last_frame_received_at`, `last_weight_received_at`
- `last_successful_erp_sync_at`
- `queue`: `{pending, in_flight, failed, review, total}`

Heartbeat failures are logged and retried with bounded exponential backoff.
They never interrupt TCP reception, the local SQLite queue or transaction
forwarding. The service stops the heartbeat thread cleanly on shutdown.


## Supported weighing input formats

The Bridge accepts both:

1. TSPL/XPML print jobs ending with `<xpml><end/></xpml>`.
2. Plain ASCII weighing reports framed by dashed lines, for example::

       ----------------------------------------
       Batch No: 021226w
       Serial No.: 19
       Start Date: 03/12/2026 Thu
       Start Time: 07:02:52 PM
       Size: 300
       Grade: HG
       Micron: 51
       PLU NAME: STRETCH FILM - XL
       Gross Weight: 4.905 kg
       ----------------------------------------

ASCII reports are parsed only when mandatory fields are present
(`PLU NAME`, `Serial No.`, `Size` and `Gross Weight`).
`Start Date + Start Time` is interpreted as IST and converted to UTC.
Framing works across fragmented TCP packets and does not depend on connection
closure. The raw-frame hash remains the dedupe anchor, so replaying identical
bytes cannot create duplicate production records or inventory movements.
