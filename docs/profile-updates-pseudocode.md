# Profile Updates: implementation pseudocode

This document translates the Profile Updates workflow into plain-language pseudocode. It follows the five workflow sections in [the diagnostic diagrams](profile-updates-diagnostic/README.md), but describes the Python implementation rather than intended behavior. It is a reading aid, not a transaction guarantee: Salesforce API calls are separate writes, and local queue/audit files can lag a successful Salesforce write if a later operation fails.

## How to read the outcomes

- **Applied**: Python sent a Salesforce create/update and the call returned successfully.
- **Verified manually**: an operator said they made the change; Python reread Salesforce and found the proposed value.
- **No-op / skipped**: no write was needed or a rule excluded the work.
- **Handed off / deferred**: ownership moved to an operator or later action; this does not by itself mean the Salesforce change happened.
- **Blocked**: queue status says the work cannot currently proceed. It is not the same as completed.
- **Completed**: a workflow/queue status. It can represent a no-op, rejection, or verified manual work; interpret the audit outcome to learn what happened.
- **Failed / interrupted / stopped early**: processing did not finish normally. Prior Salesforce writes may remain.

“Operator” below means a person responding to the review UI. Decisions made by conditions in Python are called automated decisions.

## 1. End-to-end entry and session lifecycle

**Main code:** `ProfileUpdatesWorkflow.run`, `stage`, `prepare`, and `review` in `src/aisc_salesforce/process_profile_updates.py`.

```text
WHEN the production staging writer is configured:
    stage the currently eligible submissions and related Salesforce context
    publish a timestamped session containing profile_updates.csv and review_queue.json
    call prepare(session ID)
    call review(the same session ID)
    return review's result

OTHERWISE, use a compatibility path for injected/older adapters:
    if processor offers prepare_review_queue:
        use the preflight queue compatibility path
    else:
        if processor offers resolve_missing_submission_accounts:
            operator sees a heading; Python invokes account resolution
        run Case preparation
        if any required Case operation failed:
            raise ProcessingError (any earlier Salesforce writes remain)
        stage rows; publish and reread the CSV; start review
```

During `prepare(session ID)`:

1. Load the exact saved session, rows, and queue; resume queue state.
2. Select captured rows that have an Account and whose Case setup is unfinished.
3. If none, report no Case preparation is needed and return zero counts.
4. Mark selected Case setup `in_progress`; run the Case service using those exact source IDs.
5. Append an audit entry for each submitter Contact assignment made by the Case service.
6. If an exception occurs, mark setup failed and re-raise. If the service reports failed operations, mark failed and raise `ProcessingError`.
7. Otherwise mark Case setup completed and report created, reused, skipped, and manual-follow-up counts.

During `review(session ID)`, Python reloads the same session and queue. If every batch is already completed **and** every captured source ID appears in the review audit, it returns “already complete.” Otherwise it repairs blank source Accounts (if any), rereads staging for the exact captured IDs, and fails setup if IDs differ or any targeted Account remains blank. It then prepares any unfinished Cases, restages captured IDs to refresh proposals, and reviews the queue. Exceptions in setup mark corresponding setup items failed and propagate. The queue/session artifacts remain available for resumption.

**Important state distinction:** the setup queue can be completed while later review remains pending. An already completed queue batch alone is insufficient for the early “already complete” return; the source IDs must also be accounted for in the audit.

## 2. Staging and queue construction

**Main code:** `ProfileUpdateStagingService.stage` and row-building helpers in `src/aisc_salesforce/stage_profile_updates.py`; `publish_staging_session` and `build_review_queue` in `src/aisc_salesforce/process_profile_updates.py` and `src/aisc_salesforce/review_queue.py`.

```text
IF explicit submission IDs are an empty list:
    return no rows, with zero warnings; make no staging queries
ELSE:
    read Company_Profile_Change__c submissions
        normal run: Status__c = New
        session refresh: IDs explicitly captured in that session
    sort submissions by creation date and ID
    read Accounts referenced by the submissions
    read direct child Accounts, relevant parent Accounts, and sibling Accounts
    read Contacts for the gathered Account family
    read Cases for the requested Accounts
    group related submissions into rows
    merge submitted fields, Key answers, role details, and request text
    resolve Contact/role candidates and build warnings
    sort rows; count warning lines
    return rows and warnings
```

The application then writes a session CSV and a queue JSON snapshot. Queue construction makes separate items for setup work, Account field proposals, Contact fields/identity, role links, and each request/comment. A proposed Account `Name` starts with no captured current value; review refreshes it from Salesforce. The parent batch state is derived from child item statuses and blockers. Queue JSON and review audit are local files, not Salesforce records.

**Automated staging rules:** only New submissions are included in a normal staging query; explicitly captured session refreshes can query their IDs, while callers subsequently check that the exact IDs were returned. Rows are grouped and deduplicated by the code’s merge rules. A name/email match may produce a candidate, not an operator-approved identity.

## 3. Interactive review and queue transitions

**Main code:** `ProfileUpdatesWorkflow.review`, `_review_resilient_batch`, `_review_batch`, `_review_proposal`, `_review_decision`, `_execute_proposal`, `_append_audit`, and `ReviewQueueStore` in `src/aisc_salesforce/process_profile_updates.py` and `src/aisc_salesforce/review_queue.py`.

```text
Load/resume queue. For each eligible Case batch:
    refresh/read the current source submissions and case/account context
    evaluate queue blockers and parent-routing safety
    IF unsafe or blocked:
        show blocker/handoff context as applicable
        preserve or set Case Pending when that branch requires it
        record outcomes; do not run ordinary proposal writes for blocked work
        continue to another batch
    ELSE:
        process Contact work, Account proposals, roles, and requests in workflow order
        prepare participant response text
        finish source and Case status handling
```

For a normal proposal, Python reads the target field from Salesforce. If current equals proposed, it audits a no-op and marks the matching queue item completed without prompting. Otherwise it displays the values and asks the operator. Operator choices vary by prompt, but the common outcomes are:

- **Apply**: Python rereads the field. If it changed since preview, audit failure and stop this batch path without applying the proposal. Otherwise update the one target field and audit applied.
- **Make manually**: operator changes Salesforce; Python rereads and compares with the proposed value. Match means verified-manual; mismatch or read error is failure. Python itself does not issue the field update in this branch.
- **Will not be made**: audit rejected; no Salesforce write.
- **Stop/interruption**: audit stop/interrupted status where possible, transition queue state, and unwind through the batch resilience/interrupt handler.

Queue state is updated from the action result: applied, verified-manual, rejected, and no-op become completed; handed-off and deferred-manual become blocked; failed/interrupted become failed; stopped work becomes stopped-early. The review audit records decisions; queue snapshots record workflow status. These local writes are not atomic with Salesforce writes.

**Operator versus automation:** prompts select or confirm an operator decision. Equality checks, routing safety, eligibility, and status mapping are automated. A blocked item may disappear from a CLI “pending” count because that count need not include blocked items; disappearance from the count does not mean completed.

## 4. Contact, Account, role, and request processing

**Main code:** Contact helpers `_collect_contact_work`, `_resolve_contact_identities`, `_reconcile_contact_fields`, `_execute_automatic_contact_work`, `_execute_manual_contact_work`, `_assign_reconciled_roles`; Account `_review_account_proposals`; role helpers and `_review_proposal`; request `_review_request_items` in `src/aisc_salesforce/process_profile_updates.py`. Staged identity/role resolution is in `src/aisc_salesforce/stage_profile_updates.py`; role definitions are in `src/aisc_salesforce/account_roles.py`.

### Contacts

```text
Collect submitted Contact names, emails, fields, role information, and source IDs.
Read fresh Salesforce records/candidate Contacts and relevant Account-family data.
Resolve identity automatically only where matching rules produce a usable result.
If identity is ambiguous, missing, shared, or a duplicate-create condition occurs:
    ask operator to select/reconcile, retain current, create, recover, or hand off,
    according to the specific branch
    if duplicate recovery applies, offer existing Contact selection/recovery paths
Reconcile submitted FirstName, LastName, Title, Email, and Phone proposals.
For each accepted Contact's field decisions:
    automatic path: group approved field changes and issue one Contact update,
                    or create a Contact when required identity data is approved
    manual path: operator changes Salesforce; reread and verify the requested value
    rejected/current fields: no write
If creating a submitter Contact requires Case linking:
    update Case.ContactId and audit the assignment
Refresh completed Contact values for downstream role resolution.
```

Contact writes can precede later Account/role work. A Contact create/update can therefore survive a later failure. New Contact creation requires an approved last name; duplicate-rule errors may invoke recovery rather than a normal create result.

### Accounts

Python considers each nonblank submitted Account proposal in configured order. Fresh submission values replace staged values when present. For parent-routed work, unsubmitted child fields are skipped. It reads the target Account field before deciding:

- If current already equals proposed, audit no-op and do not write.
- For operator-only fields, do not offer the ordinary Apply/Reject choice. Record a handoff. For a name/address with a future effective date, Python may ask whether a follow-up task exists, add temporary-notice guidance, and route the queue differently. Name uses the “f.k.a.” notation path; billing-address fields use “pending address change.” A combined move can require closer review.
- Other Account fields use the standard proposal decision flow. An approved automatic change is reread to detect intervening edits, then written as a single-field Account update. Manual changes are only verified by read-back.

The operator-only rule is a Python decision, not a Salesforce validation rule. A handoff does not prove the operator has changed the Account. Some future-dated name/address handoffs do not keep the Case pending and are not necessarily queued as blocked; inspect their task/plan outcomes and queue state.

### Roles and requests

Role proposals are processed after Contact reconciliation and Account proposals. Python reads role lookup/current candidate context, prompts when identity or assignment needs review, then applies an approved lookup update to the target Account (or records manual/rejected/no-op outcome). Role definitions and eligible fields are centralized in `account_roles.py`. No assumption is made here that Salesforce Flow side effects occurred; those are outside Python’s direct control.

Each submitted request/comment is a distinct queue item on its source submission. Python asks whether it was addressed or handed off, then requires a nonblank free-text result. It audits and completes that request item; a handoff can set Case-pending state. It does not merge the request result into the Account field proposal.

## 5. Communication, provisioning, and Case/source closure

**Main code:** `_finish_batch`, `_review_request_items`, `_provision_missing_participant_users`, `_update_status_with_audit`, `_record_handoff`, and `format_response_emails` in `src/aisc_salesforce/process_profile_updates.py`; `ParticipantUserProvisioningService.provision` in `src/aisc_salesforce/participant_user_provisioning.py`; Case and source preparation in `src/aisc_salesforce/profile_updates.py`.

```text
Review request items first.
Build response-email text from Account results, role results, and request results.
For each recipient/email text:
    append prepared text to response_emails.txt and display it
    if saved batch outcome already says sent:
        reuse that outcome without asking again
    else:
        ask operator whether it was sent
    save sent/not_sent outcome
    if not sent: record handoff and set all_sent = false

If a future-change task was recorded as created:
    if plan outcome is not already sent, ask whether participant received the plan
    if not sent: all_sent = false and record handoff
    otherwise block the future-change queue item as applicable

If successful work has no submitter email, or a role response has no email:
    record recipient handoff and set all_sent = false

If no blank-source response is pending and user provisioning is configured:
    attempt missing eligible Portal User provisioning

For each source submission in the batch:
    if source is marked blank-pending: leave it open and continue
    if this source has a request item with no outcome: leave it open and continue
    otherwise, if not already recorded closed:
        update Company_Profile_Change__c.Status__c to Closed
        save per-source closed outcome

Set Case status:
    Pending if _case_pending is true OR all_sent is false
    otherwise Closed
Update Case.Status if its saved outcome differs.
Return whether the batch remains pending.
```

**Provisioning is not conditional on email being sent.** It runs before source closure whenever there are no blank-pending sources and provisioning is configured. The provisioning service checks configuration, role, Account, profile/license/capacity, and active linked Users; it reuses an existing active User or creates a missing one. Applicant-only access can be deferred. This workflow does not update or delete an existing User. A provisioning failure is audited and keeps the Case pending via the calling path.

**Salesforce writes:** review may update/create Contacts, update Account fields/role lookups, link a created submitter Contact to a Case, close each eligible source submission one at a time, and finally update Case status. Setup can create/reuse/update Cases and assign Case Contact; missing source Accounts may be repaired before Case preparation. These are independent API calls. A later failure does not roll earlier writes back. Salesforce Audit records are read in the Case-preparation path; this Python workflow does not directly write Audit fields. Local `review_audit.jsonl`, `review_queue.json`, and `response_emails.txt` are files, not Salesforce records. A sent-email outcome is the operator’s assertion; this code prepares email content but does not send it.

## Differences from the diagnostic diagrams / cautions

1. **Diagram 1 compresses Case preparation into one pass.** Production `run` stages and publishes, then `prepare` creates/reuses Cases for captured submissions that already have Accounts. Later, `review` repairs captured blank Accounts, verifies them, and runs Case preparation for newly eligible/unfinished submissions. The diagram shows the Account repair before Case creation, so it does not expose this two-pass ordering or the possibility that setup operations happened before blank Account repair.
2. **Diagram 5 places provisioning after email/recipient gates.** `_finish_batch` provisions after recording email outcomes, but the call is gated by absence of blank-pending sources and configured provisioning, not by `all_sent`. A User can be provisioned even when an email is unsent or the response recipient is missing.
3. **Source closure and Case closure are separate.** The code may close an eligible `Company_Profile_Change__c` source even when `_case_pending` is true or `all_sent` is false; then it leaves the Case Pending. The diagram’s combined “closure requirements” box can suggest both records stay open together.
4. **Request handling is per-source and explicit.** A source remains open if one of its request queue items has no outcome. A request handed off has an outcome, while the handoff can independently keep the Case pending. Diagram 5’s “unresolved request” wording should not be read to mean every handoff leaves the source New.
5. **Operator-only Account handoff has date-dependent state.** Diagram 4 depicts every changed operator-only field as blocked and Case-pending. In `_review_account_proposals`, future-dated Name/address work can be handed off with `keep_case_pending=False` (unless the combined-move rule applies) and `update_queue=False`; it can therefore have a different Case/queue outcome. Also, operator-only fields are read, then equality-checked before handoff; they do not take the generic decision prompt.
6. **Diagram 3 overgeneralizes the standard proposal flow.** A no-op is detected before the decision prompt; the Apply branch rereads to detect concurrent changes; manual work is explicitly read-back verified. Queue completion alone does not prove an automated write.
7. **“Prepare” is not limited to creating Cases.** `ProfileUpdateService.run` also processes eligible Cert_Audit records during an unscoped run, and may post Chatter messages. For captured submission IDs it filters to selected New submissions with Accounts. Setup counts can include created, reused, skipped, deferred-manual, and failed operations.
8. **The diagram’s high-level “blocked/unsafe” branch is not one uniform transition.** Blockers, parent routing, future changes, failed proposals, and handoffs have distinct status and Case-pending effects. Follow the named functions and audit outcome rather than inferring a write from the parent batch status.

## Principal source references

- Workflow/session orchestration: `src/aisc_salesforce/process_profile_updates.py` — `ProfileUpdatesWorkflow.run`, `.stage`, `.prepare`, `.review`.
- Staging and merge rules: `src/aisc_salesforce/stage_profile_updates.py` — `ProfileUpdateStagingService.stage`, `_build_row`, `_merge_records`, `_merge_roles`, `_resolve_role`.
- Case and submission setup: `src/aisc_salesforce/profile_updates.py` — `ProfileUpdateService.run`, `_process_submission`, `_process_audit`.
- Queue construction/state: `src/aisc_salesforce/review_queue.py` — `build_review_queue`, `_account_changes`, `_request_changes`, `_parent_status`, `ReviewQueueStore`.
- Review and Salesforce actions: `src/aisc_salesforce/process_profile_updates.py` — `_review_resilient_batch`, `_review_account_proposals`, `_review_proposal`, `_execute_proposal`, `_finish_batch`, `_append_audit`.
- Portal access: `src/aisc_salesforce/participant_user_provisioning.py` — `ParticipantUserProvisioningService.provision`.
