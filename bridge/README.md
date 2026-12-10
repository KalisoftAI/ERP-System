# Kalika Weighing Machine Python Bridge & Hardware Integration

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

- receive raw TSPL/TSPL2 bytes or plain ASCII weighing reports;
- reassemble complete XPML jobs or framed report chunks;
- derive the product suffix core size (`S=6`, `M=8`, `L=10`, `XL=12`);
- persist raw frames and parsed payloads locally;
- retry HTTPS delivery;
- report queue health and diagnostic heartbeats.

The Bridge must never:

- calculate tare or net weight as a business decision;
- create ProductionRecords;
- post inventory;
- write to Cloud SQL;
- import ERP models, `SessionLocal`, routers, or `weighing_service.py`.

Cloud Run ERP remains the only authority for dedupe, tare lookup, net calculation,
ProductionRecord creation, inventory posting, reporting, and audit.

## Existing implementation & architecture

`backend/app/services/weighing_tcp.py` is an ERP-process-local receiver intended
for development/testing. It directly imports ERP config, database models, and
business services, and it cannot be used as a standalone Windows Bridge.

The standalone Bridge has its own TCP receiver (`bridge/kalika_weighing_bridge`) and uses
the dedicated Bridge API endpoints instead.

## USR-TCP232-302 Binding & Hardware Setup

Confirmed topology:

- Manufacturer/model: USR-IOT `USR-TCP232-302`, type `C7`.
- Power input: `DC 5–7V`.
- Default IP: `192.168.0.7`.
- Label MAC: `D4:AD:20:DB:E8:C9`.
- Factory login shown on label: `admin / admin`; change it if still active.
- USR gateway mode: `TCP Client` (pointing to PC IP:8234) or `TCP Server`.
- Bridge port: `8234` (standard listening port).

The PC network adapter must be on the same subnet, for example `192.168.0.x` with a compatible mask, and must not use `192.168.0.7`. Reserve `192.168.0.7` for MAC `D4:AD:20:DB:E8:C9` in DHCP or set it statically in the USR utility.

## Data flow

1. Converter connects to the Bridge on TCP `8234`.
2. Only configured converter IPs are accepted.
3. Each connection gets its own frame buffer.
4. Complete frames end at `<xpml><end/></xpml>` or ASCII report boundaries.
5. The Bridge computes a deterministic UID from raw bytes: `BRIDGE_ID-<sha256(raw)[:24]>`.
6. The raw frame and parsed payload are committed to SQLite **before** forwarding.
7. A worker POSTs the payload to the ERP Bridge endpoint with exponential backoff.
8. ERP dedupes on `transaction_id`, resolves exact `(film_size, core_size_mm)` tare, creates the ProductionRecord, and posts inventory once.
9. `PROCESSED` and `DUPLICATE` are terminal successes for the local queue. Business failures go to `FAILED_REVIEW` for operator action.

## ERP API and authentication

Endpoints:

```http
POST /production/machine/bridge/transactions
POST /production/machine/bridge/heartbeat
POST /production/machine/frames
```

Headers:

```http
Authorization: Bearer <bridge-service-token>
X-Bridge-Id: office-pc-bs44
Content-Type: application/json
```

The ERP accepts either:

- `WEIGHING_BRIDGE_TOKEN` — service token string, or
- `WEIGHING_BRIDGE_TOKEN_SHA256` — preferred SHA-256 hex digest of the token.

Both are read from Cloud Run environment variables populated from Secret Manager by `deploy.sh`.

Create the preferred digest secret before deploying:

```bash
printf '%s' '<bridge-service-token>' | sha256sum | cut -d' ' -f1 | tr -d '\n' \
  | gcloud secrets create kalika-weighing-bridge-token-sha256 \
      --replication-policy=automatic --data-file=- --project=<PROJECT_ID>
```

## Configuration

Copy `config.example.toml` to:

```text
C:\ProgramData\Kalika\WeighingBridge\config.toml
```

Security notes:

- `environment = "production"` is the default in `config.example.toml` and requires HTTPS, TLS verification, `token_provider = "env"` or `"dpapi"`, no inline `erp.token`, and `dry_run = false`.
- Use `token_provider = "env"` for the Windows Service (`KALIKA_BRIDGE_TOKEN`).
- `token_provider = "dpapi"` decrypts a base64 DPAPI blob from `token_file`.
- `token_provider = "text"` is for laptop testing only.

## Windows Service installation

Requirements on the office Windows PC:

- Python 3.11+ and `pywin32` in the virtual environment (`pip install -r bridge/requirements.txt`);
- static LAN IP, e.g. `192.168.0.201`;
- outbound HTTPS to the Cloud Run ERP endpoint;
- PowerShell run **as Administrator** to create a machine environment variable and service.

Install:

```powershell
cd C:\Path\To\ERP-System\bridge
$token = Read-Host "Bridge service token" -AsSecureString
.\install-windows-service.ps1 -ConfigPath C:\ProgramData\Kalika\WeighingBridge\config.toml -BridgeToken $token
```

Update:

```powershell
.\update-windows-service.ps1
```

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

## Queue behavior

| Status | Meaning |
|---|---|
| `PENDING` | Waiting for first attempt or retry |
| `IN_FLIGHT` | Claimed by the forwarder; reset on restart |
| `ACKED` | ERP returned `201 PROCESSED` |
| `ACKED_DUPLICATE` | ERP returned `200 DUPLICATE`; no new record/stock |
| `ACKED_DRY_RUN` | Local test only; never sent |
| `FAILED_REVIEW` | Business/validation/auth failure requiring review |
| `PARSE_FAILED_REVIEW` | Raw frame saved but parse failed |

## Business rules

- `STRETCH FILM - S` → core `6 mm`
- `STRETCH FILM - M` → core `8 mm`
- `STRETCH FILM - L` → core `10 mm`
- `STRETCH FILM - XL` → core `12 mm`
- Film Size and Core Size are separate fields.
- Tare lookup is exact `(film_size, core_size_mm)`.
- Missing tare stays `PENDING`; no zero or borrowed tare.
- Barcode payload is audit-only and never the transaction ID.
- Inventory is posted only by ERP business logic.

## Heartbeat & Telemetry

The Bridge sends a health heartbeat to the ERP every 30 seconds (`POST /production/machine/bridge/heartbeat`).
Heartbeat requests NEVER create transactions, records or stock movements.

Payload fields (all UTC):
- `bridge_version`, `service_running`, `tcp_listener_running`
- `tcp_host`, `tcp_port`, `connected_client_ips`
- `last_frame_received_at`, `last_weight_received_at`
- `last_successful_erp_sync_at`
- `queue`: `{pending, in_flight, failed, review, total}`
