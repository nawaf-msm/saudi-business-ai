# Saudi Business AI — Project Showcase

**Intelligent Automation Solutions** · Founder: Eng. Nawaf Mohammed Saad
(المهندس نواف محمد سعد، مؤسس Saudi Business AI)

- Live: https://nawaf-saudi-business-ai.vercel.app
- Code: https://github.com/nawaf-msm/saudi-business-ai
- Docs: [Architecture](docs/ARCHITECTURE.md) · [API](docs/API.md) ·
  [Security](docs/SECURITY.md) · [Feature status](docs/FEATURES.md)

## What it is
A trilingual (Arabic RTL / English / Simplified Chinese) AI and
business-automation platform for Saudi companies. Customers submit
service requests, complaints or private consultations in-platform; the
platform analyses each request with AI (category, priority, extracted
and missing information, multi-intent tasks, draft reply), then — only
with recorded customer consent — routes it to suitable approved
companies matched by specialty and city. Companies work the request in
their own tenant-scoped dashboard; customers track their own requests;
the platform admin oversees companies, plans, billing and audit logs.

## Why it is built the way it is
- **Never lose a request:** a lead is saved before AI analysis runs. If
  the provider is down, slow, rate-limited or past its daily cap, the
  request survives with a clearly labelled keyword fallback
  (`source="fallback_keyword"`, `is_ai=false`) — fallback is never
  dressed up as AI.
- **Human in the loop:** replies are drafts. Nothing is auto-sent to
  customers, and unreliable assistant answers become private internal
  follow-ups instead of confident-sounding guesses.
- **Consent and privacy first:** no distribution without recorded
  consent (max 3 companies), directed complaints only to the named
  company, private consultations never shared, external AI processing
  behind explicit opt-in gates and disclosed in the privacy text.
- **Zero-cost cloud:** Vercel serverless + Neon PostgreSQL + Groq free
  tier in production; Ollama/Qwen3:8B locally on the founder's laptop
  for development. No card, no paid services during build/trial.

## Available now
Smart Lead Management · AI Assistant (private consultation) ·
Automation Studio · Business Intelligence · Document Intelligence ·
Developer Portal (read-only API keys) · company/customer/admin portals ·
approved plans (Starter SAR 149/mo, Business 349, Enterprise 799;
annual = ten monthly payments; 7-day free trial; VAT inclusion not yet
decided).

## Honest status
Cloud-available and usable for trial, **not yet commercially
launched**: Moyasar electronic payment is **not live** (no merchant
keys, Sandbox proof pending, checkout fails closed), escalation e-mail
sender verification is pending, and commercial registration / VAT /
legal review are in progress. Feature-by-feature truth table:
[docs/FEATURES.md](docs/FEATURES.md).

## Engineering highlights
- Single FastAPI deployable (104 routes) serving site, portals, API and
  tools; identical routing locally (uvicorn + SQLite) and on Vercel
  (serverless + Neon PostgreSQL), additive lazy schema init.
- Provider-independent AI layer (`ai_service.py`): Groq cloud, local
  Ollama, deterministic labelled fallback — same result contract
  (`source`, `is_ai`, `model`, `fallback_reason`) in Arabic (incl. Saudi
  dialect), English and Chinese.
- Multi-tenant design: 31 tables, owner-scoped records, PBKDF2 password
  hashing, HMAC-signed sessions, CSRF origin checks, security headers,
  rate limits, audit logs, hashed developer API keys.
- Payment layer designed for verified collection only (webhook secret +
  server re-fetch, idempotent webhook records, capped reviewed
  refunds) and simulator-tested before any live activation.
- Automated test suite under `tests/` covering classification,
  tenancy, distribution, payments simulation, tools, auth and UI;
  model tests use mock transports (live-model checks are separate).

## Try it
Open the live site, start a private consultation or submit a clearly
fictional service request, and watch the classification, priority and
draft follow-up appear. Companies can register for the free one-week
trial; new companies are reviewed by the platform admin before
receiving routed requests.
