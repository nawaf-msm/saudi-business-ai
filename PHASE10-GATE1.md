# Phase 10 — Gate 1 local audit (no cloud changes)

Status: local audit/fixes complete; stopped at Gate 1. Nothing was
published, no Neon/Vercel/GitHub change, no keys, no real payment.

## Scope actually inspected
Code structure/dependencies, all routes, schema/tables/relations/indexes,
auth/roles/tenant isolation, leads/complaints/consultations/consent,
Groq+labelled fallback, routing, company/admin dashboards,
subscriptions/invoices/Moyasar simulator/webhooks/refunds/audit, and
ar/en/zh UI pages. Local DB: 24 tables; commercial plans inactive with
blank prices/limits.

## Fixes made locally
1. Session signing: with neither SESSION_SECRET nor ADMIN_PASSWORD the
   old fallback was a known constant, allowing a forged platform_admin
   token. Now an unguessable per-process secret is used; production must
   set SESSION_SECRET for stable multi-instance sessions. Token role and
   id types are validated; non-admin tokens require a company id.
2. CSRF defense in depth: cookie-authenticated cross-site writes are
   rejected (Origin/Sec-Fetch-Site); Moyasar webhook exempt because it is
   secret-token authenticated and carries no session cookie.
3. X-Forwarded-For is trusted only on Vercel or TRUST_PROXY=true, so
   rate limits cannot be evaded by header spoofing locally.
4. Security headers: nosniff, frame denial, referrer policy, CSP
   frame/base, Permissions-Policy, HSTS in production/HTTPS, no-store
   on private surfaces.
5. SQLite foreign_keys=ON; additive indexes for leads, assignments,
   users, companies, invoices, transactions, audit log.
6. Public /privacy, /terms, /contact in ar/en/zh (Arabic default, RTL),
   homepage footer links, /robots.txt, /sitemap.xml.
7. Direct private consultation POST /api/consultation: analyzed and
   answered only, stored=false, shared_with_companies=false, no lead or
   company request created; source/is_ai/fallback reason disclosed.

## Secrets scan
Project files scanned for live/test key patterns and private keys. Hits
were redaction regexes, key-prefix checks, and test fixtures only; no
real secret value found or printed. .gitignore covers .env, databases,
backups, keys. GitHub history was NOT inspected in this gate (no cloud).

## Classification
- Complete & tested locally: tenant isolation, consent/routing rules,
  directed complaints, private consultation, subscription eligibility
  incl. past_due, webhook idempotency/forgery rejection in simulator,
  invoices/refunds in simulator, audit log, three languages, policy
  pages, security fixes above.
- Partial: customer accounts/tracking (requests are anonymous; no
  customer login), direct consultation UI wiring (API ready), rate
  limiting is per-instance in-memory, PDF CJK subset coverage, startup
  uses deprecated on_event, no file-upload feature exists to audit.
- Needs Nawaf approval: Gate 2 Neon plan, Gate 3 production/domain,
  Gate 4 live payment keys, Gate 5 public launch, plan prices/limits.
- Needs account/data: Moyasar Sandbox keys/plans, merchant method
  activation incl. mada renewal confirmation, tax/seller settings.
- Incomplete: Moyasar Sandbox real test, cloud Preview/Neon test,
  Groq cloud re-test in Preview, backup restore drill on cloud test DB,
  legal/accounting review, domain purchase/DNS.
- Launch blockers: unapproved plans/prices, no Moyasar Sandbox proof,
  no cloud migration test, SESSION_SECRET must be set in production,
  legal/compliance review not done. No ZATCA/PDPL compliance claimed.

## Plans (unapproved, not sellable)
| Plan | Monthly | Annual | Requests | Users | Cities/Specialties | Features |
|---|---|---|---|---|---|---|
| Starter | — | — | — | — | — | — |
| Business | — | — | — | — | — | — |
| Enterprise | — | — | — | — | — | — |

## Environment variables (names only)
APP_ENV, DATABASE_URL, DATABASE_PATH, ADMIN_EMAIL, ADMIN_PASSWORD,
SESSION_SECRET (required in production), TRUST_PROXY, APP_BASE_URL,
AI_PROVIDER, OLLAMA_URL, OLLAMA_MODEL, OLLAMA_TIMEOUT,
AI_ALLOW_LOCALHOST_IN_PRODUCTION, EXTERNAL_AI_ENABLED,
EXTERNAL_AI_ALLOW_CUSTOMER_DATA, EXTERNAL_AI_URL, EXTERNAL_AI_MODEL,
EXTERNAL_AI_API_KEY, EXTERNAL_AI_TIMEOUT, EXTERNAL_AI_DAILY_LIMIT,
MOYASAR_ENV, MOYASAR_TEST_PUBLISHABLE_KEY, MOYASAR_TEST_SECRET_KEY,
MOYASAR_LIVE_PUBLISHABLE_KEY, MOYASAR_LIVE_SECRET_KEY,
MOYASAR_WEBHOOK_SECRET, MOYASAR_ENABLED_METHODS.
Separate Development/Preview/Production values; test keys never in
Production, live keys never locally.

## Operations / backup / rollback (to execute after Gate 2 approval)
- Neon: separate test branch first; additive idempotent migrations run
  at startup; never reset or replace production DB; verify row counts
  and a restore drill on the test branch before production migration.
- Backup: Neon point-in-time/branch snapshots plus scheduled export;
  restore tested on isolated branch, not production.
- Monitoring: /api/health, Vercel logs, Groq fallback_reason rate,
  webhook failures, past_due/expiring subscriptions, login failures.
- Incident: revoke/rotate exposed secret, disable affected plan or
  company, preserve audit/payment history, notify affected users.
- Rollback: redeploy previous Vercel deployment; additive schema stays
  compatible; never delete financial/audit records.

## Domain & future mobile API
Candidate names to check availability before any purchase (not checked
or bought in this gate): saudibusinessai.sa, saudibusiness.ai,
saudi-business-ai.com. DNS/HTTPS/www redirect and payment return URLs
only after Gate 3 approval. Future Flutter app must reuse this backend
and database: versioned JSON API, token auth designed separately from
web cookies, same tenant isolation and business rules server-side; no
duplicate logic in the app. No Flutter work in Phase 10.
