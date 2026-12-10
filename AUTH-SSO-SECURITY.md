# Authentication, SSO & Security Layers — Kalika ERP

Branch: `feat/hardware-discovery-hy4flash` (local pre-deploy work; no push/deploy).
Provider decision: **Google OIDC**, password login retained as fallback, **pre-provisioned
ERP users only**, and all documented HIGH/MEDIUM security fixes included.

---

## 1. Sign-in options and API surface

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| `POST` | `/auth/login` | public | Username + password fallback; lockout and audit on every attempt |
| `GET` | `/auth/sso/url` | public | Returns Google authorize URL + short-lived signed state |
| `POST` | `/auth/sso/callback` | public | Exchanges code, verifies ID token, signs in a **pre-provisioned** user |
| `POST` | `/auth/logout` | Bearer JWT | Audit-only; client discards stateless token |
| `GET` | `/auth/me` | Bearer JWT | Current user profile incl. `auth_provider`, `last_login_at`, `sso_subject` |
| `POST` | `/auth/change-password` | Bearer JWT | Enforces length ≥ 10 plus letter + digit |

SSO flow:

```
Browser              ERP API                     Google
   | GET /auth/sso/url  |                           |
   |------------------->| signed state (10 min)    |
   |<-------------------| authorize URL             |
   | redirect ----------|-------------------------->|
   |<----------------- redirect ?code&state --------|
   | POST /auth/sso/callback {code,state}           |
   |------------------->| verify state             |
   |                    | exchange code (secret)    |
   |                    |-------------------------->|
   |                    | verify ID token (aud/iss) |
   |                    | lookup user by email      |
   |<-------------------| ERP JWT + user            |
```

Security properties: the client secret never leaves the server; state is JWT-signed with
`JWT_SECRET`, carries the redirect URI and expires in 10 minutes; the ID token is verified
against the configured `GOOGLE_CLIENT_ID` and issuer, and `email_verified` is required.

---

## 2. User storage details

`users` table (new columns added idempotently in `backend/app/main.py:_COLUMN_MIGRATIONS`):

| Column | Type | Purpose |
|--------|------|---------|
| `failed_login_count` | INTEGER | Consecutive failed password attempts |
| `locked_until` | TIMESTAMP | Temporary lock after `LOGIN_MAX_FAILURES` (default 5) for `LOGIN_LOCKOUT_MINUTES` (default 15) |
| `last_login_at` | TIMESTAMP | Last successful login (password or SSO) |
| `last_login_ip` | VARCHAR(64) | Client IP from `X-Forwarded-For` or socket, audit only |
| `auth_provider` | VARCHAR(20) | `password` or `google` — last method used |
| `sso_subject` | VARCHAR(255), indexed | Google `sub` claim stored on first SSO login |
| `password_changed_at` | TIMESTAMP | Last password change |

Mapping rule: a Google account may sign in only when an **active user with the same email
already exists**. No user is auto-created and role assignment stays admin-controlled.
`auth_provider`, `sso_subject` and login timestamps are exposed through `UserOut` and the
`/auth/me` endpoint; password hashes, tokens and client secrets are never returned or logged.

Audit events: `LOGIN`, `SSO_LOGIN`, `LOGOUT`, `CHANGE_PASSWORD` via `write_audit`.

---

## 3. Layer-wise security checks

| Layer | Control implemented | Evidence |
|-------|---------------------|----------|
| Identity | Google OIDC, signed state, audience/issuer/email-verified checks; pre-provisioned users only | `backend/app/services/oauth_service.py`, `backend/app/routers/auth.py` |
| Credential | bcrypt password fallback; ≥10 chars + letter/digit on change/create; lockout after 5 failures | `auth.py`, `schemas.py`, `test_auth_security.py` |
| Token | JWT via Secret Manager (deploy), startup guard rejects default secret outside DEBUG; inactivity + absolute expiry in frontend session | `deploy.sh`, `backend/app/main.py`, `frontend/src/lib/session.js` |
| API | Bearer auth on all routers, role gates; explicit CORS methods/headers; localhost only in DEBUG | `backend/app/main.py` |
| Exposure | `/docs`, `/redoc`, `/openapi.json` disabled unless `DEBUG=true` | `FastAPI(...)` in `backend/app/main.py` |
| Payload | Request size guard rejects `Content-Length > UPLOAD_MAX_BYTES` (10 MB) before file reads | `upload_size_guard` middleware |
| Data | ORM queries only; no secrets in logs; GCS JSONL logs with request id/user id/role | `backend/app/logging_setup.py` |
| Supply chain | Pinned deps + explicit `google-auth`; Artifact Registry image build | `backend/requirements.txt`, `cloudbuild.yaml` |
| Perimeter (recommended) | Cloud Armor rate limiting / IAP in front of Cloud Run; private Cloud SQL; least-privilege SA | `SECURITY-REVIEW.md`, `deploy.sh` |

---

## 4. GCP environment wiring

Configuration (all via Cloud Run env / Secret Manager, set in `deploy.sh`):

| Variable | Source | Notes |
|----------|--------|-------|
| `SSO_ENABLED` | env (`True`/`False`) | Empty client id/redirect URI with `True` aborts deploy |
| `GOOGLE_CLIENT_ID` | env | OAuth client ID, also the ID-token audience |
| `GOOGLE_REDIRECT_URI` | env | Must equal `https://<service-url>/auth/callback` |
| `GOOGLE_OIDC_ISSUER` | env | Default `https://accounts.google.com` |
| `GOOGLE_CLIENT_SECRET` | Secret Manager `kalika-google-client-secret` | Injected with `--set-secrets`, never in env/stdout |
| `JWT_SECRET` | Secret Manager `kalika-jwt-secret` | Already injected via `--set-secrets` |
| `CORS_ORIGINS` | env | Production frontend origin(s); no localhost by default |

Google Cloud console prerequisites: create OAuth client (Web application), add the callback
URI above, grant the Cloud Run service account `roles/secretmanager.secretAccessor` for the
SSO and JWT secrets, `roles/cloudsql.client`, and `roles/storage.objectAdmin` for
`gs://kalisoftai-datahub`. Pre-provision each allowed ERP user's `users.email` to match
their Google Workspace email for that domain.

---

## 5. Tests and results (local, credential-free)

- Backend: **33 passed** — password login/lockout, SSO URL disabled, unknown-email rejection,
  inactive-user rejection, pre-provisioned mapping, both requested Google emails mapped in a
  **test** DB with no duplicate users and unchanged password hashes/roles/IDs, password policy,
  10 MB upload guard, hardware discovery/API and production-record regressions.
- Frontend: **6 passed** — SSO button/route/context wiring, no client secret in UI, session/role
  gate, password fallback, machine-bridge raw HEX/COM/scanner diagnostics.
- Production user check: **blocked** — `DATABASE_URL` is not set locally, so
  `kalikaenterprises@gmail.com` and `sales.kalikaenterprises@gmail.com` were **not** verified
  against the deployed users table. Administrator must confirm both records are active with
  matching emails before `SSO_ENABLED=True`; no user was created or modified.
- Not covered locally: real Google token exchange, Cloud Run/IAM behaviour and GCS upload/read-back
  (ADC `RefreshError: Reauthentication is needed`). These are **pending**, not claimed as passed.

Commands:

```powershell
python -m pytest tests/test_auth_security.py tests/test_hardware_discovery.py tests/test_hardware_api.py tests/test_production_records.py -q
node --test tests/diagnostics.test.mjs tests/auth.test.mjs
```

---

## 6. Remaining blockers / approvals

- Configure the Google OAuth client and Secret Manager secret before enabling `SSO_ENABLED`.
- Confirm the deployed Cloud Run URL so `GOOGLE_REDIRECT_URI` matches exactly.
- Provide a named human reviewer before any push, PR, merge or deployment.
- No production data or GCP mutation was performed by this change.
