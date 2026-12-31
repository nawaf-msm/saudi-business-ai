# Agent Design

`orchestration.py` is an additive layer; existing lead, tenancy, payment and
tool logic remains authoritative.

Agents: Request Analyst (existing analyzer + structured context),
Engineering Intelligence (deterministic domain/missing-spec/SOW draft),
Business Analyst (RFQ facts in task context), Provider Matching
(deterministic eligibility/scoring/explanations), Workflow Execution
(approved internal action only), Follow-up (internal schedule/draft only).
No agent sends external messages or payments. Document/request text is
untrusted data; injection patterns are flagged, never obeyed.

Task states: received → analyzing → clarification_required/planning →
awaiting_approval → executing → completed, with failed/canceled and bounded
retry. Tasks, approvals and hash-chained events persist in the database.
Idempotency is unique per owner/key; approval replay is idempotent.

Version `orchestration-1.1.0` adds owner-scoped enterprise knowledge:
entries carry title, body, source URL and tags; deterministic keyword
retrieval cites only the task owner's entries, marks retrieved text as
untrusted evidence, and supports deletion. This is not semantic/vector
search and does not claim embedding quality. Agent/prompt versions are
recorded in each new task context.

The admin operations view filters by status, owner type, agent, error
and date; reports measured completion/failure/clarification rates,
attempts, completion duration, error categories, overdue tasks and the
pending approval queue without request text. Token usage and AI cost
remain `null` because the provider layer does not yet return trustworthy
usage accounting.
