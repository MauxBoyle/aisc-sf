# Profile Updates workflow diagnosis

**Scope:** read-only implementation review, based on repository code. This document does not assert that intended behavior described in comments or docs is actual runtime behavior. Line references refer to the source tree at the time of review and may move as code changes.

## Evidence and limits

Production path is `ProfileUpdatesWorkflow.run` → staging session publication → `prepare` → `review`, in `src/aisc_salesforce/process_profile_updates.py:461-524`. The compatibility branches in `run` are separate legacy paths. Discovery and Case work is in `ProfileUpdateService.run` (`profile_updates.py:162-240`); row building is in `ProfileUpdateStagingService.stage` (`stage_profile_updates.py:167+`); queue modeling and persistence are in `review_queue.py` and the workflow methods that load and transition it.

The descriptions below are verified from code inspection. Where a particular side effect could not be confirmed from the visible control flow, it is labeled unresolved rather than inferred. The review did not execute the production workflow or connect to Salesforce.

## 1. Diagram set

Each diagram is a separate Markdown file with its own Mermaid source. Diagram 1 is the shared end-to-end overview; the remaining files name the overview box IDs they expand.

| Diagram | File | Expands overview boxes |
|---|---|---|
| 1. End-to-end workflow | [01-end-to-end-workflow.md](diagrams/01-end-to-end-workflow.md) | Overview / index |
| 2. Staging and queue construction | [02-staging-and-queue-construction.md](diagrams/02-staging-and-queue-construction.md) | C–D |
| 3. Interactive review and queue transitions | [03-interactive-review-and-queue-transitions.md](diagrams/03-interactive-review-and-queue-transitions.md) | H–K and O |
| 4. Contact, Account, and role processing | [04-contact-account-and-role-processing.md](diagrams/04-contact-account-and-role-processing.md) | K (K1–K4) |
| 5. Communication and Case closure | [05-communication-and-case-closure.md](diagrams/05-communication-and-case-closure.md) | K5–O |

The C&C Organix Account handoff path is detailed in Diagram 4. The state transition table and code evidence for that case remain in section 8 below.

`run` uses stage → prepare → review on the default production writer (`process_profile_updates.py:461-523`). Staging writes artifacts through `publish_staging_session`; preparation and review load the same session and use exact captured source IDs (`process_profile_updates.py:524+`). Case discovery/creation/reuse, subject linking, and submitter Contact assignment are in `profile_updates.py:162-240, 341-480`; source submissions are queried with `Status__c = New` (`profile_updates.py:162+`). Staging merges source records and Key/Roles data in `stage_profile_updates.py:167-350, 781-854`; it also builds Case matching and contact resolution context (`stage_profile_updates.py:501-552, 634-780`).

## 2. Detailed stage maps

### Queue and review lifecycle

Queue statuses are `pending`, `in_progress`, `blocked`, `completed`, `failed`, and `stopped_early`; workflow phases are `setup`, `contact`, `account`, and `role_link` (`review_queue.py:28-45`). A change is reviewable only while pending and without blockers (`review_queue.py:97-99`). Parent status is derived from child statuses and blockers (`review_queue.py:1374-1392`). The review engine transitions proposals and writes queue snapshots (`process_profile_updates.py:6499-6676, 7130-7196`).

### Contact, Account, roles, and request handling

Contact reconciliation is centered on `_reconcile_contact_fields` and identity review helpers (`process_profile_updates.py:2834+, 3811+, 3885+`). Account review begins at `_review_account_proposals` (`5924+`); generic proposal and decision handling is `_review_proposal` / `_review_decision` (`6499-6676`). Operator-only Account field classification is `_operator_only_account_field` (`7606+`); specific behavior must be read with the decision code, since classification alone does not imply a Salesforce write. Role definitions are in `account_roles.py`; staged role merging/resolution is `stage_profile_updates.py:835-966`; role processing and relationship writes are in `process_profile_updates.py` around the role review helpers and Salesforce calls. Request queue items are collected/reviewed at `process_profile_updates.py:4699-4819, 4746+`.

### Communication, closure, and interruption

The Case closure decision distinguishes pending work and unsent/unconfirmed response email (`process_profile_updates.py:4384-4556`). Operator interruption and Case-pending recovery paths are at `process_profile_updates.py:6935-6974`; batch outcome/handoff persistence is around `7006-7196`. Portal provisioning is handled by `_provision...` helpers around `4845-4974`; its service and outcomes are in `participant_user_provisioning.py:84-120, 108+`. Exact retry safety depends on whether a write completed before an exception and whether audit persistence followed it.

## 3. State transitions and queue removal

| State/outcome | Meaning in implementation | Trigger / function | Prompt? | Salesforce write / verification | Durable evidence |
|---|---|---|---|---|---|
| `pending` | Work eligible if no blockers | Queue builder and `_parent_status` (`review_queue.py:97-99, 1374+`) | Not by itself | No | `review_queue.json` |
| `in_progress` | Setup or change currently being attempted | `prepare`, `_review_decision`, transition helpers (`process_profile_updates.py:556+, 6563+`) | Sometimes | Depends on subsequent branch | Queue snapshot |
| `completed` | Queue item resolved; not proof every proposed value was written | `_transition_proposal`, request outcomes, setup transitions | Branch dependent | Could be write, manual acknowledgement, or no-op; inspect outcome | Queue + `review_audit.jsonl` where audit emitted |
| `blocked` | Unsafe or unresolved work | blockers, `_defer_parent_batch`, handoff paths | Usually explains/acknowledges, not uniformly | Usually no attempted write for blocked item | Queue, audit/handoff |
| `failed` | Exception or failed attempt | setup exception handlers and per-change handling | Not necessarily | May have partially succeeded before error | Queue/audit if persistence reached; Salesforce itself may be changed |
| `stopped_early` | Operator stopped batch/work | interruption handling (`process_profile_updates.py:6935+`) | Explicit stop path | Earlier writes can already exist | Queue and audit if persisted |
| manual/deferred outcome | Operator owns external/manual action | `_record_batch_outcome`, handoff/defer paths | Acknowledgement prompts vary | Often none by automation | Batch outcomes and audit; manual completion itself may need external evidence |
| Case pending/closed | Salesforce Case lifecycle, separate from queue | closure logic (`process_profile_updates.py:4384-4556`) | Email confirmation and other questions | Case update attempted | Salesforce Case plus audit if successful |
| participant email sent | Operator confirmation, not automatic transport | response email flow (`process_profile_updates.py:4384-4556`) | Yes | No Salesforce message send established by this flow | `response_emails.txt` and audit outcome |

**Queue item removal caveat:** queue status is derived from outcomes and can become completed without the proposed field value being applied. The strongest confirmed example to inspect is operator-only Account handling: `_operator_only_account_field` at `process_profile_updates.py:7606+`, Account decisions at `5924+`, and generic status transitions at `6555-6676`. The exact durable evidence for each branch is the emitted audit outcome plus queue outcome; manual completion does not itself verify Salesforce state. This needs operator clarification on whether “make manually” means the operator already performed the edit or merely accepts a handoff.

## 4. Operator interaction inventory

The terminal interface renders typed `ChoiceQuestion`, `FreeTextQuestion`, and `AcknowledgementQuestion` events; current/proposed values are displayed by `ScalarComparison` and mapping/contact comparison renderers (`cli_review_ui.py:60-130+`; question types in `review_ui.py:277-326`). The complete prompt call sites are numerous in `process_profile_updates.py`; notable decision groups:

| Interaction | Current/proposed context | Decisions / default | Result |
|---|---|---|---|
| Generic field proposal (`_review_proposal`, `_review_decision`) | Salesforce current and submitted proposed value | apply, make manually, reject/keep current, stop/other choices vary by question | write, manual outcome, or resolved non-write (`6499-6676`) |
| Contact identity / field conflicts | candidate identities and submitted/current field values | select candidate, retain current, manual or unresolved path | Contact assignment/update, handoff, or blocker (`2834+, 3811+, 3885+`) |
| Account proposals | current Account and staged request | automatic apply versus manual-only policy; decision prompt conditional | Salesforce update or operator-owned outcome (`5924+, 7606+`) |
| Duplicate Contact recovery | duplicate error and proposed identity | create manually / update existing Contact manually, then verify | manual step and verification prompt (`6226-6350`) |
| Parent Account hierarchy | parent/child status and conflicting values | acknowledgement of deferral | whole Case batch remains open (`5454-5536`) |
| Portal access deferral | provisioning outcome/context | acknowledgement for deferred Applicant access | deferred outcome recorded (`4845-4974`) |
| Participant email / plan | recipient and response text | confirm sent, or leave pending | sent outcome or Case remains pending (`4384-4556`) |
| Future-change task / effective-date work | Case context and requested dates | acknowledge task existence / choose plan | pending until confirmed; may alter Case notation (`6068-6138`) |
| Stop/interruption | current batch | stop/continue options at relevant prompts | stopped/pending Case (`6935-6974`) |

There are also non-interactive paths: setup discovery, Case reuse/linking, staging/merge, no-op proposals where values match, and automatic writes where policy allows. Their “decision” is code policy, not operator input. Review exact prompt choice/default text at each call site before training operators; this inventory groups prompt families, not every individual question wording.

## 5. Suspicious or inconsistent paths

1. **Queue completion can be mistaken for Salesforce completion.** `QueueStatus.COMPLETED` is a workflow status (`review_queue.py:28-36`); manual and non-write outcomes also feed transitions (`process_profile_updates.py:6555-6676, 7061-7069`). Separate reporting should be interpreted as queue resolution, not proof of field application.
2. **Operator-only Account work may leave the pending queue without application.** Inspect classifier and Account decision flow (`process_profile_updates.py:5924+, 7606+`) alongside generic completion logic (`6555-6676`). Confirm whether operator acknowledgement asserts completed manual work and where that work is independently verified.
3. **Partial writes are possible.** Contact/account/Case operations call Salesforce before later verification, audit, or queue persistence (`process_profile_updates.py:1422+, 3343+, 4102+, 6676+`). A timeout after Salesforce accepts a write can leave an ambiguous result. Re-read the target record before retry.
4. **Case preparation can partially complete before aggregate failure.** `_count_record` catches per-record errors and increments failed (`profile_updates.py:...`); preparation then raises if failures exist (`process_profile_updates.py:...`). Some Cases may already have been created or updated. Re-run is intended to reuse/match Cases, but reconcile by submission, subject, and Case first.
5. **Email confirmation is an operator assertion.** The flow generates response text and asks for confirmation; no email transport is established in the reviewed path (`process_profile_updates.py:4384-4556`). Do not treat a generated response file as proof it was sent.
6. **Manual handoff may lack external completion evidence.** Handoff summaries and audit entries establish that work was assigned, not that it was completed (`process_profile_updates.py:4560+, 7006+`).
7. **Case closure is a separate Salesforce action.** Pending responses or any pending work hold the Case open; a completed queue does not imply a closed Case (`process_profile_updates.py:4384-4556`). Reconcile open Cases after the review.
8. **Broad exceptions and interruption boundaries matter.** Review wrapper and batch resilience determine whether processing continues and what status is persisted (`process_profile_updates.py:1812-2010, 6935-6974`). An exception between a write and queue save can leave stale queue state.

## 6. Error and resume guidance

- **Connection/query failure:** setup is marked failed where the workflow catches the exception; no reliable retry guarantee exists until the Salesforce read confirms what was captured (`process_profile_updates.py:556-610, 657+`).
- **Write failure:** a rejected write should be treated as failed. A timeout/network failure can be ambiguous; inspect Salesforce before retrying because the server may have accepted it.
- **Contact/role exception:** earlier fields or relationships may have been written. Resume from the persisted queue only after reconciling Contacts, role fields, Account Contact Relationships, and audit entries for the affected batch.
- **Portal User failure:** Case work can remain pending and provisioning outcome is separately recorded. Verify User and Contact state before retry (`participant_user_provisioning.py`, `process_profile_updates.py:4845-4974`).
- **Operator quit:** use the same staging session ID; reload queue and audit. Confirm any in-progress Salesforce targets before replay (`process_profile_updates.py:524+, 6935-7196`).
- **Email not sent/unconfirmed:** response remains pending and Case should remain open; send/confirm before closure (`process_profile_updates.py:4384-4556`).
- **Open Cases:** they are not automatically equivalent to unresolved queue items; compare Case status with batch outcomes and participant communication evidence.

Safe resume is strongest for read/stage work and idempotent Case reuse. It is not safe to blindly repeat writes or user provisioning after an ambiguous timeout without a Salesforce read-back.

## 7. Existing automated coverage and gaps

Relevant suites include `tests/test_process_profile_updates.py`, `test_profile_updates.py`, `test_stage_profile_updates.py`, `test_review_queue.py`, `test_participant_user_provisioning.py`, `test_contact_resolution.py`, `test_account_roles.py`, `test_review_ui.py`, and `test_cli.py`. These cover many local rules, branch decisions, and mocked Salesforce interactions. Test names and assertions should be consulted directly for the exact branch coverage.

Obvious audit gaps to assess before implementation work: end-to-end resume after a write succeeds but audit/queue persistence fails; ambiguous network timeout after Salesforce accepts a write; operator-only Account queue completion versus confirmed manual application; partial multi-field Contact/role writes followed by exception; User create/update success with later workflow failure; generated email versus independently verified send; and reconciliation of open Case status against queue status. This diagnosis did not run tests, per the read-only review scope.

## Operator clarification needed

- Does “make manually” mean the operator already changed Salesforce, or that the operator accepts a future handoff?
- Which evidence is required before a manual item may be marked complete?
- Should participant email confirmation require evidence beyond operator acknowledgement?
- Who owns reconciliation of pending Cases and deferred Portal access, and how is that ownership recorded?
- After an ambiguous Salesforce timeout, should retry be prohibited until an explicit read-back is recorded?

## Learning path

For a beginner-friendly trace, follow one Account field through `build_review_queue` in `review_queue.py`, the Account proposal review in `process_profile_updates.py`, `_review_decision`, and the audit/queue persistence helpers. This shows how Python data objects, conditionals, exceptions, and file persistence work together.

## 8. Focused execution trace: operator-only Company Name (Case 00362882)

This section traces the current implementation for a changed Company Name. It is based on code and the reported CLI observations; no production session artifacts or Salesforce records were available for this investigation. The case-specific runtime values below are therefore the reported inputs, not independently verified values read from this repository.

### Staging and queue entry

`ProfileUpdateStagingService.stage` stages the latest nonblank `Revised_Company_Name__c` as `revised_company_name` (`src/aisc_salesforce/stage_profile_updates.py:402-427`; function `ProfileUpdateStagingService.stage`). `ACCOUNT_PROPOSALS` maps that CSV key and source field to Account `Name` / “Company Name” (`src/aisc_salesforce/process_profile_updates.py:119-157`). The workflow publishes a queue from staged rows (`src/aisc_salesforce/process_profile_updates.py:867-905`; `publish_staging_session`). `build_review_queue` calls `_account_changes` and `_request_changes` separately (`src/aisc_salesforce/review_queue.py:198-220`). `_account_changes` creates a pending Account/Name proposal whose staged `current_value` is `None` and whose proposed value is the submitted name (`src/aisc_salesforce/review_queue.py:1029-1052, 1331-1371`). A comment is a separate `request_item` change targeting the source `Company_Profile_Change__c` record (`src/aisc_salesforce/review_queue.py:1055-1093`).

The overview shown before Contact Updates displays the fresh submitted Company Name beside the current Account Name (`src/aisc_salesforce/process_profile_updates.py:5021-5085`; `_show_profile_update_overview`). That is separate from a decision prompt in Account Updates.

### Exact Account branch and queue count

In `_review_account_proposals`, a nonblank proposal mapped to an operator-only Account field causes the processor to fetch the current value (`src/aisc_salesforce/process_profile_updates.py:5935-5967`). If current equals proposed, the code audits a no-op and skips the handoff (`:5968-5984`). Otherwise it builds `"{label} change requires operator review."`; for `Name` this yields the displayed Company Name message (`:5985`). The generic decision UI is not entered: the branch calls `_record_handoff` and then `continue`s (`:6038-6050`), while `_review_proposal`—the path that shows current/proposed and asks `_review_decision`—is only called below the operator-only branch (`:6051-6065`, `:6499-6553`).

For an ordinary, non-future Company Name change, `_record_handoff` uses its defaults `keep_case_pending=True` and `update_queue=True` (`:7004-7047`). It displays a warning, creates an Account/Name handoff audit proposal, and calls `_append_audit`; `_append_audit` writes and fsyncs the audit event, maps `HANDED_OFF` to `QueueStatus.BLOCKED`, then calls `_transition_proposal` (`:7049-7090`). The transition finds the stable Account/Name queue item by target Account ID, source submission IDs, and field, persists it as blocked with outcome `"handed off to operator"`, recomputes the manifest, and emits a snapshot (`:7143-7199`; `review_queue.py:362-391, 724-735`). `ReviewQueueStore.transition` writes a snapshot before and after the transition; the queue file is atomically replaced (`review_queue.py:696-710, 713-735`).

`CLIReviewUI.display(ReviewQueueSnapshot)` counts only `pending` and `in_progress` changes (`src/aisc_salesforce/cli_review_ui.py:279-299`). Thus one transition from pending to blocked decreases the displayed pending count by one. It does not delete the queue item and does not mean it was completed, deferred, or applied. The exact disposition is **handed off to operator; queue status blocked; outcome “handed off to operator.”** The reported 350→349 is consistent with this code path; the repository cannot establish that those exact production queue snapshots had these states.

### Functions called after the warning and before the next phase

At the Account field branch the direct sequence is: `_record_handoff` → `_display_event(WarningNotice(...))` → `_append_audit` → `_AuditWriter.append` → `_transition_proposal` → `ReviewQueueStore.transition` → `publish` before/after → `transition_item` → `recompute_manifest` → `_display_event(ReviewQueueSnapshot(...))` → CLI snapshot rendering. These calls are evidenced at `process_profile_updates.py:7016-7047, 7049-7090, 7143-7199`, `review_queue.py:362-391, 713-735`, and `cli_review_ui.py:279-299`. Control returns to `_review_account_proposals`; its `continue` advances to the next configured Account proposal (`process_profile_updates.py:5935-6050`). After all Account proposals for the row/target are processed, `_review_resilient_batch` displays the Role Links heading and processes role links (`:2126-2179`). For the one-name case with no other Account proposals, the Name iteration then returns from `_review_account_proposals`; the next named review phase is Role Links.

`_record_handoff` itself does not query/verify the Account after the handoff. A later manual Salesforce edit is therefore not recorded as a verified manual change by this branch. The generic manual path would prompt, read the Account again, compare its value to the proposal, and write a `verified manually` audit result (`process_profile_updates.py:6585-6652`), but this branch never calls it.

### Detailed execution diagram

See Diagram 4, [Contact, Account, and role processing](diagrams/04-contact-account-and-role-processing.md), which expands overview box K and includes the full operator-only Company Name branch.

### State transition table

| Operation | Account Name proposal queue state before → after | Comment request state before → after | Durable representation / what it means |
|---|---|---|---|
| Queue construction | absent → `pending`, `current_value=null`, `proposed_value=<submitted>` | absent → independent `pending` request item if comment text exists | `review_queue.json`; current Account value is fetched at review, not captured by `_account_changes` (`review_queue.py:1029-1093, 1331-1371`). |
| Current value read, unequal | `pending` → unchanged until handoff transition | unchanged | Branch condition and message (`process_profile_updates.py:5945-6005`). |
| Name handoff | `pending` → `blocked`, outcome `handed off to operator` | unchanged | Queue snapshot in `review_queue.json`; warning and audit entry in `review_audit.jsonl` (`process_profile_updates.py:7004-7090, 7143-7199`; `review_queue.py:724-735`). Blocked is excluded from the CLI pending count (`cli_review_ui.py:279-299`). |
| Operator later edits Account manually | remains `blocked` in this workflow | unchanged | Salesforce Account Name holds the resulting value if the edit succeeded; this branch does not verify or link it to the handoff. Audit/queue alone do not prove that edit occurred. |
| Comment disposition | unchanged | `pending` → `completed`, outcome `addressed: <text>` or `handed off: <text>` | Independent queue item, audit outcome, and free text; a handed-off comment sets `_case_pending=True` (`process_profile_updates.py:4746-4828`). |
| Batch finish | stays `blocked` | stays `completed` | Batch-level outcomes store such keys as `email:<address>`, `profile_change:<id>`, and `case`; they do not replace the Name queue item's disposition (`process_profile_updates.py:4683-4697, 4529-4555`). |

### Durable records and comment relationship

The most specific durable Account disposition is the handoff event in `review_audit.jsonl`: `_record_handoff` builds an `Account` proposal with the target Account ID, field `Name`, the submitted value, the reason, and result `handed off to operator`; `_AuditWriter.append` writes those fields, `decision=""`, and fsyncs the JSONL file (`process_profile_updates.py:7004-7047, 1208-1271`). The matching `review_queue.json` item is blocked with outcome `handed off to operator`, not completed (`:7055-7090, 7143-7199`). Batch outcomes separately record source submission and Case status (`:4683-4697, 4530-4555`); they are not the per-field Account decision. Salesforce Account state is the durable value, but this operator-only code path does not say who changed it or record that a manual edit was verified.

The free-text acknowledgment is independent. Staging creates a separate request item for `Comments__c` (`stage_profile_updates.py:402-415`; `review_queue.py:1055-1093`). `_finish_batch` invokes `_review_request_items` after Account and Role Links processing (`process_profile_updates.py:4382-4394`). That function asks whether the request was addressed or handed off, requires a nonblank free-text result, audits it against the source `Company_Profile_Change__c` record, then completes only the comment request queue item with the entered outcome (`:4746-4828`). Its proposal targets the submission object and comment field, not Account/Name. No code here correlates the entered comment result with the structured company-name proposal; the audit may share source submission/Case IDs but has no causal or verification link between those two queue items.

### Case closure eligibility

At the end of `_finish_batch`, the Case is set to Pending if `_case_pending` is true **or** `all_sent` is false; it is set Closed only if both are false/true respectively (`process_profile_updates.py:4541-4556`). `all_sent` can become false when:

- Any generated response email is answered “no” or its saved outcome is not `sent` (`:4395-4427`).
- A future-change task exists but the participant plan is not confirmed sent (`:4429-4475`).
- A successful change or role response has no submitter email (`:4477-4497`).

`_case_pending` becomes true for the explicit comment handoff (`:4817-4819`), deferred parent Account routing (`:5529-5537`), blank-submission responses with missing email or unconfirmed email (`:5891-5922`), and any `_record_handoff` whose `keep_case_pending` is true (`:7004-7019`). For an ordinary Company Name handoff, `_review_account_proposals` passes `keep_case_pending=True`; it only turns this off for a future-effective Name/address proposal unless the combined-move condition applies (`:5985-6005, 6038-6049`). Thus the observed ordinary name handoff is itself sufficient in code to make `_finish_batch` set Case Pending, even if the Account was manually updated and the email was sent. If the comment was marked handed off, that independently also keeps it pending.

There are also source-record closure checks separate from Case closure: a source ID in `_blank_pending_source_ids` is left open; an unresolved comment/request item prevents closing that source record (`:4505-4529`). These branches do not directly enter the final Case status expression, although the missing/unconfirmed blank-response cases also set `_case_pending` earlier. Runtime evidence is still needed to know which closure gate(s) occurred in Case 00362882. In particular, inspect that session's final `review_audit.jsonl`, `review_queue.json` batch outcomes and item states, response email evidence, and Salesforce Case/account records. The reported “Case remained open” is compatible with the name handoff, comment handoff, an unsent email/plan, missing recipient, or another earlier pending handoff; it does not uniquely identify the cause.

### Evidence verdict and tests

| Conclusion | Evidence status |
|---|---|
| The non-equal operator-only Company Name branch produces the message and records a handoff without reaching the generic decision prompt. | Verified by code (`process_profile_updates.py:5945-6050, 6499-6553`); directly exercised by tests below. |
| The queue item is blocked, not completed/deferred/deleted; the displayed pending count falls because the UI excludes blocked items. | Verified by code (`process_profile_updates.py:7055-7090, 7143-7199`; `cli_review_ui.py:279-299`); the reported 350→349 is supporting observation, not production-state proof. |
| The operator's later Account edit was successfully performed and verified by the application. | Unresolved from code and supplied CLI observations. This branch does not verify it. Need the Salesforce Account history/value and session audit. |
| The free-text comment was linked to the Account Name change. | Not supported; code uses independent queue items and target records. |
| The precise runtime reason Case 00362882 remained open. | Unresolved without session audit/queue outcomes, email confirmation evidence, and Salesforce Case state. Code shows the ordinary Name handoff alone is sufficient to leave it Pending. |

Existing exact-path tests are `test_company_name_change_is_handed_off_without_manual_prompt` (`tests/test_process_profile_updates.py:2999-3018`), `test_company_name_handoff_closes_source_and_keeps_case_pending` (`:3021-3041`), and `test_company_name_change_is_handed_to_operator_without_prompt` (`:1841-1869`). `test_account_handoff_records_context_and_keeps_case_open` checks the handoff audit, blocked queue item, refreshed comments, and Case Pending (`:2195-2265`). Queue tests cover separate/repeated comment requests and stable outcomes across refresh (`tests/test_review_queue.py:658-689`).

The missing regression coverage is a single focused test that captures the warning, verifies the exact Name queue transition and pending-count change, asserts there was no Name decision question, then simulates an operator editing Salesforce and proves the handoff path does not claim manual verification. Add a separate combined-path test asserting the comment question audits/completes only the comment request item and does not change the Name handoff disposition. A Case closure test should cover the Name handoff with all response emails confirmed sent and assert Pending because `_case_pending` is true; tests should also isolate each `all_sent` gate and the missing/unresolved source-record conditions so their effects are not conflated.

**Root cause established from code:** a changed operator-only Company Name intentionally takes the handoff branch. That branch skips the current/proposed decision prompt, records the item as blocked/handed off (which reduces the CLI's pending count), and sets Case-pending state. **Production-specific proof still required:** inspect Case 00362882's session files and Salesforce history to prove the exact stored values and whether the manual edit occurred before or after the CLI handoff, what the comment outcome was, and whether another closure gate also applied.

### Learning path

To explore the Python concepts behind this result, compare the `if`/`continue` branch in `_review_account_proposals` with the generic `_review_proposal` path. Then follow how `_append_audit` converts an action status into a queue status and how `ReviewQueueStore.transition` saves a new immutable-style snapshot. Finally compare `request_item` queue changes with Account changes to see how two pieces of input from one submission can remain separate workflow records. 📚
