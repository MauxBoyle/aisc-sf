# Diagram 3. Interactive review and queue transitions

**Expands Diagram 1 overview boxes H–K and O:** select Case batches, handle blockers, review work, transition queue items, and persist the outcome files.

```mermaid
flowchart TD
    H[Load session queue and review Case batches] --> I{Batch blocked or unsafe?}
    I -->|yes| J[Keep batch / Case pending; record applicable outcome]
    I -->|no| K[Run Contact, Account, role, request, and provisioning phases]
    K --> ITEM{Proposal review path?}
    ITEM -->|standard proposal| INPROG[Mark queue change in_progress]
    INPROG --> DECIDE[Display values and ask for decision]
    DECIDE --> APPLY[Apply and verify Salesforce write]
    DECIDE --> MANUAL[Verify operator-entered Salesforce value]
    DECIDE --> REJECT[Record rejected / no-write decision]
    APPLY --> DONE[Audit outcome; mark queue completed]
    MANUAL --> DONE
    REJECT --> DONE
    ITEM -->|operator-only Account field| HANDOFF[Record operator handoff; no decision prompt]
    HANDOFF --> BLOCK[Mark matching queue item blocked]
    DONE --> SNAP[Recompute parent states and next item]
    BLOCK --> SNAP
    SNAP --> SUMMARY[CLI count includes pending + in_progress only]
    J --> O[Persist review_queue.json, review_audit.jsonl, response_emails.txt]
    SUMMARY --> O
```

## C&C Organix branch

For a changed operator-only Company Name, Diagram 4 shows the field-level branch and its exact queue disposition. The CLI pending count can drop because blocked is excluded from its count; the proposal remains in `review_queue.json` as blocked with outcome `handed off to operator`.
