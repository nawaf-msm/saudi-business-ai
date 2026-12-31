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
