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
