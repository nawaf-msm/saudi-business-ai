# Saudi Business AI — Smart Lead Management

منصة لاستقبال طلبات العملاء وتحليلها بالذكاء الاصطناعي: تصنيف، أولوية
واستعجال، استخراج معلومات، كشف المعلومات الناقصة، فصل الطلبات متعددة
الأغراض إلى مهام، واقتراح رد — بموافقة بشرية قبل أي إرسال.

A trilingual (Arabic / English / Simplified Chinese) platform that receives
customer requests, analyzes them with an AI model (category, urgency,
extracted and missing information, multi-intent tasks), and drafts a reply
for human approval. Nothing is ever auto-sent to customers.

- **Live site:** https://nawaf-saudi-business-ai.vercel.app
- **Backend API:** same origin — `POST /api/leads`, `GET /api/health`,
  `GET /api/leads` (admin), `POST /api/leads/{id}/analyze` (admin),
  `PATCH /api/leads/{id}/status` (admin), `GET /api/export.csv` (admin)
- **Founder:** المهندس نواف محمد سعد — مؤسس Saudi Business AI

## Architecture

```
Customer ──> Vercel (frontend + FastAPI serverless, api/index.py)
                 │
                 ├── Neon PostgreSQL (production) / SQLite (local)
                 ├── AI inference:
                 │     production: Groq cloud API (OpenAI chat format)
                 │     development: Ollama + Qwen3:8B on the founder laptop
                 │     fallback: labelled keyword classification (is_ai=false)
                 └── Admin dashboard (/dashboard, login required)
```

- `app.py` — FastAPI app: public homepage, lead intake, admin dashboard,
  signed sessions, per-IP rate limits, honeypot, security headers.
- `ai_service.py` — provider-independent analysis (`AIProvider`):
  `OllamaProvider` (local), `ExternalAIProvider` (Groq/OpenAI-compatible,
  gated by explicit env opt-ins), `KeywordFallbackProvider` (always
  labelled `source: "fallback_keyword"`, `is_ai: false`).
- A lead is **saved before analysis runs**; if the AI provider is down,
  slow, rate-limited, or past the daily cap, the request is kept with the
  labelled fallback — customer requests are never lost because AI failed.
- Replies are drafts only. Human approval is required before sending.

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
dev machine at the production `DATABASE_URL`.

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

- Production model `qwen/qwen3.8-27b` on Groq is a **preview** model and
  may be changed or withdrawn; the production-grade fallback choice is
  `openai/gpt-oss-120b` (see `CLOUD-LAUNCH.md`). Switching is one env var.
- Groq free tier is roughly 100 requests/day — fine for launch/trial
  volume, not a production SLA. The daily cap + labelled fallback keep
  intake working past it; paid usage needs the founder's approval first.
- Multi-company accounts with server-side tenant isolation, customer
  accounts with own-request tracking, private consultations, manual
  subscriptions/invoices and a Moyasar payment layer (simulator-tested;
  real Sandbox proof still pending merchant keys) are implemented.
- **Approved and active plans (founder-approved 2026-12-31):**
  Starter SAR 149/month (1,490/year), Business SAR 349/month
  (3,490/year), Enterprise SAR 799/month (7,990/year); annual =
  ten monthly payments; free one-week trial. Whether VAT is included
  or added is **not yet decided** and must be disclosed before sale.
  Electronic collection is not live until Moyasar Sandbox proof,
  merchant activation, and tax/entity setup are complete.
- No automatic customer messaging; replies remain human-approved drafts.
- Customer request text is sent to Groq for analysis when enabled
  (disclosed in the site privacy note). Groq states it does not retain
  inference inputs/outputs by default.

## Tests

```bash
PYTHONPATH=. pytest -q tests/
```

Covers classification/extraction (Arabic incl. Saudi dialect, English,
Chinese), multi-intent tasks, missing-information rules, safe replies,
provider gates, Groq payload shape, daily cap, lead survival on AI
outage, auth, and pre-launch scenarios. Model tests use mock transports —
they are not tests of a live model. Live-model verification is done
separately: locally with Ollama/Qwen3:8B, and on the public site with a
fictional test request after deployment.

## Roadmap

1. Smart Lead Management (ready for trial) — intake, AI analysis, dashboard.
2. AI Customer Assistant, Smart Document Intelligence (in development).
3. Cloud Preview/Neon test, Moyasar Sandbox proof, approved plans, launch.
