# Saudi Business AI — Cloud Launch Plan & Audit

Date: 2026-12-30. Status: prepared locally; **not yet uploaded/published**
(upload happens once, after everything below is complete and a live test
on the public site passes). No paid service has been activated; anything
that costs money needs Nawaf's explicit approval first.

## 1. Current architecture (audited)

| Layer | Production | Local development |
|---|---|---|
| Frontend + Backend | Vercel serverless, FastAPI via `api/index.py`, all routes rewritten in `vercel.json` (60s max duration) | `uvicorn app:app` on the founder laptop |
| Database | Neon PostgreSQL (`DATABASE_URL`, Vercel secret) | SQLite `leads.db` (git-ignored) |
| AI inference | Groq cloud API, OpenAI chat-completions format, model `qwen/qwen3.8-27b` (preview), env-gated | Ollama + `qwen3:8b` (CPU, `think:false`, JSON) — verified by the founder |
| Fallback | Labelled keyword classification (`source: fallback_keyword`, `is_ai: false`) | Same |
| Auth | Single admin, signed session cookie, login rate limit | Same, local credentials |
| Abuse guards | Per-IP lead rate limit (20/hour), honeypot field, input validation, security headers, daily external-AI cap (new, see §4) | Same code |
| Secrets | Vercel env/secret store only | Local `.env` (git-ignored), template in `.env.example` |

Key safety property: a lead row is inserted **before** analysis runs, and
analysis failure is caught — AI outage, timeout, provider rate limit, or
daily-cap exhaustion never loses a customer request; the labelled
fallback classification stays stored and the admin can re-analyze later
(`POST /api/leads/{id}/analyze`).

Environment separation is explicit: `APP_ENV=development|production`,
`AI_PROVIDER=ollama` locally vs `external` in production, production
refuses a localhost Ollama URL, and dev never uses the production
`DATABASE_URL`. See `.env.example`.

## 2. Inference options compared

Assumptions stated once: one analysis ≈ **2,000 input tokens + 500 output
tokens** (prompt + request in, structured JSON out). Prices checked
2026-12-30; re-verify before paying anything.

| Option | Cost model | Arabic | Latency | Scaling | Data retention | Verdict |
|---|---|---|---|---|---|---|
| **Groq API (chosen)** | Free tier ≈100 req/day, 10/min, 200K tokens/day. Developer pay-as-you-go per 1M tokens: Qwen 3.8 27B $0.80 in / $4.00 out; gpt-oss-120b $0.33/$0.71; gpt-oss-20b $0.17/$0.36 | Qwen strong in Arabic; gpt-oss adequate, verify with live tests | Very fast (LPU), seconds | Managed, per-token | States no retention of inference inputs/outputs by default | **Cheapest commercially-usable path** |
| RunPod Serverless (self-host Qwen3:8B) | L4 ≈$0.75/hr active, 48GB GPU ≈$1.89/hr; billed while running incl. cold start + model load; always-on ≈$540+/mo | Same model as local | Cold starts (model load) hurt first request | Manual: image, autoscaling, queue | Full control (own container) | Overkill at launch volume; ops burden |
| Modal (self-host Qwen3:8B) | L4 ≈$0.74/hr + CPU/memory; $30/mo credit but requires a payment method | Same model as local | Cold starts, mitigations cost more | Managed containers, still own code | Full control | Similar to RunPod; payment method required |
| Ollama Cloud | Pay-as-you-go $0 entry, per-token; Pro $20/mo incl. $60 credits; 3 concurrent requests on entry/Pro | Depends on cloud model chosen | Managed | Managed, concurrency caps | Hosted by Ollama; review terms before customer data | Viable later; no free allowance, structured-output limits reported — not chosen now |
| Laptop Ollama exposed to internet | $0 | Verified locally | Depends on home network | None | Own machine | **Rejected: unsafe and unreliable. Never expose the laptop port.** |

### Choice and its honest caveats

- **Launch on Groq free tier** with the daily cap (default 90/day) and
  labelled fallback. This is genuinely $0 and commercially usable for
  trial/early volume, but it is **not a production SLA**: ~100
  requests/day, and `qwen/qwen3.8-27b` is a **preview** model that Groq
  may change or withdraw.
- Production-grade switch, when volume or reliability demands it (one env
  var, `EXTERNAL_AI_MODEL`): `openai/gpt-oss-120b` — cheaper per token
  and production-listed; re-run Arabic quality tests before switching.
  Keeping Qwen quality on paid tier is also possible at the prices above.
- Self-hosting Qwen3:8B on GPU only wins at sustained high volume or a
  hard data-residency requirement; at ≤1,000 requests/month it costs
  orders of magnitude more than per-token APIs once cold starts, idle
  time, and ops are counted.

## 3. Estimated monthly cost (100 / 500 / 1,000 requests)

Per-request token cost at 2,000 in / 500 out:

- Qwen 3.8 27B: 2000×$0.80/1M + 500×$4.00/1M = **$0.0036/request**
- gpt-oss-120b: 2000×$0.33/1M + 500×$0.71/1M = **$0.0010/request**
- gpt-oss-20b: 2000×$0.17/1M + 500×$0.36/1M = **$0.00052/request**

| Requests/month | Groq free tier | Qwen paid | gpt-oss-120b paid | gpt-oss-20b paid |
|---|---|---|---|---|
| 100 | $0 | $0.36 (~SAR 1.4) | $0.10 | $0.05 |
| 500 | $0 | $1.80 (~SAR 6.8) | $0.51 | $0.26 |
| 1,000 | $0 | $3.60 (~SAR 13.5) | $1.02 | $0.52 |

The free tier covers all three volumes **if spread under ~100
requests/day** (1,000/month ≈ 33/day average). Bursts past the daily cap
fall back to labelled keyword analysis — intake keeps working, quality
drops for those requests, cost stays $0. Vercel Hobby and Neon free tiers
are $0 at this scale; their paid tiers are a later decision. SAR figures
at ≈3.75 SAR/USD, rounded.

## 4. Usage limits, cost monitoring, abuse prevention

Already present: per-IP lead rate limit, honeypot, strict input
validation, login rate limit, security headers, signed sessions,
provider timeouts, external-provider opt-in gates (nothing is sent
externally unless every gate is open).

Added in this phase:

- **Daily external-AI cap** (`EXTERNAL_AI_DAILY_LIMIT`, default 90,
  `0` disables): after the cap, analyses use the labelled fallback and
  no data leaves the process. Counter is per-process (serverless
  instances count separately and reset on cold start), so it is a
  cost/abuse guard, not an exact meter — Groq's own limit is the hard
  backstop and its rejection also falls back safely.
- **Lead-survival test**: AI provider raising an exception still returns
  HTTP 201 with the lead stored (see test report).
- Cost monitoring: watch Groq console usage + dashboard analysis sources
  (`groq` vs `fallback_keyword` + reason). Set a Groq billing alert
  before enabling any paid tier.

## 5. Execution plan

1. ✅ Audit architecture, compare inference options, choose Groq.
2. ✅ Groq account + API key created; production env vars set in Vercel
   (key in secret store only, never in repo/frontend/chat).
3. ✅ Code: OpenAI chat-format payload, honest `source: "groq"`,
   privacy disclosure (ar/en/zh), daily cap, `.env.example`,
   hardened `.gitignore`, professional README, this document.
4. ✅ Full local test suite green (see §7).
5. ⏳ Single upload to GitHub `main` (code + docs + tests) → Vercel
   auto-deploy. **Only after Nawaf confirms.**
6. ⏳ Live verification on the public site: `/api/health`, one fictional
   test request, dashboard shows `source: groq`, `is_ai: true`, model,
   category, urgency, tasks, missing info, draft. Also re-check the
   visitor counter (read 0 after 11 earlier — needs live check).
7. ⏳ Founder re-runs his three local Ollama tests after pulling.
8. Later, only with approval: paid Groq tier / model switch, custom
   domain, per-company accounts, notifications, backups/retention policy.

## 6. Links and operation

- Public site: https://nawaf-saudi-business-ai.vercel.app
- Backend API: https://nawaf-saudi-business-ai.vercel.app/api/health ·
  `POST /api/leads` · admin: `/dashboard`, `GET /api/leads`,
  `POST /api/leads/{id}/analyze`
- Production model: `qwen/qwen3.8-27b` on Groq (preview — see caveats)
- Local run: see README "Run locally" (Ollama + Qwen3:8B)
- Deploy updates: push to GitHub `main` → Vercel auto-deploys → verify
  `/api/health` + one fictional request in the dashboard

## 7. Test report

Local suite `PYTHONPATH=. pytest -q tests/` — **87 passed** on 2026-12-30
(82 previous + 5 new cloud-launch guard tests in `tests/test_cloud_launch.py`). Coverage includes: Arabic (incl.
Saudi dialect) / English / Chinese analysis, multi-intent tasks,
missing-information contradiction, safe replies (no false promises),
categories incl. Security & Surveillance and Billing, Critical urgency,
provider gates (no data sent when closed), Groq payload/choices parsing,
daily cap + labelled fallback past it, lead survival on AI outage,
auth/session, rate limits, and the 12 pre-launch scenarios. Model tests
use mock transports — **not** a live model. Live evidence so far:
Ollama/Qwen3:8B on the founder laptop (verified by Nawaf); Groq live
analysis on the public site is step 6 above and must pass before launch
is announced.

## 8. Needs Nawaf's approval before spending

- Any paid tier (Groq Developer billing, Vercel Pro, Neon paid, Modal/
  RunPod, Ollama Cloud plan, custom domain).
- Raising `EXTERNAL_AI_DAILY_LIMIT` past the free tier or switching the
  production model.
- Publishing the LinkedIn launch post (paused earlier at his word).
- Onboarding real companies' customers (needs per-company isolation
  decision first).
