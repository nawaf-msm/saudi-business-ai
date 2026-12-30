# Phase 10 — local completion before cloud upload

Status: everything safely doable locally is implemented and tested.
Nothing was published, no production database was touched, no real
payment was taken, no price was invented, and Groq/fallback code
(`ai_service.py`) was not changed in this stage.

## Customer accounts and tracking (new)
- Separate `customers` table (name, unique email, Saudi phone,
  pbkdf2 password hash, active flag, timestamps). Company users stay
  in `users`; a customer can never hold a company/admin role and
  company registration cannot create a customer or an admin.
- `leads.customer_id` (nullable, additive migration, indexed) links a
  request to the signed-in customer who submitted it. Anonymous
  requests remain allowed and unlinked.
- Pages: `/customer/register`, `/customer/login`,
  `/customer/requests` in Arabic (default, RTL), English, Simplified
  Chinese. API: `GET /api/customer/requests` returns only the session
  customer's requests with aggregate assignment progress
  (assigned/accepted/completed counts) and **no company names or ids**.
- Generic registration/login errors, rate limits, timing-safe dummy
  hash on unknown email, duplicate email across customers/company
  users rejected indistinguishably.
- Customer session has no `company_id`; company and admin guards
  reject it (403), and the company lead list returns empty for it.

## Private consultation UI (new)
- `/consultation` in ar/en/zh (Arabic RTL), wired to
  `POST /api/consultation`. Explicit copy: free, private, not stored,
  not shared with any company, never becomes a service request;
  converting requires a separate request plus explicit consent.
- Answer shows analysis source; labelled fallback is disclosed when
  the model is unavailable. Output is inserted with `textContent`
  (no HTML injection from model text).

## Policies
`/privacy`, `/terms`, `/contact` in ar/en/zh cover: free customers,
companies pay platform subscription only, no customer money held for
companies, no commission at this stage, explicit recorded consent
(max three companies; directed complaint only the named company),
private consultation, Groq analysis disclosure, hosting/database
providers, deletion/correction/consent-withdrawal contact route,
AI-assistive disclosure with labelled fallback, cancellation/refund
by approved terms and management review, platform as technical
intermediary. **No PDPL, ZATCA, licence or official-compliance claim
is made.** Saudi legal/accounting review is still required before
public launch (see blockers).

## Environment variables (names only, never values)
Core: `APP_ENV`, `APP_BASE_URL`, `DATABASE_URL` (Neon, secret),
`DATABASE_PATH` (local only), `ADMIN_EMAIL`, `ADMIN_PASSWORD`
(secret), `SESSION_SECRET` (secret, required in production for
stable multi-instance sessions), `TRUST_PROXY` (only behind a proxy
that overwrites X-Forwarded-For; auto-detected on Vercel).
AI: `AI_PROVIDER`, `OLLAMA_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT`,
`AI_ALLOW_LOCALHOST_IN_PRODUCTION`, `EXTERNAL_AI_ENABLED`,
`EXTERNAL_AI_ALLOW_CUSTOMER_DATA`, `EXTERNAL_AI_URL`,
`EXTERNAL_AI_MODEL`, `EXTERNAL_AI_API_KEY` (secret),
`EXTERNAL_AI_TIMEOUT`, `EXTERNAL_AI_DAILY_LIMIT`.
Payments: `MOYASAR_ENV`, `MOYASAR_TEST_PUBLISHABLE_KEY`,
`MOYASAR_TEST_SECRET_KEY` (secret), `MOYASAR_LIVE_PUBLISHABLE_KEY`,
`MOYASAR_LIVE_SECRET_KEY` (secret), `MOYASAR_WEBHOOK_SECRET`
(secret), `MOYASAR_ENABLED_METHODS` (only methods actually enabled
on the merchant account).
Scopes: Development = local Ollama/SQLite, no live keys.
Preview = Neon test branch + Groq + Moyasar **test** keys only.
Production = Neon production + Groq + Moyasar live keys only after
explicit approval. Test keys never in Production; live keys are
refused locally by the payment layer.

## Migrations (additive, idempotent, repeatable)
Schema is created/migrated at startup by `init_db()` ->
`tenancy.init_tenancy()` + `payments.init_payments()`:
`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS` on
Postgres / column-check on SQLite, `ON CONFLICT DO NOTHING` seeds,
additive indexes. No drops, no rewrites of financial/audit history.
New in this stage: `customers` table, `leads.customer_id`,
`idx_leads_customer`.
Cloud order (after approval): (1) Neon test branch from production,
(2) deploy Preview against the test branch, (3) verify health, row
counts, login, request, consultation, routing, dashboards,
(4) restore drill on the test branch, (5) only then production
deploy; migrations run additively at first startup. Success on the
test branch does not guarantee production: re-verify health and
counts immediately after production deploy.

## Backup, restore, rollback
- Backup: Neon point-in-time restore / branch snapshot before every
  production deploy, plus a scheduled logical export kept outside
  the repo. Local `leads.db` and `*.bak*` are git-ignored and must
  never be uploaded.
- Restore: restore into an isolated Neon branch first, point a
  Preview deployment at it, run health + counts + login + one
  fictional request, then decide. Never restore over production
  without explicit approval.
- Rollback: redeploy the previous Vercel deployment. Additive
  schema stays backward compatible, so old code runs on new schema;
  never delete tables/columns or financial/audit records to roll
  back.

## Monitoring and incident response
Watch: `GET /api/health` (503 when DB unavailable), Vercel function
logs/errors, Groq `fallback_reason` rate and daily-cap hits,
Moyasar webhook failures/rejections, `past_due` and expiring
subscriptions, repeated login failures, 429 rate-limit spikes.
Rate limiting is per-instance in-memory (best effort on serverless);
move to a shared store if abuse appears. Incident: revoke/rotate
the exposed secret first, disable the affected plan/company, keep
audit and payment history intact, notify affected users, and record
the incident and decision. No passwords, keys, card data or webhook
secrets are logged.

## Domain and identity (prepared, not bought)
Candidates to check availability for before any purchase:
`saudibusinessai.sa`, `saudibusiness.ai`, `saudi-business-ai.com`.
Availability was **not** checked or bought locally. After approval:
register domain, add to Vercel, DNS + HTTPS, redirect www to apex
(or the reverse, one canonical host), set `APP_BASE_URL`, update
Moyasar success/back/webhook URLs and any email links, create a
professional support mailbox, keep name/logo/favicon consistent
(Saudi Business AI, navy/emerald). Current live URL stays
https://nawaf-saudi-business-ai.vercel.app until then.

## Future mobile API (no Flutter in Phase 10)
The future iOS/Android app must reuse this backend and database:
versioned JSON API over the existing routes, token auth designed
separately from web cookies (short-lived access + refresh, revocable),
same server-side tenant isolation, consent, routing, subscription
and payment rules; uploads, notifications, request tracking and
subscription management as API resources. No business logic is
duplicated in the app. Current cookie sessions are web-only and are
not the mobile auth design.

## Plans (unapproved, not sellable)
| Plan | Monthly | Annual | Requests | Users | Cities/Specialties | Features |
|---|---|---|---|---|---|---|
| Starter | — | — | — | — | — | — |
| Business | — | — | — | — | — | — |
| Enterprise | — | — | — | — | — | — |
Prices/limits stay blank and plans inactive until Nawaf approves
commercial values. Invoices are not claimed ZATCA-compliant.

## Still needs Nawaf / accounts / approval
Plan prices and limits; Moyasar Sandbox account, test keys, test
plans, merchant method activation and written mada-renewal
confirmation; tax/seller settings; Neon test branch and production
migration approval; Vercel Preview/Production approval; domain
purchase and DNS; Saudi legal/accounting review; public-launch
approval. Launch blockers until then: unapproved plans, no real
Moyasar Sandbox proof, no cloud migration test, production
`SESSION_SECRET` must be set, legal review incomplete.
