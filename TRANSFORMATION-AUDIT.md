# Saudi Business AI — Transformation Audit (local, 2027-01-01)

Production was not changed. Baseline: 237 tests passed before this stage.
Backup: `../saudi-business-ai-backup-orchestration-20270101.tgz`
(SHA-256 `a0a82c9ed653059075ea293ec160491109adb6e865aec769fb507603db268309`).

## Inventory and classification
| Capability | Status | Evidence |
|---|---|---|
| Trilingual site, customer/company/admin portals | Fully implemented and verified locally | `app.py`, existing tests |
| Lead intake, consent, specialty/city distribution max 3 | Fully implemented and verified locally | `app.py`, `tenancy.py` |
| AI assistant/consultation | Implemented; production provider not re-verified in this local stage | `ai_service.py`; Groq gates/fallback |
| Automation Studio | Partially implemented | Manual rules only; no scheduler/external actions (`platform_features.py`) |
| Business Intelligence | Partially implemented | Real owner-scoped metrics; limited filters/export |
| Document Intelligence | Partially implemented | TXT/MD/text-PDF; no OCR/DOCX/images |
| Developer Portal | Partially implemented | Hashed keys, read-only summary scope |
| Subscriptions/manual invoices | Implemented locally | `tenancy.py`; approved 149/349/799 SAR |
| Moyasar | Not activated | Code/fake provider exist; no merchant/Sandbox proof, no real payment |
| Escalation email | Not activated | SMTP sender unverified |
| Orchestration/agents before stage | Not implemented | Added additively in `orchestration.py` |
| Commercial/legal readiness | Not verified | CR, VAT/ZATCA, PDPL and contracts remain open |

## Architecture findings
Single FastAPI/Vercel function; server-rendered HTML/CSS/JS; Neon PostgreSQL
in production and SQLite locally; lazy additive schema initialization;
signed sessions; PBKDF2 passwords; owner/tenant checks server-side;
provider abstraction with labelled fallback. Main debt: very large `app.py`,
in-memory rate limits/counters, no background queue, limited document types,
no shared-store observability, and production secrets/backup restore not
verified in this stage.
