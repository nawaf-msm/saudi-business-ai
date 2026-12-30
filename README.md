# Saudi Business AI — Smart Lead Management & Follow-up Agent

A zero-cost, local-first MVP for small businesses, engineering contractors, and telecommunications service providers in Saudi Arabia.

## What it does

- Captures customer enquiries through a simple Arabic dashboard.
- Classifies enquiries using transparent keyword rules (Telecommunications, Maintenance, Construction, Other).
- Flags urgent requests using urgency keywords.
- Drafts an Arabic follow-up message for human review.
- Tracks lead status: New, In Progress, Waiting, Closed.
- Exports lead data to CSV.
- Stores data locally in SQLite.

> This MVP does not send messages, make calls, or contact customers. Follow-up messages are drafts only. Classification is rule-based in v0.1; it is not represented as a trained or generative AI model.

## Run locally

Requires Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Open:

- Dashboard: http://127.0.0.1:8000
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
