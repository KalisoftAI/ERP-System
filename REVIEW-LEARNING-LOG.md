# Human Review & Continuous Learning Log

> Branch: `docs/gcp-hardware-usb-roadmap` (local pre-deploy work)
>
> Rule: every increment moves `DRAFT → IN_REVIEW → APPROVED` with a named human
> reviewer and a date. No increment is pushed or deployed while `DRAFT` or
> `IN_REVIEW`. This is the review gate for the hardware/barcode pipeline.

---

## 1. Increment register

| # | Increment | Evidence | Status | Reviewer | Approved on |
|---|-----------|----------|--------|----------|-------------|
| 1 | Consolidated hardware/USB/API/GCP roadmap doc | `HARDWARE-USB-GCP-MIGRATION-ROADMAP.md` | APPROVED (human, prior push) | — | 2026-12-09 |
| 2 | Port hardware API + bridge + UI from `feat/hardware-rs232-api` | 4 cherry-picks on this branch | IN_REVIEW | — | — |
| 3 | Security HIGH fixes (JWT via Secret Manager, SPA path guard, prod JWT guard) | `deploy.sh`, `backend/app/main.py` | IN_REVIEW | — | — |
| 4 | Barcode/transaction detail fields in API + bridge JSON logs | `backend/app/logging_setup.py`, `backend/app/routers/production_records.py` | IN_REVIEW | — | — |
| 5 | Local pre-deploy check (no GCP credentials) | `backend/scripts/predeploy_check.py` | IN_REVIEW | — | — |
| 6 | USB barcode device identification + regex frame spec | Local USB scan; `bridge/.env.example` | DRAFT — blocked on physical device | — | — |
| 7 | Staging UAT + production cutover | Roadmap phases 5–6 | DRAFT — not started | — | — |

---

## 2. Checkpoints (run in order, record result here)

| Checkpoint | Command | Result | Reviewed by |
|------------|---------|--------|-------------|
| CP-1 Whitespace / links | `git diff --check` + markdown link scan | pass | — |
| CP-2 Frontend lint | `npm run lint --prefix frontend` | pass (pre-existing warnings only) | — |
| CP-3 Pipeline tests | `python -m pytest tests/test_production_records.py -q` (from `backend/`) | pass — 16 passed | — |
| CP-4 Local pre-deploy | `python backend/scripts/predeploy_check.py` | pass — 4 checks, `PREDEPLOY_OK` | — |
| CP-5 Security diff review | `git diff master..HEAD -- deploy.sh backend/app/main.py` | pending | — |
| CP-6 Human sign-off | Reviewer initials + date in this file | pending | — |

---

## 3. Continuous learning log

| Date | Observation | Decision / change | Next check |
|------|-------------|-------------------|------------|
| 2026-12-09 | USB scan shows FTDI COM3 and CH340 COM4, both `Status = Unknown` | Prefer FTDI; keep CH340 as fallback; verify with loopback before live use | CP-6 + physical loopback |
| 2026-12-09 | USB HID input devices present; no confirmed keyboard-wedge barcode scanner | Treat USB barcode scanner as **unconfirmed**; keep serial-frame barcode path as authoritative | Confirm scanner model/PID |
| 2026-12-09 | Hardware code existed only on `feat/hardware-rs232-api`, not deployed `master` | Cherry-pick 4 commits into docs branch; no direct deploy of master | CP-5 |
| 2026-12-09 | `GCS_UPLOAD_ENABLED=false` in `bridge/.env.example`; API upload defaults true but was never deployed | Document both GCS paths; verify object naming locally, enable only in staging/prod with `objectAdmin` | CP-4 |
| 2026-12-09 | `frontend` lint reports only pre-existing warnings | Do not fix unrelated code in this increment; record as follow-up | CP-2 |
| 2026-12-10 | Pre-deploy check exposed GCS prefix slashes being sanitized to `_` (docs and code disagreed) | Preserve each prefix segment in both uploaders (`bridge/logging_setup.py`, `backend/app/logging_setup.py`) | CP-4 passed with `Kalika_inventory/Logs/weighing/...` path |

---

## 4. Human approval gate

Before promoting this branch:

- [ ] Reviewer initials + date entered for increments 2–5.
- [ ] CP-3 and CP-4 pass on the reviewer's machine.
- [ ] Physical barcode device identified (VID/PID + whether HID wedge or serial).
- [ ] Real frame sample captured; `FRAME_REGEX` / `FIELD_MAP` approved (stay `PARSER_MODE=raw` until then).
- [ ] `DRY_RUN=true` confirmed for first live shift.
- [ ] Both security HIGH findings independently verified closed.
- [ ] Only then push and open a PR; never deploy directly from this branch.

No push is performed after this increment — the branch awaits human review.
