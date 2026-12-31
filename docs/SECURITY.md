# Saudi Business AI — Security Overview

> Describes controls present in the code as audited on 2026-12-31.
> This is **not** a compliance claim (PDPL/ZATCA/legal review are open
> pre-commercial items — see `PRECOMMERCIAL-FREEZE-REVIEW.md`).

## Authentication & sessions
- Three identities: platform admin (env-configured), company users and
  customers (database accounts). Passwords for DB accounts are hashed
  with PBKDF2-HMAC-SHA256 (200,000 iterations, per-password salt) and
  verified with constant-time comparison (`tenancy.py`).
- Sessions are stateless HMAC-SHA256-signed tokens in an `HttpOnly`,
  `SameSite=Lax` cookie, `Secure` in production/HTTPS, 12-hour TTL.
  `SESSION_SECRET` should be set in production for stable signing.
- Login attempts are rate-limited (5 failures / 5 min per IP);
  registration, intake, consultation, checkout and tool endpoints have
  per-IP/per-company limits (see [API.md](API.md)). Limits are
  in-memory/best-effort on serverless.
- Developer API keys: generated with `secrets`, shown once, stored only
  as SHA-256 hash + prefix, scoped (`read:summary` only today),
  expirable (default 90 days) and revocable; owner-scoped.

## Authorisation & tenant isolation
- Company users see only leads assigned to their company; tool records
  (automation rules, documents, API keys, BI) are owner-scoped
  (`owner_type`/`owner_id`); platform admin sees platform-wide data.
- New companies start `pending` and receive no routed requests until
  admin approval plus a valid subscription/trial; plan limits
  (requests/users/cities/specialties) are enforced server-side.
- Distribution requires recorded customer consent (text/version/time),
  matches specialty + city, max 3 companies; directed complaints go
  only to the named company; private consultations are never
  distributed or auto-converted into service requests.
- Admin actions are written to `admin_audit_log`; assignment changes to
  `assignment_events`.

## Web protections
- Security headers on every response: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, CSP `frame-ancestors 'none'; base-uri 'self'`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy` (camera/mic/
  geolocation off), HSTS in production/HTTPS, `Cache-Control: no-store`
  on authenticated/API surfaces.
- CSRF defence-in-depth: cross-site cookie-authenticated writes are
  rejected via `Origin`/`Sec-Fetch-Site` checks (webhook exempt — it
  authenticates by secret token instead).
- Public intake has a honeypot field, strict Pydantic length limits and
  rate limits. Client IP for rate limiting trusts proxy headers only
  behind a trusted proxy/Vercel detection, to avoid `X-Forwarded-For`
  spoofing.
- Visitor counting stores path + timestamp only (no IP/personal data)
  and is shown only in the authenticated admin dashboard.

## AI & data-flow controls
- Customer text leaves the platform only when every external-AI gate is
  explicitly enabled (`AI_PROVIDER=external`,
  `EXTERNAL_AI_ENABLED=true`, `EXTERNAL_AI_ALLOW_CUSTOMER_DATA=true`);
  otherwise analysis is local (Ollama in development) or the labelled
  keyword fallback (`source="fallback_keyword"`, `is_ai=false`).
- A daily cap (default 90) bounds external analyses; past it, requests
  still save with labelled fallback. Provider errors are sanitised
  (bearer tokens redacted) and never echo secrets.
- No automatic customer messaging: replies are drafts requiring human
  approval. Unreliable assistant answers become private internal
  follow-ups, never distributed to companies.
- Disclosure: request text may be processed by Groq and hosted on
  Vercel/Neon outside Saudi Arabia; this is stated in the site privacy
  text and is a legal-review item for cross-border assessment.

## Payments security (implemented, not live)
- **Moyasar is not live:** no merchant account or keys are configured;
  Sandbox registration/proof is pending. Checkout fails closed without
  configured keys and mapped plan IDs.
- Live keys are refused outside the production app and inside sandbox
  mode; the fake provider is gated to non-production only.
- Subscription activation requires verified collection: webhook secret
  token (constant-time compare) plus server-side re-fetch from the
  provider — never browser return alone. Webhook payloads are stored
  as hashes with idempotency records (`webhook_events`); refunds are
  admin-reviewed, capped at the collected remainder, never duplicated,
  and records are append-only.

## Secrets & repository hygiene
- Secrets live only in Vercel environment variables / local `.env`
  (git-ignored). `.gitignore` blocks `.env*` (except `.env.example`),
  `*.key`, `*.pem`, credential JSON, local databases, backups and
  uploads. `.env.example` contains names/placeholders only.
- Escalation e-mail is **not activated**: SMTP sender verification is
  pending, `SMTP_*` is unset in production, and the code reports
  `not_configured` instead of claiming delivery.

## Known gaps / pre-commercial blockers
- Full Git-history secret scan not yet completed; production
  `SESSION_SECRET` presence to confirm; Neon backup/restore drill not
  yet performed.
- No commercial registration yet; VAT treatment, ZATCA invoicing, PDPL
  cross-border assessment, retention schedule and contract review are
  outstanding. Do not market the platform as commercially launched.
- In-memory rate limits/counters are best-effort across serverless
  instances; a shared store is a future hardening step.

## Reporting
Security or privacy concerns: contact the founder via the site contact
page / admin e-mail listed in `POLICIES.md`. Please do not include
secrets or customer data in reports.
