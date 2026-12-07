# Diagram 4. Contact, Account, and role processing

**Expands Diagram 1 overview box K (K1–K4):** resolve Contact identity and fields, process Account proposals, review role links, and record submitted requests.

```mermaid
flowchart TD
    K1[Contact identity and submitted fields] --> IDENT{Identity ambiguous, duplicate, or missing?}
    IDENT -->|yes| RECOVER[Resolve manually, recover, or hand off]
    IDENT -->|no| RECON[Reconcile submitted Contact values]
    RECOVER --> CFIELD[Review Contact fields]
    RECON --> CFIELD
    CFIELD --> CWRITE[Create/update or record no-write outcome]
    CWRITE --> K2[Account Updates]
    K2 --> ACC{Submitted Account proposal?}
    ACC -->|operator-only field| READ[Read current Salesforce value]
    READ --> SAME{Current equals proposal?}
    SAME -->|yes| NOOP[Audit no-op; mark queue item completed]
    SAME -->|no| NAME{Proposal is Account.Name?}
    NAME -->|yes| MSG[Build “Company Name change requires operator review.”]
    NAME -->|no| OTHER[Build the field-specific operator-review handoff]
    MSG --> WARN[Display warning]
    WARN --> HANDOFF[_record_handoff; no decision prompt]
    OTHER --> HANDOFF
    HANDOFF --> AUDIT[_append_audit → HANDED_OFF]
    AUDIT --> BLOCK[Transition Account.Name queue item: pending → blocked]
    BLOCK --> COUNT[CLI pending count decreases; item is not completed]
    COUNT --> K3[Role identity and Account Contact Relationships]
    ACC -->|ordinary review path| DECISION[Show current/proposed values; ask decision]
    DECISION --> ACCOUNTWRITE[Apply, manually verify, reject, or fail]
    ACCOUNTWRITE --> K3
    K3 --> ROLE[Resolve role identity and assignments]
    ROLE --> K4[Record free-text comments / requests separately]
```

For the reported C&C Organix case, the operator-only Name branch skips the generic value comparison and decision prompt after the initial read. `_record_handoff` sets Case-pending state for an ordinary non-future name change. It does not read back a later manual edit or record it as verified.

The comment path is independent: it is a separate `request_item` attached to the source submission. The addressed/handed-off question and free-text result apply to that request item, not to the Account.Name queue item. See [Diagram 5](05-communication-and-case-closure.md) for how that result enters communication and Case closure.
