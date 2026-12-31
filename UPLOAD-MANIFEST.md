# GitHub upload manifest — Phase 10 local completion

Upload exactly these files to https://github.com/nawaf-msm/saudi-business-ai
(same relative paths). Nothing else from the local folder.

## Code
- `app.py`
- `ai_service.py` (unchanged in Phase 10; upload only if repo copy differs)
- `tenancy.py`
- `payments.py`
- `ui_design.py` (Premium Dark design system)
- `platform_features.py` (Automation Studio, BI, Document Intelligence, Developer Portal)
- `api/index.py`
- `requirements.txt`
- `vercel.json`
- `.gitignore`
- `.env.example` (names/placeholders only, no real values)
- `LICENSE`

## Fonts (invoice PDF, embedded subsets + licence)
- `assets/fonts/NotoSansArabic-Subset.ttf`
- `assets/fonts/NotoSans-Subset.ttf`
- `assets/fonts/NotoSansCJK-Subset.ttf`
- `assets/fonts/LICENSE-NOTO.txt`

## Tests
- `tests/test_403_fix.py`
- `tests/test_available_now_tools.py`
- `tests/test_ai_service.py`
- `tests/test_app.py`
- `tests/test_cloud_launch.py`
- `tests/test_company_dashboard.py`
- `tests/test_company_registration.py`
- `tests/test_consent_city.py`
- `tests/test_customer_summary.py`
- `tests/test_diagnostics.py`
- `tests/test_groq.py`
- `tests/test_homepage_flows.py`
- `tests/test_handover_fixes.py`
- `tests/test_payments.py`
- `tests/test_phase10_gate1.py`
- `tests/test_phase10_local.py`
- `tests/test_premium_dark_ui.py`
- `tests/test_design_patterns.py`
- `tests/test_phase5_gaps.py`
- `tests/test_phase9_review.py`
- `tests/test_platform_admin.py`
- `tests/test_prelaunch.py`
- `tests/test_providers.py`
- `tests/test_site_assistant.py`
- `tests/test_chat_assistant_e2e.py`
- `tests/test_smart_distribution.py`
- `tests/test_subscriptions_billing.py`
- `tests/test_tenancy.py`
- `tests/test_visits.py`
- `tests/test_performance_local.py`
- `tests/test_preview_init.py`

## Documentation
- `README.md`
- `CLOUD-LAUNCH.md`
- `PHASE10-GATE1.md`
- `PHASE10-LOCAL.md`
- `UPLOAD-MANIFEST.md`
- `POLICIES.md`
- `CLOUD-GATE1-AUDIT.md`
- `CLOUD-FINAL-REPORT.md`
- `DESIGN-PATTERNS.md`

## Never upload
`.env` or any `.env.*` except `.env.example`; `leads.db` or any
`*.db`/`*.sqlite*`; `*.bak`/`*.bak-*`; `*-backup-*/` folders;
`.venv/`; `__pycache__/`; `.pytest_cache/`; keys (`*.key`, `*.pem`,
`credentials*.json`); dumps/exports (`*.dump`, `*.sql.gz`);
`uploads/`; any file containing a real key, password or customer data.
`.gitignore` already blocks all of these.
