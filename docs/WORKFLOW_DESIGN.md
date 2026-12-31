# Workflow Design

```mermaid
flowchart LR
 A[Authenticated request] --> B[Request Analyst]
 B -->|missing data| C[Clarification]
 C --> B
 B --> D[Engineering + RFQ]
 D --> E[Explainable matching]
 E --> F[Human approval]
 F -->|reject| G[Canceled]
 F -->|approve| H[Internal execution]
 H --> I[Verified result + internal follow-up]
```

If a consented lead is linked, execution delegates to the existing
`tenancy.distribute_lead` consent/eligibility/max-3 rules. Otherwise it
creates only an internal workflow record. External communication and
payment require separate future integrations and approvals.
