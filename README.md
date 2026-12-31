# Saudi Business AI

**Intelligent Automation Solutions** — a trilingual (Arabic / English /
Simplified Chinese) AI and business-automation platform for Saudi
companies: customer requests are received in-platform, analysed with AI,
and — only with recorded customer consent — routed to suitable approved
companies matched by specialty and city.

- **Live site:** https://nawaf-saudi-business-ai.vercel.app
- **Repository:** https://github.com/nawaf-msm/saudi-business-ai
- **Founder:** Eng. Nawaf Mohammed Saad — Founder of Saudi Business AI
  (المهندس نواف محمد سعد، مؤسس Saudi Business AI)
- **Documentation:** [Project showcase](PROJECT-SHOWCASE.md) ·
  [Architecture](docs/ARCHITECTURE.md) · [API reference](docs/API.md) ·
  [Security](docs/SECURITY.md) · [Feature status](docs/FEATURES.md) ·
  [Policies](POLICIES.md)

> **Status, honestly:** the platform is cloud-available and usable for
> trial, but not yet commercially launched. Electronic payment via
> Moyasar is **not live** (no merchant keys; Sandbox proof pending;
> checkout fails closed), escalation e-mail sender verification is
> pending, and commercial registration / VAT / legal review are in
> progress. See [docs/FEATURES.md](docs/FEATURES.md) for the full
> completed / experimental / not-activated / planned breakdown.

## What it does

1. A customer submits a service request, complaint or private
   consultation inside the site (Arabic RTL by default, English or
   Simplified Chinese).
2. The request is **saved before analysis runs**, then analysed:
   category, priority/urgency, extracted and missing information,
   multi-intent tasks, and a draft reply for human approval.
   **Nothing is ever auto-sent to customers.**
3. With recorded consent, service/complaint requests are distributed
   to matching approved companies (specialty + city, max 3, plan
   limits enforced server-side). Directed complaints go only to the
   named company; private consultations are never distributed.
4. Companies work assigned requests in a tenant-scoped dashboard;
   customers track their own requests; the platform admin manages
   companies, plans, manual billing and audit logs.

Available tools: Smart Lead Management, AI Assistant (private
consultation with reliability-checked answers), Automation Studio,
Business Intelligence, Document Intelligence and a Developer Portal
with read-only API keys — each with its documented limits in
[docs/FEATURES.md](docs/FEATURES.md).

## Architecture at a glance

![Architecture diagram](docs/assets/architecture.svg)

```text
Customer / Company / Admin / Developer API
        │
        ▼
Vercel serverless ── FastAPI (api/index.py → app.py, 104 routes)
        ├── tenancy.py          companies, plans, consent routing
        ├── payments.py         Moyasar layer (implemented, NOT live)
        ├── platform_features.py automation, BI, documents, API keys
        ├── ai_service.py       Groq (production, gated) /
        │                       Ollama + Qwen3:8B (local dev) /
        │                       labelled keyword fallback (is_ai=false)
        └── Neon PostgreSQL (production) / SQLite (local development)
```

Full diagrams (system, cloud, database schema) are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); every route is inventoried
from the code in [docs/API.md](docs/API.md).

Key design rules:

- A lead is saved before analysis; if the AI provider is down, slow,
  rate-limited or past its daily cap, the request is kept with the
  **labelled keyword fallback** (`source: "fallback_keyword"`,
  `is_ai: false`) — customer requests are never lost because AI failed,
  and fallback output is never presented as AI output.
- External AI processing requires explicit opt-in gates
  (`AI_PROVIDER=external`, `EXTERNAL_AI_ENABLED=true`,
  `EXTERNAL_AI_ALLOW_CUSTOMER_DATA=true`); otherwise nothing leaves
  the platform.
- Replies are drafts only; human approval is required before sending.
  Unreliable assistant answers create private internal follow-ups,
  never distribution to companies.

## Plans (approved prices)

| Plan | Monthly | Annual | Requests | Users | Cities | Specialties |
|---|---:|---:|---:|---:|---|---|
| Trial | Free, 7 days | — | 20 | 2 | 1 | 1 |
| Starter | SAR 149 | SAR 1,490 | 50 | 3 | 2 | 2 |
| Business | SAR 349 | SAR 3,490 | 200 | 10 | 5 | 4 |
| Enterprise | SAR 799 | SAR 7,990 | 1,000 | 25 | All Kingdom | All |

Annual billing equals ten monthly payments. Whether VAT is included or
added is **not yet decided** and must be disclosed before sale.
Electronic collection is not live until Moyasar Sandbox proof, merchant
activation and tax/entity setup are complete; subscriptions are
currently managed manually by the platform admin.

## Run locally (development, zero cost)

Requires Python 3.10+ and, for real local AI, [Ollama](https://ollama.com).

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill ADMIN_EMAIL / ADMIN_PASSWORD locally
ollama pull qwen3:8b        # local model verified by the founder
export APP_ENV=development AI_PROVIDER=ollama
export OLLAMA_URL=http://127.0.0.1:11434 OLLAMA_MODEL=qwen3:8b OLLAMA_TIMEOUT=120
uvicorn app:app --reload
```

- Homepage: http://127.0.0.1:8000 · Dashboard: http://127.0.0.1:8000/dashboard
- API docs: http://127.0.0.1:8000/docs · Health: http://127.0.0.1:8000/api/health

Without Ollama the app still runs with the labelled keyword fallback.
Local development uses SQLite (`leads.db`, git-ignored) — never point a
dev machine at the production `DATABASE_URL`. The public site cannot
reach a developer laptop; local Ollama serves local development only.

## Production (Vercel + Neon + Groq)

Environment variables are set in Vercel (Production scope) only — see
`.env.example` section B. Key points:

| Variable | Meaning |
|---|---|
| `APP_ENV=production` | Shorter timeouts; localhost Ollama refused |
| `AI_PROVIDER=external` | Use the cloud inference provider |
| `EXTERNAL_AI_ENABLED` / `EXTERNAL_AI_ALLOW_CUSTOMER_DATA` | Both must be `true` or nothing is sent externally |
| `EXTERNAL_AI_URL` / `EXTERNAL_AI_MODEL` / `EXTERNAL_AI_API_KEY` | Groq endpoint, model, secret key (Vercel secret store only) |
| `EXTERNAL_AI_DAILY_LIMIT=90` | Daily cap on external analyses; past it, leads save with labelled fallback. `0` disables |
| `DATABASE_URL` | Neon PostgreSQL connection string (secret) |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `SESSION_SECRET` | Admin login + session signing (secrets) |

Secrets never live in this repo, the frontend, or chat. `.gitignore`
blocks `.env*` (except `.env.example`), keys, and local databases.
Security controls and known gaps: [docs/SECURITY.md](docs/SECURITY.md).

### Deploying updates

Push to `main` on GitHub → Vercel builds and deploys production
automatically. Verify after each deploy:

```bash
curl https://nawaf-saudi-business-ai.vercel.app/api/health
# {"status":"ok","service":"Saudi Business AI","version":"0.1.0","database":"ok"}
```

Then submit one clearly-fictional test request on the public form and
confirm in the dashboard that its analysis shows the expected source
(`groq` with `is_ai: true`, or the labelled fallback with its reason).

## Honest limits (current state)

- The production Groq model is a **preview** model and may be changed
  or withdrawn; switching models is one environment variable
  (see `CLOUD-LAUNCH.md`).
- Groq's free tier is roughly 100 requests/day — fine for launch/trial
  volume, not a production SLA. The daily cap plus labelled fallback
  keep intake working past it; paid usage needs the founder's approval.
- Automation Studio is manual-trigger only with no external actions;
  Business Intelligence has no export/advanced filters; Document
  Intelligence has no OCR/Word/image support; the Developer API is
  read-only (`read:summary`) with no webhooks. Details:
  [docs/FEATURES.md](docs/FEATURES.md).
- **Moyasar is not live:** the payment layer is implemented and
  simulator-tested, but there is no merchant account or keys and
  Sandbox proof is pending. Checkout fails closed; no real collection
  path is enabled.
- Escalation e-mail is not activated (sender verification pending);
  the code reports `not_configured` rather than claiming delivery.
- Customer request text is sent to Groq for analysis when enabled
  (disclosed in the site privacy note). Hosting/database are on
  Vercel/Neon outside Saudi Arabia; PDPL cross-border assessment is a
  legal-review item. No compliance claim is made.

## Tests

```bash
PYTHONPATH=. pytest -q tests/
```

Covers classification/extraction (Arabic incl. Saudi dialect, English,
Chinese), multi-intent tasks, missing-information rules, safe replies,
provider gates, Groq payload shape, daily cap, lead survival on AI
outage, tenancy/distribution, payments simulation, platform tools,
auth, and pre-launch scenarios. Model tests use mock transports — they
are not tests of a live model. Live-model verification is done
separately: locally with Ollama/Qwen3:8B, and on the public site with a
fictional test request after deployment.

## Roadmap

1. Moyasar Sandbox proof → entity/tax/legal setup → commercial launch
   decision (prices already approved; see above).
2. Verified e-mail sender on a purchased domain (SPF/DKIM/DMARC).
3. Document OCR/Word support, BI export/filters, scheduled automation,
   broader developer-API scopes and webhooks.
4. Engineering & Network AI product line and expanded AI Lab.

## License

MIT — see [LICENSE](LICENSE).

## Agent orchestration (local, unreleased)
Approval-gated persistent business tasks are implemented in
`orchestration.py` with engineering/RFQ context, explainable provider
matching, hash-chained execution events, owner-scoped knowledge citations,
durable jobs/worker, authorized redacted tool traces and measured admin
operations. See `TRANSFORMATION-AUDIT.md`,
`docs/AGENT_DESIGN.md` and `docs/WORKFLOW_DESIGN.md`. This stage has not
been deployed to production; prices and payment behavior are unchanged.

## Platform operations & redesign
Eight approval-gated platform agents (supervisor, customer, provider,
request/project, workflow, quality/compliance, knowledge, read-only
finance) observe/recommend/prepare through deduplicated operational
events, with per-agent autonomy caps, pause controls and audit records.
Admin command center: `/admin/operations`. See
`docs/PLATFORM_OPERATIONS.md` and `docs/DESIGN_SYSTEM.md`
(graphite/sand/signal-teal identity). Prices 149/349/799 SAR unchanged;
no agent charges, refunds or sends external messages.
