# Saudi Business AI — Architecture

> Audited from the local codebase on 2026-12-31. Documentation only:
> no production code, prices, database, keys or functions were changed.
> Live site: https://nawaf-saudi-business-ai.vercel.app ·
> Repository: https://github.com/nawaf-msm/saudi-business-ai

![Architecture diagram](assets/architecture.svg)

## System overview

A single FastAPI application serves the trilingual public site
(Arabic RTL default, English, Simplified Chinese), the customer/company/
admin portals, the JSON API and the platform tools. There is no separate
frontend build: HTML/CSS/JS are rendered by the app (`app.py`,
`ui_design.py`), which keeps deployment to one Vercel Python function.

```mermaid
flowchart TB
    subgraph Clients
        V[Visitor / Customer]
        C[Company user]
        A[Platform admin]
        D[Developer API client]
    end
    subgraph Vercel["Vercel (Production)"]
        F["FastAPI app<br/>api/index.py → app.py"]
        M["Middleware: security headers,<br/>CSRF origin check, no-store"]
        F --- M
    end
    subgraph Modules["Application modules"]
        APP["app.py<br/>routes, sessions, rate limits"]
        AI["ai_service.py<br/>provider abstraction"]
        TEN["tenancy.py<br/>companies, plans, routing"]
        PAY["payments.py<br/>Moyasar layer (not live)"]
        PF["platform_features.py<br/>automation, BI, documents, API keys"]
        UI["ui_design.py<br/>Premium Dark design system"]
    end
    subgraph Data
        NEON[("Neon PostgreSQL<br/>production")]
        SQLITE[("SQLite leads.db<br/>local dev only")]
    end
    subgraph AIProviders["AI providers"]
        GROQ["Groq cloud API<br/>production, gated + daily cap"]
        OLLAMA["Ollama + Qwen3:8B<br/>founder laptop, local only"]
        KW["Keyword fallback<br/>source=fallback_keyword, is_ai=false"]
    end
    V --> F; C --> F; A --> F; D --> F
    F --> APP --> TEN & PAY & PF & UI
    APP --> AI --> GROQ & OLLAMA & KW
    APP --> NEON
    APP -. local .-> SQLITE
    PAY -. "not activated:<br/>no keys, Sandbox pending" .-> MOY["Moyasar"]
    APP -. "not activated:<br/>sender unverified" .-> SMTP["SMTP / Brevo"]
```

## Cloud deployment

```mermaid
flowchart LR
    GH["GitHub<br/>nawaf-msm/saudi-business-ai"] -->|push to main| VC["Vercel<br/>Python serverless function<br/>api/index.py, maxDuration 60s"]
    VC -->|DATABASE_URL| NEON[("Neon PostgreSQL<br/>Frankfurt, free tier")]
    VC -->|EXTERNAL_AI_* env, opt-in gates| GROQ["Groq API<br/>OpenAI-compatible chat"]
    VC -. Preview branch .-> NEONP[("Neon Preview branch<br/>isolated data")]
    USER["Browser<br/>AR / EN / 中文"] -->|HTTPS| VC
```

- `vercel.json` rewrites every path to the single `api/index.py`
  function; FastAPI routing is identical locally (uvicorn) and in cloud.
- Secrets live only in Vercel environment variables (Production scope);
  `.env.example` documents names, never values. See [SECURITY.md](SECURITY.md).
- Schema initialisation is lazy and once-per-process (no startup DDL),
  because serverless cold-start migrations timed out Preview; migrations
  are additive (`CREATE TABLE IF NOT EXISTS` + additive columns).
- Local development uses SQLite and optionally Ollama/Qwen3:8B on the
  founder's laptop. The public site cannot reach that laptop; production
  inference is Groq when explicitly enabled, otherwise the labelled
  keyword fallback.

## Request lifecycle (Smart Lead Management)

```mermaid
sequenceDiagram
    participant Cu as Customer
    participant API as POST /api/leads
    participant DB as Database
    participant AI as ai_service
    participant Co as Matched companies
    Cu->>API: service/complaint request + consent
    API->>API: validate, honeypot, rate limit
    API->>DB: save lead FIRST
    API->>AI: analyse (category, priority, extraction, tasks, draft)
    alt provider OK
        AI-->>API: source=groq/ollama, is_ai=true
    else down / capped / gated off
        AI-->>API: source=fallback_keyword, is_ai=false, reason
    end
    API->>DB: store analysis + draft (human approval required)
    opt consent recorded
        API->>Co: distribute by specialty + city (max 3, plan limits)
    end
    Note over API,Co: nothing is auto-sent to the customer
```

## Database schema (31 tables, grouped)

Dialect: PostgreSQL (Neon) in production, SQLite locally; the app
translates placeholders/DDL between them. Tables are created by
`app.py`, `tenancy.py`, `payments.py` and `platform_features.py`.

```mermaid
erDiagram
    leads ||--o{ lead_assignments : assigned_via
    companies ||--o{ lead_assignments : receives
    companies ||--o{ users : employs
    companies ||--o{ company_specialties : offers
    specialties ||--o{ company_specialties : ""
    companies ||--o{ company_cities : serves
    cities ||--o{ company_cities : ""
    companies ||--o{ company_subscriptions : subscribes
    subscription_plans ||--o{ company_subscriptions : defines
    companies ||--o{ invoices : billed
    companies ||--o{ checkout_sessions : checks_out
    checkout_sessions ||--o| payment_transactions : settles_as
    payment_transactions ||--o{ refund_requests : refunded_via
    customers ||--o{ leads : submits
    leads ||--o{ assignment_events : audited_by
    companies ||--o{ company_notifications : notified
    automation_rules ||--o{ automation_runs : executes
```

| Group | Tables |
|---|---|
| Intake & consultation | `leads`, `visits` (path+timestamp only), `consultation_followups`, `schema_meta` |
| Tenancy & routing | `companies`, `users`, `customers`, `specialties`, `cities`, `company_specialties`, `company_cities`, `lead_assignments`, `assignment_events`, `company_notifications`, `admin_audit_log` |
| Plans & manual billing | `subscription_plans`, `company_subscriptions`, `invoices`, `provider_plan_versions` |
| Payments (not live) | `checkout_sessions`, `payment_transactions`, `webhook_events`, `refund_requests`, `payment_settings`, `billing_cycles`, `payment_history_events`, `company_payment_notifications` |
| Platform tools | `automation_rules`, `automation_runs`, `document_analyses`, `developer_api_keys` (hash only) |

Key columns (representative): `leads(id, name, phone, company, service,
details, category, priority, status, follow_up, ai_analysis, consent_*,
city, request_type, customer_id, created_at)`;
`companies(id, name, status[pending/active/suspended/rejected],
subscription_status, subscription_plan, subscription_expires_at)`;
`subscription_plans(code, price_monthly_sar, price_annual_sar,
max_requests, max_users, max_cities, max_specialties, features)`;
`developer_api_keys(owner_type, owner_id, key_prefix, key_hash, scopes,
expires_at, revoked_at)`.

Approved plan defaults seeded in `tenancy.py`: Trial 7 days free
(20 requests/2 users); Starter SAR 149/mo, 1,490/yr (50/3/2 cities/
2 specialties); Business SAR 349/mo, 3,490/yr (200/10/5/4);
Enterprise SAR 799/mo, 7,990/yr (1,000/25/all Kingdom/all specialties).
Annual = ten monthly payments. VAT inclusion is undecided.

## AI provider design

`ai_service.py` isolates providers behind one interface:
`OllamaProvider` (local), `ExternalAIProvider` (Groq/OpenAI-compatible,
requires `AI_PROVIDER=external` **and** `EXTERNAL_AI_ENABLED=true`
**and** `EXTERNAL_AI_ALLOW_CUSTOMER_DATA=true`, plus URL/model/key, and
respects a daily cap, default 90) and `KeywordFallbackProvider`.
Every result is labelled with `source`, `is_ai`, `model` and
`fallback_reason`; fallback output is never presented as AI output.
Analysis covers category, priority/urgency, extracted and missing
information, multi-intent task splitting and a draft reply in the
request language (Arabic incl. Saudi dialect, English, Chinese).

## Known architectural limits

- Monolith by design (single deployable, zero-cost hosting); modules are
  separated by concern but share one process/database.
- Rate limiting and the external-AI daily counter are in-memory and
  best-effort across serverless instances.
- No background queue: analysis runs in-request (bounded by provider
  timeouts and the save-first rule); automation rules run on manual
  trigger only, with no external actions.
- Production AI model on Groq is a preview model on a free tier
  (~100 requests/day); see README honest-limits section.
