# Threat Model (orchestration layer)

Assets: task text/context, provider matches, approvals, audit events.
Threats/controls: cross-tenant access (owner checks, 404), duplicate
execution (idempotency + approval state), prompt injection (untrusted-data
flag, deterministic tools), forged approval (authenticated owner/admin),
audit tampering (SHA-256 hash chain), provider invention (database-only
matching), unsafe external action (none implemented), secret leakage
(no keys in task context/events). Residual risks: in-memory rate limits,
no malware scanning/OCR/DOCX, no background worker, production backup and
secret configuration not verified locally.
