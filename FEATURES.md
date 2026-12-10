# FEATURES — Hardware Discovery & ERP Integration

Branch: `feat/hardware-discovery-hy4flash`. Status legend: **implemented**, **tested**, **pending**.

## Implemented
- **implemented** Hardware discovery evidence: USB inventory, HID keyboards, COM port status, drivers, registry settings → `HARDWARE-DISCOVERY.md`, `hardware-discovery.json`, `hardware-evidence.txt`.
- **implemented** Honest scan sample log (no fabricated readings) → `hardware-scan-samples.txt`, `hardware-scan-results.txt`.
- **implemented** Hardware status plumbing: COM port and scanner interface reported by bridge → API config → `/machine-bridge` UI.
- **implemented (earlier, ported on this branch)** Machine API (`/production/machine/*`), dedupe/tare/net pipeline, durable DB records, inventory posting, operator UI `/machine-bridge`, JSONL + GCS log uploaders.
- **implemented (earlier)** Security hardening: JWT via Secret Manager in `deploy.sh`, production default-JWT guard and SPA path-traversal guard in `backend/app/main.py`.
- **implemented** `bridge/hardware_discovery.py` — parses/classifies PnP output; no fabricated settings.
- **implemented** `bridge/frame_diagnostics.py` — raw HEX/ASCII/delimiter/frame-length records labelled by source.
- **implemented** `bridge/capture_serial.ps1` — Windows COM capture with retry/backoff, partial-frame and invalid-frame events; labels records `source=hardware`.
- **implemented** Barcode-to-product mapping via existing `products.barcode` column; no new product created when a mapped barcode is supplied.
- **implemented** Frontend raw-HEX display in current reading and scan-history table (`frontend/src/pages/MachineBridge.jsx`).
- **implemented** Google OIDC/SSO: signed state, server-side code exchange, ID-token audience/issuer/email-verified checks, pre-provisioned user mapping, `/auth/sso/url` and `/auth/sso/callback`.
- **implemented** User security columns (failed logins, lockout, last login IP/time, provider, SSO subject, password-changed time) with idempotent migrations.
- **implemented** Security layers: login lockout, password policy, prod docs disabled, explicit CORS, 10 MB upload guard, JWT startup guard, Secret Manager wiring for Google/JWT/DB/mail secrets.

## Tested (with evidence)
- **tested** USB/PnP enumeration and driver status: FTDI COM3 + CH340 COM4 present but stale (problem 45); only COM1 openable.
- **tested** Serial read probe: COM3/COM4 both failed to open, 0 bytes captured (no real scan evidence).
- **tested** ADC availability for project `gen-lang-client-0132243782` (no upload performed yet).
- **tested (earlier)** 16 pipeline unit tests pass against a temporary SQLite DB (`backend/tests/test_production_records.py`).
- **tested (earlier)** Local predeploy check passes 4 checks (`backend/scripts/predeploy_check.py`).
- **tested** 33 backend tests pass: hardware discovery/classification, simulated frame diagnostics, barcode mapping, API auth denial, payload validation, machine API, SSO/lockout/password policy, both requested Google emails mapped in a **test** DB without duplicates or hash/role changes, inactive/unknown email rejection, inventory dedupe regressions.
- **tested** 6 frontend tests pass: diagnostics, raw HEX/COM/scanner display, Google SSO wiring, session/role gate, password fallback.
- **blocked** GCS upload/read-back: ADC for `gen-lang-client-0132243782` resolves but both list and upload fail with `RefreshError: Reauthentication is needed`. No object was uploaded or read; no success claimed.
- **blocked** Production user verification: `DATABASE_URL` is not configured locally, so `kalikaenterprises@gmail.com` and `sales.kalikaenterprises@gmail.com` could not be checked against the production users table. Both were verified only in a temporary test DB; admin approval required before enabling SSO.
- **blocked** USR gateway TCP port: host unreachable (TTL expired), no ARP entry, no local 192.168.* adapter, all probed ports closed; no port assumed.
- **tested** Auth/security: 31 backend tests and 5 frontend tests pass (lockout, SSO mapping/rejection, password policy, upload guard, SSO UI wiring).
- **pending** Real Google token exchange and Cloud Run/IAM verification (needs configured GCP OAuth client and secrets). Documentation: `AUTH-SSO-SECURITY.md`.

## Pending / blocked
- **pending** Identify real barcode scanner interface and VID/PID (HID wedge vs serial).
- **pending** Confirm active baud/parity/stop bits from a live device or manufacturer spec.
- **pending** Capture real HEX/ASCII scan samples, suffixes, delimiters, partial frames and reconnect recovery.
- **pending** Approve `FRAME_REGEX` / `FIELD_MAP` from real frames; keep `PARSER_MODE=raw`, `DRY_RUN=true`.
- **pending** Re-authenticate ADC (`gcloud auth application-default login`) then upload/read-back to `gs://kalisoftai-datahub/Kalika_inventory/Logs/hardware-discovery-test/2026/12/10/` and verify byte equality.
- **pending** Human review before any push, merge or deployment.

## Strict status
No push, merge, deployment, production data mutation or simulated-as-real claim was made.
