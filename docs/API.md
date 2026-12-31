# Saudi Business AI — API Reference

> Generated from the actual FastAPI route decorators in `app.py`
> (104 routes). Interactive OpenAPI docs are served by FastAPI at
> `/docs` when the app runs. Base URL (production):
> `https://nawaf-saudi-business-ai.vercel.app`. This document describes the
> code as audited on 2026-12-31; it does not imply every route is
> commercially activated (see [FEATURES.md](FEATURES.md)).

## Conventions

- **Format:** JSON request/response for `/api/*` routes unless noted
  (HTML pages, `/api/export.csv`, invoice PDFs).
- **Session auth:** signed, `HttpOnly`, `SameSite=Lax` cookie (`session`,
  12-hour TTL), `Secure` in production/HTTPS. Roles: platform admin,
  company user (tenant-scoped), customer. Unauthenticated calls to
  protected APIs return `401`; wrong role/tenant returns `403`/`404`
  style denials per handler.
- **Developer API auth:** `Authorization: Bearer <key>` or
  `X-API-Key: <key>`. Only scope today: `read:summary`. Keys are shown
  once at creation and stored only as SHA-256 hashes.
- **CSRF defence-in-depth:** cookie-authenticated writes with a
  cross-site `Origin`/`Sec-Fetch-Site` are rejected (`403`); the Moyasar
  webhook is exempt because it uses its own secret token, not a cookie.
- **Rate limits (best-effort, per IP unless noted, in-memory):** login
  5 failures / 5 min; registration, lead intake and consultation
  20 / hour; checkout 20 / hour per company; automation rules 60 / hour,
  runs 120 / hour; document analysis 30 / hour; API-key creation
  20 / hour; developer API 300 / hour. Exceeding a limit returns `429`.
- **AI labelling:** every analysis carries `source`, `is_ai`, `model`
  and `fallback_reason`. Keyword fallback is always
  `source: "fallback_keyword"`, `is_ai: false` — never presented as AI.
- **No auto-send:** analysis produces a draft reply for human approval;
  no endpoint sends a customer message automatically.

## Key endpoints in detail

### `GET /api/health` (public)
Returns `{"status":"ok"|"degraded","service":"Saudi Business AI",
"version":...,"database":"ok"|"unavailable"}`; `503` if the database
check fails.

### `POST /api/leads` (public, `201`)
Creates a service/complaint request. The lead is **saved before analysis
runs**, so an AI outage never loses a request. Validated fields include
`name` (2–100 chars), `phone` (7–25), `company` (≤120), `service`
(2–120), `details` (≤1500), plus city, request type, consent fields and
a honeypot field (`website`, must stay empty or `400`). Distribution to
companies happens only with recorded customer consent, matched by
specialty and city, capped by plan/company limits (max 3 companies);
directed complaints go only to the named company; consultations are
private and never distributed.

### `POST /api/consultation` and `POST /api/consultation/stream` (public)
Private AI-assistant consultation (non-streaming and progressive
streaming variants). Replies are reliability-checked; an unreliable
answer creates a private internal follow-up for the platform admin
(`consultation_followups`) and is never distributed to companies.
Escalation e-mail is sent only if SMTP is configured — currently **not
activated** (sender verification pending), and the API reports
`not_configured` honestly rather than claiming delivery.

### Developer API (API-key, read-only)
- `GET /api/developer/v1/ping` — authenticated liveness/scope check.
- `GET /api/developer/v1/summary` — owner-scoped summary counts.
No write scopes, per-key rate tiers or outbound webhooks exist yet.

### Payments (implemented, **not live**)
Company checkout, return verification, refund requests, cancellation of
renewal and the Moyasar webhook exist in code and are simulator/fake-
provider tested. **Moyasar is not live:** no merchant account/keys are
configured, Sandbox proof is still pending, and checkout fails closed
(`provider_not_configured`) without configured keys/plan IDs. A
subscription activates only on verified collection (webhook secret +
server-side re-fetch), never on browser return alone.

## Full route inventory (from `app.py`)

### Public pages & health

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/api/health` | Public | `health` |
| GET | `/` | Public | `dashboard` |
| GET | `/privacy` | Public | `privacy_page` |
| GET | `/terms` | Public | `terms_page` |
| GET | `/contact` | Public | `contact_page` |
| GET | `/robots.txt` | Public | `robots_txt` |
| GET | `/sitemap.xml` | Public | `sitemap_xml` |
| GET | `/consultation` | Public | `consultation_page` |

### Authentication pages

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/login` | Public | `login_page` |
| POST | `/login` | Public | `login` |
| POST | `/logout` | Public | `logout` |
| GET | `/company/register` | Public | `company_register_page` |
| POST | `/company/register` | Public | `company_register` |
| GET | `/company/login` | Public | `company_login_page` |
| POST | `/company/login` | Public | `company_login` |
| GET | `/customer/register` | Public | `customer_register_page` |
| POST | `/customer/register` | Public | `customer_register` |
| GET | `/customer/login` | Public | `customer_login_page` |
| POST | `/customer/login` | Public | `customer_login` |

### Public intake & consultation

| Method | Path | Auth | Handler |
|---|---|---|---|
| POST | `/api/leads` | Public | `create_lead` |
| GET | `/api/leads` | Admin or company session (scoped) | `list_leads` |
| POST | `/api/consultation` | Public | `private_consultation` |
| POST | `/api/consultation/stream` | Public | `private_consultation_stream` |

### Customer

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/api/customer/requests` | Customer session | `api_customer_requests` |
| GET | `/customer/requests` | Customer session | `customer_requests_page` |

### Company

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/company/profile` | Company session (tenant-scoped) | `company_profile_page` |
| POST | `/company/profile` | Company session (tenant-scoped) | `company_profile_update` |
| GET | `/api/company/profile` | Company session (tenant-scoped) | `api_company_profile` |
| PUT | `/api/company/profile` | Company session (tenant-scoped) | `api_company_profile_update` |
| GET | `/api/company/dashboard` | Company session (tenant-scoped) | `api_company_dashboard` |
| GET | `/api/company/notifications` | Company session (tenant-scoped) | `api_company_notifications` |
| POST | `/api/company/notifications/read-all` | Company session (tenant-scoped) | `api_company_notifications_read_all` |
| POST | `/api/company/notifications/{notification_id}/read` | Company session (tenant-scoped) | `api_company_notification_read` |
| POST | `/api/company/leads/{lead_id}/processing` | Company session (tenant-scoped) | `api_company_processing` |
| GET | `/company/dashboard` | Company session (tenant-scoped) | `company_dashboard_page` |
| GET | `/api/company/subscription` | Company session (tenant-scoped) | `api_company_subscription` |
| GET | `/company/subscription` | Company session (tenant-scoped) | `company_subscription_page` |
| GET | `/api/company/billing` | Company session (tenant-scoped) | `api_company_billing` |
| POST | `/api/company/checkout` | Company session (tenant-scoped) | `api_company_checkout` |
| GET | `/company/checkout/return` | Company session (tenant-scoped) | `company_checkout_return` |
| POST | `/api/company/checkout/{session_id}/verify` | Company session (tenant-scoped) | `api_company_checkout_verify` |
| POST | `/api/company/refund-requests` | Company session (tenant-scoped) | `api_company_refund_request` |
| POST | `/api/company/subscription/cancel-renewal` | Company session (tenant-scoped) | `api_company_cancel_renewal` |
| GET | `/api/company/invoices/{invoice_id}` | Company session (tenant-scoped) | `api_company_invoice` |
| GET | `/api/company/invoices/{invoice_id}/pdf` | Company session (tenant-scoped) | `api_company_invoice_pdf` |
| GET | `/company/invoices/{invoice_id}` | Company session (tenant-scoped) | `company_invoice_page` |
| GET | `/api/company/leads/{lead_id}` | Company session (tenant-scoped) | `api_company_lead` |
| POST | `/api/company/leads/{lead_id}/respond` | Company session (tenant-scoped) | `api_company_respond` |

### Platform admin

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/api/admin/dashboard` | Platform admin session | `api_admin_dashboard` |
| GET | `/api/admin/stats` | Platform admin session | `api_admin_stats` |
| GET | `/api/admin/companies` | Platform admin session | `api_admin_companies` |
| GET | `/api/admin/companies/{company_id}` | Platform admin session | `api_admin_company_detail` |
| POST | `/api/admin/companies/{company_id}/status` | Platform admin session | `api_admin_company_status` |
| GET | `/api/admin/subscriptions` | Platform admin session | `api_admin_subscriptions` |
| POST | `/api/admin/companies/{company_id}/subscription` | Platform admin session | `api_admin_company_subscription` |
| GET | `/api/admin/plans` | Platform admin session | `api_admin_plans` |
| POST | `/api/admin/plans` | Platform admin session | `api_admin_plan_create` |
| PUT | `/api/admin/plans/{code}` | Platform admin session | `api_admin_plan_update` |
| POST | `/api/admin/plans/{code}/deactivate` | Platform admin session | `api_admin_plan_deactivate` |
| GET | `/api/admin/companies/{company_id}/subscription-history` | Platform admin session | `api_admin_subscription_history` |
| GET | `/api/admin/invoices` | Platform admin session | `api_admin_invoices` |
| POST | `/api/admin/invoices` | Platform admin session | `api_admin_invoice_create` |
| POST | `/api/admin/invoices/{invoice_id}/payment` | Platform admin session | `api_admin_invoice_payment` |
| POST | `/api/admin/invoices/{invoice_id}/status` | Platform admin session | `api_admin_invoice_status` |
| GET | `/api/admin/payments` | Platform admin session | `api_admin_payments` |
| POST | `/api/admin/refunds/{refund_id}/review` | Platform admin session | `api_admin_refund_review` |
| GET | `/api/admin/payment-settings` | Platform admin session | `api_admin_payment_settings` |
| PUT | `/api/admin/payment-settings` | Platform admin session | `api_admin_payment_settings_update` |
| GET | `/api/admin/invoices/{invoice_id}/pdf` | Platform admin session | `api_admin_invoice_pdf` |
| GET | `/api/admin/leads` | Platform admin session | `api_admin_leads` |
| GET | `/api/admin/leads/{lead_id}` | Platform admin session | `api_admin_lead_detail` |
| GET | `/api/admin/audit-log` | Platform admin session | `api_admin_audit_log` |
| GET | `/admin/dashboard` | Platform admin session | `admin_dashboard_page` |
| POST | `/api/admin/leads/{lead_id}/redistribute` | Platform admin session | `api_admin_redistribute` |
| GET | `/api/export.csv` | Admin or company session (scoped) | `export_csv` |
| GET | `/api/stats` | Platform admin session | `stats` |
| GET | `/dashboard` | Authenticated (redirects by role) | `company_dashboard` |
| GET | `/api/admin/consultation-followups` | Platform admin session | `api_admin_consultation_followups` |
| PATCH | `/api/admin/consultation-followups/{followup_id}` | Platform admin session | `api_admin_consultation_followup_update` |
| PATCH | `/api/admin/plans/{code}` | Platform admin session | `(stacked decorator)` |
| GET | `/admin` | Platform admin session | `(stacked decorator)` |
| GET | `/admin/companies` | Platform admin session | `(stacked decorator)` |

### Lead operations (authenticated)

| Method | Path | Auth | Handler |
|---|---|---|---|
| PATCH | `/api/leads/{lead_id}/status` | Authenticated + lead visibility check | `update_status` |
| POST | `/api/leads/{lead_id}/analyze` | Authenticated + lead visibility check | `reanalyze_lead` |

### Tools (Automation / BI / Documents / Developer keys)

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/automation-studio` | Admin or company session (owner-scoped) | `automation_studio_page` |
| GET | `/business-intelligence` | Admin or company session (owner-scoped) | `business_intelligence_page` |
| GET | `/document-intelligence` | Admin or company session (owner-scoped) | `document_intelligence_page` |
| GET | `/developer-portal` | Admin or company session (owner-scoped) | `developer_portal_page` |
| GET | `/api/tools/automation/rules` | Admin or company session (owner-scoped) | `api_automation_rules` |
| POST | `/api/tools/automation/rules` | Admin or company session (owner-scoped) | `api_automation_rule_create` |
| PATCH | `/api/tools/automation/rules/{rule_id}` | Admin or company session (owner-scoped) | `api_automation_rule_update` |
| DELETE | `/api/tools/automation/rules/{rule_id}` | Admin or company session (owner-scoped) | `api_automation_rule_delete` |
| POST | `/api/tools/automation/rules/{rule_id}/run` | Admin or company session (owner-scoped) | `api_automation_rule_run` |
| GET | `/api/tools/business-intelligence` | Admin or company session (owner-scoped) | `api_business_intelligence` |
| GET | `/api/tools/documents` | Admin or company session (owner-scoped) | `api_documents` |
| POST | `/api/tools/documents/analyze` | Admin or company session (owner-scoped) | `api_document_analyze` |
| GET | `/api/tools/documents/{document_id}` | Admin or company session (owner-scoped) | `api_document_detail` |
| DELETE | `/api/tools/documents/{document_id}` | Admin or company session (owner-scoped) | `api_document_delete` |
| GET | `/api/tools/developer/keys` | Admin or company session (owner-scoped) | `api_developer_keys` |
| POST | `/api/tools/developer/keys` | Admin or company session (owner-scoped) | `api_developer_key_create` |
| POST | `/api/tools/developer/keys/{key_id}/revoke` | Admin or company session (owner-scoped) | `api_developer_key_revoke` |

### Developer API (API-key)

| Method | Path | Auth | Handler |
|---|---|---|---|
| GET | `/api/developer/v1/ping` | Developer API key (`read:summary`) | `api_developer_ping` |
| GET | `/api/developer/v1/summary` | Developer API key (`read:summary`) | `api_developer_summary` |

### Payments webhook

| Method | Path | Auth | Handler |
|---|---|---|---|
| POST | `/api/payments/webhook/moyasar` | Moyasar webhook secret token (not live) | `api_moyasar_webhook` |

## Errors

FastAPI/Pydantic validation errors return `422`; domain errors use
`400` (invalid submission), `401` (unauthenticated), `403` (forbidden /
cross-site write), `404` (not found / not visible to tenant), `429`
(rate limited) and `503` (database unavailable on health). Payment
errors carry machine-readable codes (e.g. `provider_not_configured`,
`webhook_unauthorized` → `401`).

## Agent orchestration (local, unreleased)
- `POST /api/agent/tasks` — authenticated owner-scoped task creation;
  idempotency key required. `background: true` queues durable analysis
  for a worker; otherwise the job is drained in-request. Task detail
  includes `jobs` and redacted `tool_calls`.
- `GET /api/agent/tasks`, `GET /api/agent/tasks/{id}`
- `POST /api/agent/tasks/{id}/clarify` — optional `background: true`.
- `POST /api/agent/tasks/{id}/approval` — approve/reject internal
  execution; optional `background: true` queues approved execution.
- `POST /api/agent/tasks/{id}/cancel`
- `POST /api/agent/knowledge` — create owner-scoped knowledge with source.
- `GET /api/agent/knowledge?q=` — list/search only the caller's knowledge.
- `DELETE /api/agent/knowledge/{id}` — delete only the caller's entry.
- `GET /api/admin/agent-operations` — platform admin only; supports
  `status`, `owner_type`, `agent`, `error`, `date_from`, `date_to`.
  Includes job/tool status and duration metrics. Token/cost fields are
  `null` until provider usage tracking exists.
- `POST /api/admin/agent-worker/run-once` — platform admin only; claims
  and executes at most one due durable job.
- `GET /agent-workspace` — authenticated Arabic/English workspace with
  task details, clarification, approval/rejection, cancellation and
  knowledge management.

## Platform operations (admin only)
- `GET /api/admin/platform-operations` — agents, controls, events,
  alerts, audit and measured counts; token/cost `null`.
- `POST /api/admin/platform-operations/agents/{agent}/control` —
  pause/resume and autonomy level (capped per agent).
- `POST /api/admin/platform-operations/events` — record a validated,
  deduplicated operational event (recommendation only).
- `GET /admin/operations?lang=ar|en` — command center UI.
