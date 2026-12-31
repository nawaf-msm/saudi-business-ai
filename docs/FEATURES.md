# Saudi Business AI — Feature Status

> Honest status as audited from code + project records on 2026-12-31.
> Categories: **Completed** (implemented and available),
> **Experimental** (implemented with explicit limits),
> **Not activated** (code exists, external activation pending),
> **Planned** (not implemented). Nothing below claims customers,
> partners or integrations that do not exist.

## Completed — available now
| Feature | Notes |
|---|---|
| Trilingual public site (AR RTL default / EN / Simplified Chinese) | Language persisted; home, privacy, terms, contact, robots/sitemap |
| Smart Lead Management | Intake saved before analysis; category, priority, extraction, missing-info, multi-intent tasks, draft reply (human approval, never auto-sent) |
| Consent-based distribution | Specialty + city matching, max 3 companies, directed complaints only to named company, plan limits enforced server-side |
| AI Assistant / private consultation | Chat + streaming, reliability-checked answers; unreliable answers create private internal follow-ups, never distributed |
| Company portal | Registration (starts `pending`, admin approval), profile, dashboard, notifications, assigned-lead processing/responding |
| Customer portal | Registration/login, own-request tracking (`/customer/requests`) |
| Platform admin | Companies, leads, subscriptions, plans, manual invoices, audit log, stats, CSV export, consultation follow-ups, redistribution |
| Plans & trial (approved prices) | Starter SAR 149/mo (1,490/yr), Business 349 (3,490), Enterprise 799 (7,990); annual = 10 monthly payments; 7-day free trial. VAT inclusion undecided |
| Manual subscriptions/invoices | Admin-recorded billing, invoice PDFs, subscription history, cancel-renewal |
| Automation Studio (`/automation-studio`) | Saved owner-scoped rules (field/operator/action), manual run on visible leads |
| Business Intelligence (`/business-intelligence`) | Metrics/charts from the owner's actual request data |
| Document Intelligence (`/document-intelligence`) | Text / TXT / MD / text-PDF analysis (≤2 MB), stored privately, owner-scoped |
| Developer Portal (`/developer-portal`) | Hashed API keys (shown once), docs, read-only `read:summary` API (`/api/developer/v1/ping`, `/summary`) |
| AI provider layer | Groq in production (explicit opt-in gates + daily cap), Ollama/Qwen3:8B locally, labelled keyword fallback (`is_ai=false`) |

## Experimental — implemented with explicit limits
| Feature | Limit |
|---|---|
| Production AI model | Groq preview model on free tier (~100 req/day); may change/be withdrawn; daily cap + labelled fallback keep intake working |
| Automation Studio | Manual trigger only; actions limited to notify / mark contacted / add note; no external actions or scheduling |
| Business Intelligence | No export and no advanced filters yet |
| Document Intelligence | No OCR, no Word/image support; scanned PDFs are rejected with an explicit message |
| Developer API | Read-only summary scope only; no broader scopes, per-key rate tiers or outbound webhooks |
| Rate limiting / AI daily cap | In-memory, best-effort across serverless instances |
| Keyword fallback | Deterministic classification only — always labelled `source="fallback_keyword"`, `is_ai=false`, with `fallback_reason`; it is not AI |

## Not activated — code exists, activation pending
| Item | Blocker |
|---|---|
| **Moyasar electronic payment** | **Not live.** No merchant account/keys; Sandbox registration blocked (Cloudflare verification), Sandbox proof pending; checkout fails closed. Live keys only after entity/tax setup + founder approval |
| Escalation e-mail (Brevo/SMTP) | Sender verification pending; `SMTP_*` unset in production; API honestly returns `not_configured` |
| Commercial launch | No commercial registration yet; VAT/ZATCA/PDPL/legal review, domain purchase and first-company onboarding outstanding. Cloud-available ≠ commercially launched |
| Referral commissions | Mentioned by founder as intended model, but **not implemented** and `POLICIES.md` currently states subscriptions-only/no commission — must be decided and legally structured before any advertising or implementation |

## Planned — not implemented
- Moyasar Sandbox proof, then (after approvals) live payment activation.
- Verified e-mail sender with SPF/DKIM/DMARC on a purchased domain.
- OCR / Word / image document support; BI export and advanced filters.
- Scheduled/external automation actions; broader developer-API scopes,
  per-key limits and webhooks.
- Engineering & Network AI product line; expanded AI Lab experiments.
- Shared-store rate limiting, background job queue, DB restore drills
  and full Git-history secret scan (hardening backlog).

## Explicit non-features (by design)
- No automatic messages to customers — drafts only, human approval.
- No distribution of private consultations to companies.
- No sale/sharing of customer data for marketing; companies may use
  received data only to serve that request.
- No fake AI: fallback output is labelled and never presented as AI.
