# Technical Report — Galaxy BS44 → Kalika ERP Integration Architecture

**Mode: analysis only.** No source code, environment variables, network settings, firewall rules, database records, infrastructure, commits, pushes, or deployments were changed. No migration was executed and the TCP receiver was not started.

---

## 1. Current architecture analysis

### 1.1 Repository/deployment state

Current branch: `HR_Dev`. The BS44 work is present but largely **uncommitted**.

Modified/untracked implementation files include:

- `backend/app/services/tspl_parser.py`
- `backend/app/services/weighing_tcp.py`
- `backend/app/services/product_core_mapping.py`
- `backend/app/services/weighing_service.py`
- `backend/app/routers/production_records.py`
- `backend/app/models.py`
- `backend/app/schemas.py`
- `backend/app/config.py`
- `backend/app/main.py`
- `frontend/src/components/ProductionRecords.jsx`
- `backend/migrations/2026_11_27_tare_core_size.py`
- tests for parser, TCP receiver, and weighing service logic

Production deployment artifacts:

- `Dockerfile` builds React frontend into the FastAPI image.
- Runtime starts:

```text
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1
```

- `cloudbuild.yaml` builds and pushes the image.
- `deploy.sh` deploys one Cloud Run service:
  - service: `kalika-erp`
  - port: `8080`
  - Cloud SQL via Auth Proxy
  - `--allow-unauthenticated`
  - min 0, max 3 instances
- No `docker-compose` file.
- No `EXPOSE 8234`, no `--port=8234`, no TCP load balancer, and no Cloud Run raw TCP ingress configuration.

### 1.2 Current runtime environment

Observed locally:

- ERP backend: `127.0.0.1:8000`, direct Python/ASGI process, not Docker.
- ERP frontend dev server: `[::1]:5173`, proxying `/api` to `127.0.0.1:8000`.
- Cloud Run ERP health endpoint is live and database-connected.
- Local Docker daemon is not running.
- Port `8234` is not listening.
- Local laptop IP is `10.15.116.167/24`; it is **not** `192.168.0.201`.
- Converter at `192.168.0.7` is not reachable from this laptop.
- Separate Sales Agent repo has its own Vite and FastAPI services and has caused earlier port conflicts around `8000` and `5173`.

### 1.3 What is already implemented

| Area | Status | Details |
|---|---|---|
| TSPL/XPML parser | Implemented | `tspl_parser.py` buffers bytes, detects TSPL/XPML jobs by end marker, handles split TCP chunks, extracts labels, barcode payload, gross weight, box, size, grade, date, micron, and derives core size from product suffix. |
| Fixture tests | Implemented | `test_tspl_parser.py` includes real Fixture A bytes split 400/400/303 and synthetic Fixture B sticker values. |
| TCP receiver | Implemented | `weighing_tcp.py` is a threaded TCP server with start/stop, counters, raw hex logging, per-connection frame buffering, and dedupe-safe ingestion. |
| Receiver lifecycle | Implemented | Opt-in via `WEIGHING_TCP_ENABLED=true` plus saved `TCP_IP` config, or manual manager/admin start. Shutdown hook stops it. |
| Machine APIs | Implemented | `/production/machine/status`, `/machine/config`, `/machine/receiver/start`, `/machine/receiver/stop`, `/machine/transactions`, `/machine/simulate`. |
| Machine UI | Implemented | Machine Integration tab shows receiver status/counters and manager/admin Start/Stop controls; status polls every 5 seconds. |
| Weighing ingestion | Implemented | `weighing_service.py` validates, dedupes, resolves tare, calculates net, creates ProductionRecord, and posts inventory exactly once. |
| Tare lookup | Implemented | Exact `(size, core_size_mm)` only. No fallback. 8 mm remains pending unless explicitly configured. |
| Product/core mapping | Implemented | `S=6`, `M=8`, `L=10`, `XL=12`. Stretch Film must reuse one existing master product; no duplicates are created. |
| Tare settings API/UI | Implemented | Core Size field added to tare settings, create/update/delete/list APIs, manager/admin controls. |
| Transaction UID | Implemented | Deterministic `BS44-<sha256(raw)[:24]>`; independent of barcode. |
| Duplicate protection | Implemented | `WeighingTransaction.transaction_uid` unique, barcode guard, uid race handling, duplicate counters. |
| Inventory protection | Implemented | Partial unique index on `stock_movements(ref_type, ref_id)` for production records; retry and reprocess do not double-post. |
| Missing tare behavior | Implemented | Creates PENDING record, no tare/net/inventory; retry can fill later. |
| Negative net behavior | Implemented | Rejected as FAILED; no inventory posting. |

### 1.4 What is still pending

| Area | Pending item |
|---|---|
| Migration | `backend/migrations/2026_11_27_tare_core_size.py` is prepared only. It is not imported, not wired into startup, and not copied by `Dockerfile`. |
| Database schema | Existing DBs still need manual migration for `core_size_mm` and compound uniqueness. |
| 8 mm tare | Must remain unconfigured until supplied. No invented or borrowed tare. |
| Product master | One common existing `STRETCH FILM` item code must be confirmed/created outside this implementation. |
| Converter config | Must be changed from `115200 + RFC2217` to `9600 8-N-1`, flow control None, RFC2217 off. |
| Network | Static receiver endpoint, firewall, converter destination, and stable LAN path are not implemented. |
| Cloud Run ingress | Current Cloud Run service cannot accept raw TCP on `8234`. |
| Bridge runtime | `.env` contains bridge-style variables, but **no bridge implementation exists** in either `ERP-System` or `ai_pitch_agent`. |
| Bridge auth | No dedicated bridge service identity/token flow is implemented. |
| Bridge monitoring | ERP UI currently shows the ERP process-local receiver, not a remote bridge/device. |
| Reporting | Core Size is in forms/table but not yet in CSV export or summary/filter logic. |
| Docs/CI | Deployment docs are stale; new tests are plain scripts and not wired into CI. |

---

## 2. How the pieces currently work together

### 2.1 Machine print stream

Galaxy BS44 emits a TSPL/XPML label print job over RS232:

```text
9600 baud, 8 data bits, no parity, 1 stop bit, no flow control
```

USR-TCP232-302 converts serial bytes to TCP:

```text
TCP Client → configured destination IP:8234
```

Known sample stream characteristics:

- Fixture A: `400 + 400 + 303 = 1103` bytes.
- Commands are split mid-token across TCP chunks.
- Job end marker: `<xpml></page></xpml><xpml><end/></xpml>`.
- Parser must reassemble complete jobs before extracting fields.

### 2.2 Existing parser behavior

`tspl_parser.py`:

- Uses `TspFrameBuffer` per connection.
- `feed(chunk)` emits zero or more complete frames.
- Handles CRLF, CR, and LF.
- Decodes using `cp1252`.
- Skips quantity-0 setup pages.
- Extracts from `TEXT` and `BARCODE` commands.
- Keeps barcode payload for audit but sets `barcode=None` in the ERP payload.
- Derives core size from suffix:
  - `S → 6`
  - `M → 8`
  - `L → 10`
  - `XL → 12`
- Computes deterministic transaction UID from the full raw frame.

Important: Film Size `500` means 500 mm film width. Suffix means core size. They must not be confused.

### 2.3 Existing ERP ingestion behavior

`weighing_service.py` is the authority for:

- transaction dedupe
- two-key tare lookup
- net calculation
- ProductionRecord creation
- inventory posting
- retry/reprocess behavior
- failure preservation in the transaction inbox

Key outcomes:

- `3.270 - 7 = -3.730` → FAILED, no inventory.
- `30.680 - 4 = 26.680` → PROCESSED, inventory posted once.
- Missing 8 mm tare → PENDING, no inventory, no fallback.
- Duplicate raw frame → DUPLICATE, no second record/stock movement.

### 2.4 Current receiver limitation

The current receiver listens **inside the FastAPI process**.

That works for local testing but not for production:

- Cloud Run services accept layer-7 HTTPS traffic on the configured ingress port.
- A Cloud Run service cannot accept an unsolicited raw TCP connection on an additional container port such as `8234`.
- Adding `EXPOSE 8234` would not publish a second external endpoint.
- Cloud Run worker pools/instances can receive L4 TCP through Direct VPC ingress, but their private IPs are ephemeral and unsuitable as a fixed destination configured into a device.
- With `--max-instances=3`, an in-process receiver would be instance-local, non-deterministic, and duplicated across instances.

Therefore, a separate continuously running endpoint is required.

---

## 3. Available deployment approaches

### Approach A — Run ERP backend directly on an always-on Windows PC/laptop

```text
BS44 → converter → Windows PC running ERP backend :8234 → DB
```

Feasibility:

- Technically possible with current receiver code.
- This is essentially the temporary testing setup.

Problems:

- Depends on a personal laptop or temporary office PC.
- Violates the requirement for independent production operation.
- PC reboot, sleep, user logout, network change, or power loss breaks ingestion.
- Local `DATABASE_URL` points to local PostgreSQL, not Cloud SQL.
- Could create split-brain data if pointed at a different DB.
- ERP startup runs migrations/seeds.

Verdict: **Reject.**

---

### Approach B — Run full ERP backend on a dedicated always-on on-prem VM/mini PC

```text
BS44 → converter → on-prem ERP backend :8234 → Cloud SQL via Auth Proxy
```

Feasibility:

- Possible.
- Would satisfy “no laptop/temporary PC” if properly provisioned.

Problems:

- Two ERP backends would exist: Cloud Run and on-prem.
- Both would need identical code/config/version.
- Both running startup migrations/seeds is risky.
- More patching, auth, secret, and observability burden.
- Cloud Run would no longer be the only execution authority.
- Overcomplicated for one TCP stream.

Verdict: **Possible but not recommended.**

---

### Approach C — Cloud VM with public IP listening on TCP 8234

```text
BS44 → converter → internet → GCE VM public IP:8234 → Cloud Run ERP HTTPS → Cloud SQL
```

Feasibility:

- Technically feasible.
- Converter supports TCP Client and DNS/static destination.
- GCE can listen on arbitrary TCP ports.

Strengths:

- No office hardware.
- Always available.
- Close to Cloud SQL/Cloud Run.

Problems:

- Exposes port `8234` to the internet.
- Requires site internet for the converter; if internet is down, converter cannot connect.
- Converter buffers are tiny: roughly 2 KB serial receive / 6 KB network send, with limited “buffer before connected” behavior. This is not durable offline handling.
- Public IP and firewall management needed.
- Data can be lost during internet/VPN/cloud outages unless a local queue exists.

Verdict: **Viable fallback only if local buffering is not required; not best for stated reliability requirements.**

---

### Approach D — Cloud VPN + private GCE VM/private TCP listener

```text
BS44 → converter → site router → Cloud VPN → GCE private IP:8234 → Cloud Run ERP → Cloud SQL
```

Feasibility:

- Technically strong.
- More secure than public exposure.
- Suitable for multi-site manufacturing networks.

Problems:

- Requires VPN-capable router/firewall at the site.
- Requires VPC, routes, firewall rules, and operational networking.
- Still depends on site-to-cloud connectivity at print time.
- No local durable buffering unless an edge device exists.
- Higher cost and maintenance.

Verdict: **Good for larger plants, excessive for one weighing line.**

---

### Approach E — Cloud Run worker pool/instance with Direct VPC ingress

```text
BS44 → converter → VPN/interconnect → Cloud Run worker pool private IP:8234 → ERP API → Cloud SQL
```

Feasibility:

- Cloud Run worker pools/instances can receive L4 TCP via Direct VPC ingress.
- Services cannot.

Problems:

- Direct VPC private IPs are ephemeral.
- Not suitable for a device configured with a fixed destination IP.
- Requires additional discovery/LB/proxy design.
- Converter configuration becomes fragile after restarts/deploys.
- Still needs VPN and site connectivity.
- More operational complexity than GCE.

Verdict: **Technically possible but poor fit for a fixed converter destination.**

---

### Approach F — Converter as TCP Server, cloud service connects inbound

```text
BS44 → converter TCP Server → cloud bridge initiates connection to site
```

Feasibility:

- Converter supports TCP Server mode.

Problems:

- Requires public IP/port forwarding or VPN at the site.
- Cloud-initiated connections to on-prem devices are harder with NAT.
- Internet failure still breaks data flow.
- Changes the current converter mode.
- No durable local buffer.

Verdict: **Not recommended.**

---

### Approach G — Dedicated on-prem edge gateway/bridge with durable local queue

```text
BS44 → converter → edge gateway 192.168.0.201:8234
       → local durable spool
       → HTTPS POST to Cloud Run ERP
       → Cloud SQL
```

Feasibility:

- Strong fit.
- Uses existing parser/ingestion concepts.
- Keeps Cloud Run ERP as authority.
- Removes laptop/temporary PC dependency.
- Handles internet outages with local buffering.

Strengths:

- Converter only needs a stable LAN destination.
- Internet failure does not interrupt machine-to-edge reception.
- ERP remains the only place that calculates tare, posts inventory, and owns production data.
- Low cost.
- Scales to more machines/sites.

Problems:

- Requires one small always-on device.
- Needs monitoring, patching, and secret management.
- Bridge code does not yet exist.

Verdict: **Recommended.**

---

## 4. Technical comparison

| Approach | Feasibility | Reliability / offline | Security | Maintenance | Cost | Scalability | Verdict |
|---|---|---|---|---|---|---|---|
| Laptop/office PC ERP | High | Low | Low | High burden | Low upfront | Poor | Reject |
| Full ERP on dedicated on-prem VM | Medium | Medium | Medium | High | Medium | Medium | Not recommended |
| GCE public TCP VM | High | Low without local buffer | Medium/low | Medium | Low–medium | Medium | Fallback only |
| VPN + private GCE TCP VM | High | Medium | High | High | Medium–high | Good for sites | Overkill for one line |
| Cloud Run worker pool/instance TCP | Medium | Medium | High | High | Medium | Medium | Poor fixed-IP fit |
| Converter as TCP Server | Medium | Low | Medium | Medium | Low | Poor | Not recommended |
| **On-prem edge gateway with durable spool** | **High** | **High** | **High** | **Low–medium** | **Low** | **High** | **Recommended** |

---

## 5. Recommended architecture with justification

### Recommendation

Deploy a **small, dedicated, continuously running edge gateway** at the weighing station. It should:

1. Have a static LAN address, e.g. `192.168.0.201`.
2. Listen on TCP `8234` for the converter.
3. Receive and frame complete TSPL/XPML jobs.
4. Persist raw frames and metadata to a small durable local queue.
5. Forward raw frames to Cloud Run ERP over authenticated HTTPS.
6. Retry safely until ERP acknowledges.
7. Expose health/status for monitoring.

Cloud Run ERP remains responsible for:

- parser/business validation
- product and tare lookup
- net calculation
- ProductionRecord creation
- Main Store inventory posting
- duplicate protection
- audit/logging
- reporting

### Why this is the best fit

- The converter is TCP Client and needs a stable listener. Cloud Run service cannot be that listener.
- The machine is on the factory LAN; a local listener removes internet dependency at print time.
- Cloud SQL remains the single production DB.
- Cloud Run remains the authority for inventory.
- Internet/ERP outages become queue-backlog events rather than lost weighing records.
- The edge device is replaceable and much simpler than a second ERP deployment.
- scaling to more machines or sites can reuse the same agent pattern.

### Important refinement: thin edge vs current code

The current receiver parses and ingests in one process. For production, the better long-term split is:

**Edge device:**

- TCP server
- frame detection
- raw spool
- HTTPS forwarding
- retry
- heartbeat

**Cloud Run ERP:**

- TSPL parsing
- field extraction
- product/core mapping
- tare calculation
- inventory
- reporting

This avoids parser drift across distributed devices and keeps business logic centralized.

A pragmatic Phase 1 could package the current receiver/parser on the edge device and call `/production/machine/transactions`. That is faster but duplicates parsing at the edge. The target architecture should be the thin-edge design.

---

## 6. Hardware and software requirements

### 6.1 Edge gateway hardware

Recommended:

- Always-on mini PC or industrial gateway.
- Ethernet port.
- 2+ GB RAM.
- 16–64 GB SSD or high-endurance storage.
- Static LAN IP.
- Optional UPS for power cuts.
- Suitable for plant environment if industrial-grade.

Acceptable examples:

- Intel N100/N305 mini PC
- Raspberry Pi 4/5 with SSD, not a plain SD card
- Industrial serial device gateway if it supports custom services/containers

### 6.2 Edge software

- Linux.
- Python 3.11+.
- `systemd` service or container runtime.
- `chrony`/NTP.
- Local SQLite or file-based durable queue.
- Log rotation.
- Firewall restricting TCP `8234` to converter IP.
- TLS client for HTTPS to Cloud Run.
- Secret file with restricted permissions for ERP token.

### 6.3 Cloud software

Existing:

- Cloud Run ERP service.
- Cloud SQL PostgreSQL.
- Artifact Registry.
- Cloud Build.

Recommended additions:

- Secret Manager for bridge credential.
- Cloud Logging/Monitoring alerts.
- Optional Pub/Sub if future scale requires decoupled cloud ingestion.

### 6.4 Not required

- No second production DB.
- No local PostgreSQL on the edge device.
- No full ERP backend on the edge device.
- No laptop dependency.
- No inbound internet port forwarding to the edge device.

---

## 7. Network and communication requirements

### 7.1 LAN path

```text
Galaxy BS44 RS232
  → USR-TCP232-302 at 192.168.0.7
  → TCP Client destination 192.168.0.201:8234
  → edge gateway
```

Converter settings:

```text
Baud rate: 9600
Data bits: 8
Parity: None
Stop bits: 1
Flow control: None
RFC2217: Off
Mode: TCP Client
Destination IP: 192.168.0.201
Destination port: 8234
PackLen: 400
PackTime: 0
Short Connection: Disabled
Heartbeat: None
```

Current mismatch:

```text
115200 with RFC2217 enabled
```

must be corrected.

### 7.2 Edge firewall

Inbound:

```text
Allow TCP 8234 from 192.168.0.7/32 only
Deny other sources
```

Outbound:

```text
HTTPS 443 → Cloud Run ERP endpoint
DNS 53 → approved resolver
NTP 123 → time source
Optional: Cloud Logging endpoints
```

No inbound internet access is needed.

### 7.3 Cloud Run

Cloud Run service remains HTTPS-only:

```text
https://kalika-erp-h7zrl6txua-el.a.run.app
```

Cloud Run container port remains `8080`. Port `8234` should not be added to `Dockerfile` for Cloud Run; it would not create a raw TCP endpoint.

For stronger security later:

- restrict ingress to internal/VPN paths, or
- front the bridge endpoint with IAM/IAP,
- but UI users still need normal ERP access, so this needs careful design.

### 7.4 Important Cloud Run constraint

Official Cloud Run behavior:

- Cloud Run **services** accept L7 HTTPS requests.
- WebSocket/gRPC are HTTP-based; a raw TCP printer stream is not.
- Only Cloud Run worker pools/instances support L4 Direct VPC ingress.
- Those private IPs are ephemeral.
- Therefore the converter should not target Cloud Run directly.

---

## 8. Deployment architecture diagram

```mermaid
flowchart LR
    subgraph Site[Factory / Weighing Station]
        SCALE[Galaxy Eagle BS44<br/>RS232 9600 8-N-1]
        CONV[USR-TCP232-302<br/>192.168.0.7<br/>TCP Client]
        EDGE[Dedicated Edge Gateway<br/>192.168.0.201:8234<br/>frame + spool + retry]
        SCALE -->|RS232| CONV
        CONV -->|TCP 8234| EDGE
    end

    subgraph GCP[Google Cloud]
        RUN[Cloud Run ERP<br/>FastAPI :8080<br/>HTTPS endpoint]
        API[/production raw-frame ingest<br/>+ weighing ingestion/]
        SQL[(Cloud SQL PostgreSQL<br/>single production DB)]
        LOG[Cloud Logging / Monitoring]

        RUN --> API
        API --> SQL
        RUN --> LOG
    end

    EDGE -->|HTTPS + bridge credential| RUN
    EDGE -.->|local queue until ACK| EDGE
```

Simplified:

```text
BS44
  │ RS232
  ▼
USR-TCP232-302 (TCP Client)
  │ 192.168.0.201:8234
  ▼
Edge Gateway
  │ durable local queue
  │ HTTPS retry
  ▼
Cloud Run ERP
  │ parser → tare → record → inventory
  ▼
Cloud SQL
```

---

## 9. Data flow from machine to Cloud SQL

1. **Machine prints label**
   - BS44 emits a complete TSPL/XPML print job with TEXT and BARCODE commands.

2. **Converter forwards bytes**
   - USR-TCP232-302 sends bytes over TCP to the edge gateway.
   - Chunks may split commands mid-token.

3. **Edge receives and frames**
   - Per-connection frame buffer accumulates chunks.
   - Complete frame is detected by XPML end marker.
   - Incomplete tail is retained until more bytes arrive or timed out.

4. **Edge persists raw frame first**
   - Raw bytes, peer IP, timestamp, byte count, and hash are written to local durable queue.
   - This happens before forwarding.

5. **Edge forwards to Cloud Run**
   - HTTPS POST to an authenticated ERP endpoint.
   - Payload includes raw frame/base64, machine ID, device/site ID, source timestamp, and deterministic transaction UID.

6. **ERP parses**
   - Existing `tspl_parser.py` extracts fields.
   - Barcode remains audit-only.

7. **ERP maps product/core**
   - `STRETCH FILM - S/M/L/XL` maps to one common product master and core `6/8/10/12`.
   - No new duplicate Stretch Film product is created.

8. **ERP dedupes**
   - `transaction_uid` uniqueness checked.
   - Replay becomes DUPLICATE; no new inventory.

9. **ERP resolves tare**
   - Exact `(Film Size, Core Size)` lookup.
   - `500 + 6 = 4`
   - `500 + 10 = 7`
   - `500 + 12 = 8`
   - `500 + 8` remains unset.

10. **ERP calculates net**
    - `net = gross - tare`.
    - Negative net is FAILED.

11. **ERP creates ProductionRecord**
    - Stores size, core, gross, tare, net, production date, box number, grade, micron, sync status.

12. **ERP posts inventory once**
    - `MovementType.production_output`
    - `ref_type='production_record'`
    - Partial unique index prevents double-posting.
    - Missing tare → PENDING; no inventory.

13. **ERP acknowledges edge**
    - Success/PENDING/FAILED/DUPLICATE returned.
    - Edge marks queue item accordingly.
    - FAILED/network errors remain retryable.

14. **Monitoring**
    - ERP stores transaction inbox/errors.
    - Edge reports queue depth, last ACK, last error, last peer, and heartbeat.

---

## 10. Offline handling and recovery strategy

### 10.1 Internet outage

Because the edge gateway is local:

```text
BS44 → converter → edge gateway
```

continues working. The edge:

- accepts frames
- persists them
- fails HTTPS POST
- retries with exponential backoff
- drains queue when internet returns

This is the main reason to prefer an edge gateway over cloud-only TCP listeners.

### 10.2 Cloud Run deployment/restart

ERP may scale from zero or restart during deploy. Edge behavior:

- treat 5xx/network/timeout as retryable
- keep raw frame queued
- retry with jitter/backoff
- rely on deterministic UID for exactly-once processing

### 10.3 ERP validation failure

Examples:

- negative net
- missing product master
- duplicate box conflict
- unknown product suffix

These should be recorded as failed but not blindly retried forever. Some need operator correction. E.g. missing tare may later become retryable after tare setup.

### 10.4 Missing 8 mm tare

Behavior must be:

```text
M / 8 mm → PENDING → no tare → no net → no inventory
```

After tare is configured, `retry-sync`/reprocess can fill it using stored core and size.

Never:

- use zero tare
- use 6/10/12 mm tare
- use a legacy NULL-core row
- post inventory without net

### 10.5 Duplicate protection

Layered protection:

1. Edge hash dedupe.
2. ERP `transaction_uid` unique.
3. ERP barcode/archive checks.
4. ProductionRecord stock movement partial unique index.

### 10.6 Partial/disconnected TCP frame

- If connection drops mid-frame, edge logs `incomplete_dropped`.
- It must not post partial data.
- Operator alert should trigger if incomplete frames occur repeatedly.
- Converter’s small internal buffer cannot be relied upon for durable recovery.

### 10.7 Power failure

- Edge queue must be on disk, committed before forwarding.
- Service starts on boot.
- Optional UPS recommended.
- Raw logs retained for replay/audit.

### 10.8 Replay/recovery

Provide a controlled replay path:

- select raw frame from local spool
- resend to ERP
- ERP dedupe prevents double posting
- parser version can be updated and raw frames reprocessed if needed

---

## 11. Production deployment steps

These are recommended steps, not actions performed.

1. **Review and apply migration manually**
   - Apply `backend/migrations/2026_11_27_tare_core_size.py` to the target Cloud SQL DB.
   - Do not rely on startup.
   - Do not run it from the laptop against the wrong DB.

2. **Confirm product master**
   - Ensure exactly one common `STRETCH FILM` finished-goods product exists.
   - Record its item code/model for the mapping.

3. **Configure tare rows**
   - `500 + 6 mm = 4 kg`
   - `500 + 10 mm = 7 kg`
   - `500 + 12 mm = 8 kg`
   - Leave `500 + 8 mm` empty.

4. **Provision edge device**
   - Static IP `192.168.0.201`.
   - NTP, firewall, storage, log rotation.
   - Service user with least privilege.

5. **Create bridge credential**
   - Dedicated ERP service identity/token.
   - Store in Secret Manager or restricted file on edge.
   - Do not reuse a personal admin token.

6. **Add/enable raw-frame ingest path in ERP**
   - Authenticated endpoint accepting raw frame + metadata.
   - Reuse existing parser and `ingest_weighing_transaction()`.
   - Optionally adapt `/production/machine/transactions` instead of creating a separate endpoint.

7. **Deploy edge bridge**
   - TCP listener on `0.0.0.0:8234`.
   - Local spool.
   - HTTPS retry loop.
   - Heartbeat/status reporting.

8. **Configure converter**
   - Apply serial and TCP settings listed in section 7.
   - Confirm link/activity LEDs and TCP connection state.

9. **Update monitoring**
   - Machine Integration UI should show remote bridge status, queue depth, and last ACK.
   - Current UI receiver status is process-local and would be misleading in this architecture.

10. **Shadow test**
    - Run edge+ERP ingestion without inventory post for a short period if possible.
    - Compare expected vs actual records.

11. **Go live**
    - Enable inventory posting.
    - Monitor queue depth, duplicates, failures, and Cloud SQL records.

12. **Document**
    - Update README/deploy guide/ERP documentation.
    - Include bridge operation, ports, secrets, migration, and failure procedures.

---

## 12. End-to-end testing procedure

### 12.1 Parser tests

Already present:

- Fixture A real 1,103-byte capture split 400/400/303.
- Fixture B synthetic TSPL from real sticker values.
- One-byte-at-a-time chunks.
- incomplete and oversized frames.
- deterministic UID.
- unknown suffix safety.

Recommended additional tests:

- multiple complete frames in one TCP chunk
- cp1252 non-ASCII label text
- alternate font/rotation formats
- malformed label ordering
- TSPL2 variant if the real machine emits different commands

### 12.2 Weighing business tests

Already covered:

- Fixture B core `6`, tare `4`, net `26.680`.
- Fixture A negative net rejection.
- 8 mm no-fallback/PENDING.
- exact two-key tare lookup.
- duplicate UID/barcode.
- box conflict.
- common Stretch Film product.
- retry after missing tare.
- inventory exactly-once.

### 12.3 Edge-to-ERP integration tests

1. Send Fixture B raw stream to edge.
   - Expect one queue item.
   - Expect ERP PROCESSED.
   - Expect one ProductionRecord.
   - Expect net `26.680`.
   - Expect one stock movement.

2. Send Fixture A raw stream.
   - Expect ERP FAILED.
   - Expect net failure reason `-3.730`.
   - Expect zero stock movement.

3. Send 8 mm slip.
   - Expect PENDING.
   - Expect no tare/net/stock.
   - Configure tare in test DB.
   - Retry.
   - Expect exactly one PROCESSED and one stock movement.

4. Send same raw frame twice.
   - Expect one PROCESSED, one DUPLICATE.
   - Expect one ProductionRecord and one stock movement.

5. Split frame across weird boundaries.
   - Expect correct reconstruction.

6. Disconnect mid-frame.
   - Expect `incomplete_dropped`.
   - Expect no ProductionRecord.

7. Stop outbound HTTPS / simulate ERP outage.
   - Edge accepts and queues frames.
   - Restore connectivity.
   - Queue drains.
   - No duplicates.

8. Reboot edge.
   - Service auto-starts.
   - Queue survives.
   - No records lost.

9. Revoke/expire bridge token.
   - Edge alerts.
   - Data remains queued.
   - New token restores flow.

10. Verify Cloud SQL:
    - `weighing_transactions`
    - `production_records`
    - `stock_movements`
    - `ref_type='production_record'`
    - no duplicate `(ref_type, ref_id)`

11. Verify UI:
    - transaction inbox shows records
    - bridge status/queue visible
    - errors visible
    - manager/admin controls protected

---

## 13. Future scalability considerations

### 13.1 Multiple weighing machines

Current UID format:

```text
BS44-<hash24>
```

If multiple machines can print identical raw frames, UIDs could collide. Add device/site namespace:

```text
<site>-<machine>-<hash24>
```

The parser already accepts a machine ID concept; production should use it.

### 13.2 Multiple factories

One edge gateway per site can post to the same Cloud Run ERP. Recommended additions:

- device registry
- per-device token
- per-device queue metrics
- centralized alerting
- parser version tracking

### 13.3 Parser versioning

Store raw frames permanently for a defined retention period. If parser logic improves, raw frames can be reprocessed without needing the physical machine again.

### 13.4 Cloud-side buffering

For higher volume, insert Pub/Sub between edge and ERP:

```text
edge → Pub/Sub → Cloud Run worker/API → Cloud SQL
```

Benefits:

- cloud-side durability
- smoother deploys
- replay support

Not necessary for one machine today.

### 13.5 Reporting

If production needs core-size analytics, add Core Size to:

- CSV export
- summaries
- filters
- daily reports

Currently missing.

### 13.6 High availability

For critical lines:

- UPS on edge device
- redundant power/network
- monitored queue depth
- spare edge device image
- documented failover converter config

USR-TCP232-302 supports one configured destination, so true failover needs extra network design.

---

## 14. Risks, limitations, and unresolved dependencies

### High priority

1. **Cloud Run cannot directly receive raw TCP 8234.**
   - Current in-process receiver is not a valid production endpoint.

2. **No bridge implementation exists.**
   - Root `.env` has `DEVICE_MODE`, `DEVICE_HOST`, `DEVICE_PORT`, `ERP_BASE_URL`, `ERP_TOKEN`, `QUEUE_DB_PATH`, `DRY_RUN`, but no source code reads them in either repository.

3. **Migration not applied or wired.**
   - Existing Cloud SQL DB needs manual additive migration before `core_size_mm` and compound uniqueness exist.

4. **8 mm tare unresolved.**
   - Must stay PENDING. No tare borrowing.

5. **Common Stretch Film master unresolved.**
   - Ingestion fails clearly if it is absent.

6. **Converter misconfigured.**
   - Must move from `115200`/RFC2217 to `9600 8-N-1`, no flow control, RFC2217 off.

7. **No fixed receiver host yet.**
   - Laptop is `10.15.116.167`; converter targets `192.168.0.201`.
   - A dedicated device must own that IP or the converter target must be deliberately changed.

8. **TCP receiver has no authentication/allowlist.**
   - Any network client reaching `8234` can submit frames.
   - Edge firewall must restrict to converter IP.

### Medium priority

9. **UI status mismatch.**
   - Current UI shows ERP process-local receiver, not remote edge gateway.

10. **Cloud Run instance-local state.**
    - Receiver counters/status are in memory.
    - With multiple Cloud Run instances, status/control would be nondeterministic.

11. **Core Size reporting gap.**
    - CSV and summaries still film-size-oriented.

12. **PATCH null-core limitation.**
    - Explicit null core cannot currently clear an existing core to legacy NULL.

13. **Docs stale.**
    - README and deployment docs do not describe this integration.

14. **Tests not CI-wired.**
    - Tests are plain scripts.

### Lower priority / future

15. Multi-machine UID collision unless device ID is included.
16. Converter buffer is small; not a durable store-and-forward mechanism.
17. Need decision on public Cloud Run ERP endpoint vs internal/IAM-protected bridge endpoint.
18. Need parser hardening for TSPL2 variants if the machine firmware changes.

---

# Final recommendation

Use a **dedicated always-on edge gateway** at the factory LAN as the TCP endpoint for the USR-TCP232-302. It should be thin, durable, and replaceable: receive TCP, frame TSPL jobs, spool raw frames locally, and forward to Cloud Run ERP over authenticated HTTPS with retry.

Keep Cloud Run ERP and Cloud SQL as the **only authority** for parsing, tare logic, ProductionRecord creation, inventory posting, dedupe, and reporting.

Do **not** depend on a personal laptop, temporary Windows PC, or a direct Cloud Run raw TCP listener.

This architecture best satisfies:

- independent production operation
- internet failure handling
- reliable retry/recovery
- exactly-once inventory
- Cloud SQL as single database
- Cloud Run as business authority
- future multi-machine scalability

No implementation or infrastructure changes were made during this analysis.
