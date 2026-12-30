# Saudi Business AI — Policies (draft for legal review)

Status: operational draft, **not legal advice and not a compliance claim**.
Saudi legal/accounting review is required before public commercial launch.
Founder: المهندس نواف محمد سعد، مؤسس Saudi Business AI.
Admin email: saudi-business-ai@muse.ai. WhatsApp/email are for complaints
and suggestions only; service requests and consultations happen in-platform.

## Business model (decided)
- Customers/visitors: free. Consultations are private and never shared
  with companies or auto-converted into service requests.
- Service/complaint requests are AI-analyzed and routed to suitable
  companies only with explicit recorded customer consent (max 3;
  directed complaints only to the named company).
- Revenue: **company subscriptions only** at this stage.
  Starter SAR 149/mo, Business SAR 349/mo, Enterprise SAR 799/mo
  (annual = 10× monthly; one-week free trial). Prices approved/active.
- **No commission** on service value and no holding customer service
  money on behalf of companies. Any future commission requires a
  separate founder decision plus Saudi regulatory/legal review first.
- VAT included-or-added is undecided; disclose the final treatment
  before any sale. No electronic collection until Moyasar Sandbox
  proof, merchant activation, entity/tax/ZATCA setup are complete.

## Subscription, cancellation, refund
- Subscription starts on verified collection (webhook + server re-fetch),
  never on browser return alone. Renewal failure → past_due; routing
  stops except an admin-approved grace period.
- Cancelling renewal keeps access/routing until the paid period ends,
  then expires. No access is removed mid-paid-period for cancellation.
- Refund requests: company requests in-platform; platform admin reviews
  and approves/rejects with reason; approved refunds execute through
  the payment provider (partial then remaining-full supported, never
  above the collected remainder, never duplicated). Refund does not
  auto-reactivate or extend a subscription. Records are append-only.
- Plan limits (requests/users/cities/specialties) are enforced
  server-side; expired/suspended/paused companies receive no new
  requests but keep access to previously assigned ones.

## Complaints
- Complaints about a specific company go only to that company with
  customer consent; never sold to competitors.
- Platform complaints/suggestions: in-platform form, WhatsApp, or
  admin email. Target acknowledgement: next business day (operational
  target, not a contractual SLA until legal review).
- Escalations from the AI assistant create a private internal follow-up
  for platform admin only, with email notification when SMTP is live.

## Company agreement (summary for contract drafting)
- Company must be approved by platform admin before receiving requests;
  profile, specialties, and cities must be accurate.
- Customer data received via the platform may be used only to serve
  that request; no resale, no bulk export for unrelated marketing.
- Company must accept/reject explicitly; arrival notification is not
  acceptance. Response quality/speed affect routing fairness ranking.
- Platform is a technical intermediary: it does not guarantee request
  volume, conversion, or the quality of company service delivery.
- Suspension for misuse, data leakage, or non-response; audit log kept.

## Privacy / PDPL posture (no compliance claim)
- Consent text/version/time recorded for sharing; consultation content
  is private; fallback analysis is labelled, never presented as AI.
- Request text may be processed by Groq (cloud) and hosted on
  Vercel/Neon outside Saudi Arabia — disclosed in privacy text;
  cross-border transfer assessment is a legal-review item.
- Data-subject rights workflow (access/correction/deletion/consent
  withdrawal) is handled via admin email until self-service deletion
  ships; retention periods must be set in legal review.
