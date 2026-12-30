# Saudi Business AI — Cloud Readiness Final Report (local stages)

Date: 2026-12-31. Scope completed locally without publishing:
documentation, security/privacy audit, performance/operations checks,
domain/identity preparation. Cloud Preview/Neon test, Moyasar Sandbox,
SMTP sender, and domain purchase remain browser/account steps.

## Pricing (unchanged, founder-approved)
Starter SAR 149/mo (1,490/yr), Business SAR 349/mo (3,490/yr),
Enterprise SAR 799/mo (7,990/yr), annual = 10 months, 1-week trial.
README corrected to approved/active; VAT treatment undecided/disclosed.
Revenue = company subscriptions only; **no commission** decided.

## Documentation added
- `POLICIES.md`: business model, subscription/cancellation/refund,
  complaints, company-agreement summary, privacy/PDPL posture.
- README honest-limits corrected (plans approved/active).

## Security & privacy audit (evidence: 214 tests incl. isolation)
- Tenant isolation server-side: company sees only assigned requests;
  cross-company ID → 404; admin APIs → 403 for companies/customers.
- Sessions signed, role/ID validated; random secret if unset (set
  SESSION_SECRET in Production); pbkdf2 password hashing.
- CSRF: cross-site writes with session cookie rejected; security
  headers/HSTS; XSS escaping in dashboards; CSV injection neutralized.
- SQL via parameterized queries; rate limits on intake/login/register/
  uploads/API keys; honeypot; upload size/type limits; API keys stored
  SHA-256 only, shown once, revocable/expirable.
- Webhooks: secret-token constant-time compare, server re-fetch,
  amount/currency/company/cycle matching, idempotent cycles, forged/
  duplicate/old events rejected (simulator-proven; Sandbox pending).
- Price tampering: checkout price from server DB only.
- Secrets: upload set scanned clean (one fake test secret); .gitignore
  blocks env/keys/DB/backups. **Git-history scan not completed** —
  clone + gitleaks still required; if a secret is found, stop, do not
  rewrite history without founder approval.
- PDPL: consent recorded (text/version/time), consultations private,
  Groq/Vercel/Neon cross-border processing disclosed, deletion/
  correction/withdrawal via admin email until self-service ships.
  **No PDPL/ZATCA/licence compliance is claimed**; Saudi legal review,
  retention schedule, and transfer assessment are launch blockers.

## Performance & operations (local)
- New `tests/test_performance_local.py`: health/homepage latency
  (median < 2s local), 20 concurrent health requests all 200,
  bad input → 4xx not 500, unknown route 404, unauthenticated 401/403.
- Full suite: **214 passed, 0 failed** (34s, 3 deprecation warnings).
- Lead saved before analysis; AI outage → labelled fallback, no loss.
- Rollback: redeploy previous Vercel deployment / revert commit;
  local backups: docs-security archive sha256
  b0b5585163a592e2c36a78214e241c19517f6a5c663c5528d766d2338f0ae398,
  plus Gate 1 project+DB backups. Neon backup/restore test pending
  Preview branch (browser step).
- Monitoring to wire at Preview: health, Groq fallback rate, webhook
  failures, past_due count, login failures, DB errors.

## Domain & identity
- Candidates checked by DNS (no NS records returned — suggestive only,
  **not proof of availability**; registrar check required):
  saudibusinessai.sa, saudibusiness.ai, sbaitech.sa,
  saudibizai.com, saudibusinessai.com.
- Recommendation: saudibusinessai.sa (Saudi identity) if available at
  acceptable price; purchase/connection needs founder approval + payment.
- Identity: Saudi Business AI, Premium Dark navy/emerald→blue system,
  founder signature المهندس نواف محمد سعد، مؤسس Saudi Business AI,
  admin email saudi-business-ai@muse.ai; WhatsApp/email complaints only.

## Expected monthly costs (launch volume)
- Vercel Hobby + Neon free + Groq free (~100 req/day): SAR 0.
- Groq paid overflow ≈ SAR 0.014/request (Qwen preview pricing).
- Domain ≈ SAR 50–150/yr (.sa varies); Moyasar fees per transaction
  once merchant account active; SMTP free tier until volume grows.

## Risks / blockers before official public launch
1. Moyasar Sandbox real proof + merchant activation + mada renewal
   confirmation; no live collection before that.
2. SMTP sender verification (Brevo link not arrived) — escalation
   email not yet sending in production.
3. Neon test branch + Preview env separation + migration/restore test.
4. Git-history secret scan; production SESSION_SECRET confirmation.
5. Saudi legal/accounting review: entity, PDPL, VAT/ZATCA, contracts.
6. Groq preview model withdrawal risk; free-tier cap at scale.
7. First real company onboarding; domain purchase decision.
