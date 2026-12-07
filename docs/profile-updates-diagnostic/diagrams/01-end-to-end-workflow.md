# Diagram 1. End-to-end workflow

This is the overview used by Diagrams 2–5. The letter/number IDs are stable cross-references: each detailed diagram names the overview boxes it expands.

```mermaid
flowchart TD
    A[CLI entry: __main__ → app.main] --> B[ProfileUpdatesWorkflow.run]
    B --> C[Stage submissions and Salesforce context]
    C --> D[Publish session: profile_updates.csv + review_queue.json]
    D --> E[Prepare captured submissions]
    E --> E1{Blank submission Account?}
    E1 -->|yes| E2[Resolve Account, restage exact IDs, verify]
    E2 --> E3{verified?}
    E3 -->|no / exception| X[Setup failed; raise; session artifacts remain]
    E3 -->|yes| F
    E1 -->|no| F[Create, reuse, and link Cases]
    F --> F1{Case service failures?}
    F1 -->|yes| X
    F1 -->|no| G[Restage captured IDs; refresh CSV and queue]
    G --> H[Interactive review of Case batches]
    H --> I{Blockers or unsafe setup?}
    I -->|yes| J[Block or defer; keep Case pending; record outcomes]
    I -->|no| K[Review work by phase]
    K --> K1[Contact identity and fields]
    K1 --> K2[Account fields]
    K2 --> K3[Role identity and Account Contact Relationships]
    K3 --> K4[Requests, comments, and special handling]
    K4 --> K5[Prepare response emails; operator confirms sending]
    K5 --> K6[Portal User provisioning or deferral]
    K6 --> L{Closure requirements met?}
    L -->|no| M[Leave Case pending]
    L -->|yes| N[Set Case closed]
    N --> O[Persist queue, audit JSONL, response_emails.txt]
    J --> O
    M --> O
    O --> P[Resume by exact session ID]
```

## Detailed diagram map

| Detailed diagram | Overview boxes expanded |
|---|---|
| [Diagram 2. Staging and queue construction](02-staging-and-queue-construction.md) | C–D |
| [Diagram 3. Interactive review and queue transitions](03-interactive-review-and-queue-transitions.md) | H–K and O |
| [Diagram 4. Contact, Account, and role processing](04-contact-account-and-role-processing.md) | K (K1–K4) |
| [Diagram 5. Communication and Case closure](05-communication-and-case-closure.md) | K5–O |
