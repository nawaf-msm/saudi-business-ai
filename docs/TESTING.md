# Testing

Run `.venv/bin/python -m pytest -q`. Baseline before orchestration:
237 passed. `tests/test_orchestration.py` covers lifecycle, clarification,
approval/rejection, idempotency, tenant isolation, explainable matching,
hash-chain tamper detection, prompt-injection flagging, admin operations,
workspace auth, unchanged prices and `tests/fixtures/agent_evaluation.json`.
No real payment or external AI call is made by these tests.
`tests/test_agent_operations_knowledge.py` covers knowledge tenant
isolation, source validation, citation, deletion, operations filters,
measured metrics, approval-queue minimization, unknown token/cost
fields, admin authorization and workspace controls.

`tests/test_agent_reliability.py` covers deferred jobs, admin worker
authorization, tool traceability/redaction, expired-lease recovery,
transient retry, dead letter, analyzer timeout, cancellation, approval
bypass, unauthorized tools, malicious owner knowledge, measurable
evaluation, operations job/tool metrics and the complete labeled
engineering workflow through internal follow-up. No external message,
real payment or external AI call is made.

`tests/test_platform_operations.py` covers event routing/deduplication/
redaction, autonomy caps, pause behavior, control audit, command-center
authorization (anonymous/company denied, admin allowed, AR/EN), real
lead-intake event recording, redesign identity and unchanged prices.
