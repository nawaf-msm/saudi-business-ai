# Platform Operations Orchestrator

`platform_ops.py` is an additive operations layer over the existing
business application. It does not bypass application services,
authorization, approval gates or billing rules.

## Agents and limits

| Agent | Responsibility | Max autonomy |
|---|---|---:|
| Platform Supervisor | Health, exceptions, summaries, escalation | 2 Prepare |
| Customer Operations | Incomplete/stalled requests, clarification readiness | 2 |
| Provider Operations | Onboarding gaps and verification flags | 2 |
| Request & Project | Stages, overdue work, inconsistencies | 2 |
| Workflow & Automation | Approved internal jobs and failure escalation | 3 Execute approved |
| Quality & Compliance | Approval completeness and audit findings | 1 Recommend |
| Knowledge & Documentation | Freshness and evidence metadata | 1 |
| Finance Operations Assistant | Read-only billing inconsistency flags | 1 |

Autonomy: 0 Observe, 1 Recommend, 2 Prepare, 3 Execute approved,
4 Restricted human-only. No agent is configured at level 4. Agents
never charge, refund, delete accounts, change permissions, alter
entitlements or send external messages.

## Events

Validated events are routed to one agent and deduplicated by a hashed
idempotency key in `platform_events`: customer/provider registration,
business request, missing information, status change, approval
submitted/rejected, task failure, provider verification, subscription
state, scheduled follow-up, operational exception and knowledge update.
Real intake, registration, agent-task, approval-rejection and knowledge
flows record events. Summaries and payloads are redacted for secrets,
email addresses and Saudi mobile numbers.

## Controls and audit

Platform administrators use `/admin/operations` (Arabic/English) or:

- `GET /api/admin/platform-operations`
- `POST /api/admin/platform-operations/agents/{agent}/control`
- `POST /api/admin/platform-operations/events`

Pause/resume, autonomy level (capped per agent) and disabled-tool
configuration are stored in `agent_controls`; every change is written
to `platform_ops_audit` with actor, before/after state and timestamp.
Paused agents record events as `paused` instead of recommending action.

## Measured data and limits

The snapshot counts real leads, companies, customers, agent
tasks/jobs/tool calls, approvals, stalled tasks, subscriptions,
invoices and knowledge items. Token usage and AI cost remain `null`
until reliable provider accounting exists. Deferred jobs still need a
persistent worker or authenticated scheduled invocation in production;
serverless alone does not guarantee a continuously running worker.
