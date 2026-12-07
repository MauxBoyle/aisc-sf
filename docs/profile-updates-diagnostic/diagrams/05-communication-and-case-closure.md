# Diagram 5. Communication and Case closure

**Expands Diagram 1 overview boxes K5–O:** Portal User handling, request acknowledgments, response emails, Case closure checks, and persisted artifacts.

```mermaid
flowchart TD
    K4[Open comment / request items from Diagram 4] --> REQUEST[Review each open request item]
    REQUEST --> ASK[Ask addressed or handed off]
    ASK --> TEXT[Require nonblank free-text result]
    TEXT --> REQOUT[Audit request result; complete request queue item]
    REQOUT --> K5[Prepare response email text]
    K5 --> SENT{Operator confirms sent?}
    SENT -->|no| UNSENT[all_sent = false; handoff recorded]
    SENT -->|yes| CONFIRMED[Record email sent outcome]
    CONFIRMED --> PLAN{Future-change plan required?}
    UNSENT --> PLAN
    PLAN -->|yes, not sent| PENDINGPLAN[all_sent = false]
    PLAN -->|no / sent| RECIPIENT[Check response recipient availability]
    PENDINGPLAN --> RECIPIENT
    RECIPIENT -->|missing for successful work| MISSING[all_sent = false]
    RECIPIENT -->|available| K6[Portal User provisioning / deferral when eligible]
    MISSING --> K6
    K6 --> FLAGS[Check _case_pending]
    FLAGS -->|true or all_sent false| KEEP[Set Case Pending]
    FLAGS -->|false and all_sent true| CLOSE[Set Case Closed]
    KEEP --> O[Persist queue, audit JSONL, response_emails.txt]
    CLOSE --> O
```

An unresolved request can also prevent its source Profile Change record from closing. A handed-off request sets `_case_pending=True`; an addressed request records completion without that flag. The final Case status is separate from the Account Name queue status.
