# Saudi Business AI — Smart Lead Management & Follow-up Agent

A zero-cost, local-first MVP for small businesses, engineering contractors, and telecommunications service providers in Saudi Arabia.

## What it does

- Captures customer requests through a public trilingual (Arabic/English/Simplified Chinese) form.
- Analyzes each request (category, urgency, extracted info, missing info, multi-intent tasks) with a local Ollama model when configured, otherwise a clearly labelled keyword fallback (`is_ai: false`).
- Drafts a follow-up reply in the customer's language for human approval; nothing is auto-sent.
- Tracks lead status: New, In Progress, Waiting, Closed.
- Exports lead data to CSV.
- Stores data in SQLite locally, or Neon PostgreSQL in production (`DATABASE_URL`).
- Admin dashboard behind login (`/dashboard`); the public homepage exposes no customer data.

> This MVP does not send messages, make calls, or contact customers. Follow-up messages are drafts only, pending human approval. When no model is configured the analysis is keyword-based and is labelled as such — never presented as AI.

## Run locally

Requires Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Open:

- Public homepage: http://127.0.0.1:8000
- Admin dashboard (login required): http://127.0.0.1:8000/dashboard
- API documentation: http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/api/health

## API

- `POST /api/leads` — create and classify a lead.
- `GET /api/leads` — list leads.
- `PATCH /api/leads/{id}/status` — update lead status.
- `GET /api/export.csv` — export leads.

Example request:

```json
{
  "name": "Ahmed Example",
  "phone": "0500000000",
  "company": "Example Networks",
  "service": "Fiber network maintenance",
  "details": "Urgent outage at customer site"
}
```

## Roadmap

1. v0.1 — local lead dashboard, rule-based categorisation, follow-up drafts, CSV export.
2. v0.2 — optional AI classification and message generation with a locally hosted model or a user-configured API.
3. v0.3 — n8n workflows, email/WhatsApp Business integration where authorised, notifications, and audit logs.
4. v1.0 — multi-user access, authentication, deployment, backups, and customer-specific configuration.

## Security and privacy

- Use fictional data for demos.
- Do not upload real customer personal data to public repositories.
- Before production use, add authentication, HTTPS, access controls, retention rules, backups, and secure secrets management.
- Review all AI-generated content before sending it to a customer.

## Project positioning

Built as a practical engineering portfolio project combining business process automation, API development, data handling, and telecommunications service workflows.

## Phase 3 — Smart Lead AI Agent

`ai_service.py` analyzes each lead and stores the structured result
(`ai_analysis` JSON column, linked to the original lead): extracted
information (name, contact, company, requested service, industry, problem
description, missing information), classification with explanation,
urgency with reason, and a draft response in the customer's language
(Arabic / English / Simplified Chinese). Drafts are never auto-sent —
human approval is required.

### Model and cost (zero budget)

- Real LLM, local only: [Ollama](https://ollama.com) on your own machine.
  Cost: **0** (your hardware only). No paid API is assumed or called.
- Enable it with environment variables, then restart the app:

```bash
ollama pull qwen3:8b           # model verified by the founder locally
export OLLAMA_URL=http://127.0.0.1:11434
export OLLAMA_MODEL=qwen3:8b
export AI_PROVIDER=ollama
export OLLAMA_TIMEOUT=120      # CPU inference can be slow
uvicorn app:app --reload
```

- If `OLLAMA_URL` is not set, or the model is unreachable/fails, the app
  falls back to the previous keyword classification. Fallback results are
  clearly labelled (`source: "fallback_keyword"`, `is_ai: false`) in the
  API and dashboard — they are never presented as AI output.

### API additions

- `POST /api/leads` — creates a lead and stores its analysis.
- `POST /api/leads/{id}/analyze` — re-run analysis (login required).
- `GET /api/leads` — includes each lead's `ai_analysis` (login required).

### Tests

```bash
PYTHONPATH=. pytest -q tests/
```

## Phase 3.1 — AI Provider Architecture

The agent is provider-independent behind a unified `AIProvider`
interface (`ai_service.py`): `OllamaProvider` (local, zero cost),
`ExternalAIProvider` (generic HTTP JSON adapter for a future external
model), and `KeywordFallbackProvider` (always labelled
`source: "fallback_keyword"`, `is_ai: false`).

Configuration is environment-only:

| Variable | Default | Meaning |
|---|---|---|
| `AI_PROVIDER` | `auto` | `auto` \| `ollama` \| `external` \| `fallback`. `auto` uses Ollama only if `OLLAMA_URL` is set; it never selects external implicitly. |
| `APP_ENV` | `development` | `development` \| `production`. Production: 10s default timeouts (vs 20s) and localhost Ollama URLs are refused unless `AI_ALLOW_LOCALHOST_IN_PRODUCTION=true`. |
| `OLLAMA_URL` / `OLLAMA_MODEL` / `OLLAMA_TIMEOUT` | — / `llama3.1` / per-env | Local model endpoint, name, timeout seconds. |
| `EXTERNAL_AI_ENABLED` | `false` | Master switch for the external provider. |
| `EXTERNAL_AI_ALLOW_CUSTOMER_DATA` | `false` | Separate explicit consent to send customer data externally. |
| `EXTERNAL_AI_URL` / `EXTERNAL_AI_MODEL` / `EXTERNAL_AI_API_KEY` / `EXTERNAL_AI_TIMEOUT` | — | External endpoint, model, key (never logged), timeout. |

The external provider is **disabled by default and sends nothing** —
in particular no customer data — unless *every* gate above is open and
it is selected with `AI_PROVIDER=external`. No paid service is
activated by this code. Each provider has its own timeout and error
handling; any failure falls back to the labelled keyword classification
without breaking lead intake. Provider tests
(`tests/test_providers.py`) use mock transports only and are not tests
of a real model.


## Pre-launch status (2026-12-30 audit)

Full audit: `../PRELAUNCH-AUDIT.md` (workspace copy). Summary of honest limits:

- **Local AI is real**: on the founder's laptop, Ollama + `qwen3:8b`
  (CPU, `think: false`, JSON format) analyzes requests with
  `source: "ollama"`, `is_ai: true` — verified by the founder.
- **The public Vercel site cannot reach the laptop's Ollama.** Until a
  reachable model provider is configured, public-site analysis is the
  labelled keyword fallback (`is_ai: false`). Do **not** expose the
  laptop's Ollama port directly to the internet.
- Cheapest practical path to real AI on the public site, in order:
  1. Keep zero cost: run analysis locally (laptop) and use the public
     site for intake + fallback; re-analyze from the dashboard later.
  2. A small always-on VPS (or home server) running Ollama behind
     HTTPS + an auth token, pointed to by `OLLAMA_URL` — fixed low
     monthly cost, data stays under your control. Needs the founder's
     approval before any spend.
  3. A hosted inference API via `ExternalAIProvider` — only with the
     explicit env gates open and the founder's approval; customer data
     then leaves your infrastructure.
- Single admin account (`ADMIN_EMAIL`/`ADMIN_PASSWORD` env vars;
  optional `SESSION_SECRET`). No per-company accounts or data isolation
  yet — do not onboard multiple companies' customers into one dashboard
  as if isolated.
- No automatic customer messaging, no payments, no daily reports yet;
  the site copy labels in-development items as such.
- Tests: `PYTHONPATH=. pytest -q tests/` — 74 passing at audit time,
  including `tests/test_prelaunch.py` (12 documented scenarios; model
  tests there use mock transports, not a live model).
