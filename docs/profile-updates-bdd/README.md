# Profile Updates BDD draft review index

This is a human-readable requirements-discovery draft. It is not executable Gherkin, an approved policy, or a promise that current code is correct. Review scenarios incrementally against real Profile Updates and record decisions before treating any scenario as an acceptance criterion.

## How to read the draft

Each Gherkin block has one or more tags:

- `@confirmed_intent` — supported as intended by an explicit, adopted product decision or established workflow description. This does not imply every implementation detail is correct.
- `@observed_current` — the current implementation or automated tests demonstrate this behavior, but desirability as a business rule is unconfirmed.
- `@discrepancy` — sources disagree, or the implementation differs from a stated intended outcome. The conflict is described outside the Gherkin.
- `@approval_needed` — a proposed business rule, modernization expectation, or unresolved policy that needs the owner's decision.

These labels distinguish evidence types, not priority. A closed issue records a completed development request; it does not automatically establish a lasting business rule. Tests show what code currently does under mocked conditions, not what the Salesforce organization or operators always experience.

Scenarios are interface-neutral. “Reviewer” and “system” refer to business actors and outcomes, not terminal prompts, command names, or Python methods. Notes and references are outside the Gherkin statements.

## Review index

### Appears well established

These are supported by implementation, focused tests, and/or repeated workflow documentation. Confirm that the business policy still applies before adopting them formally.

- New submissions are staged and captured into a resumable session; a review refresh is scoped to the captured source IDs. See *Submission selection and queue prioritization* and *Staging and validation*.
- Related submissions are grouped by Account and normalized submitter email; nonblank values merge by source order, while blank values do not erase earlier values. Different submitters remain separate. See *Staging and validation*.
- Contact identity is resolved separately from deciding Contact field values and Account role links. Ambiguous identities require review; conflicting field values retain provenance. See *Contact identity resolution* and *Contact creation and reconciliation*.
- Contact work is processed before Account and role-link work; role replacement is guarded to preserve other role assignments. See *Account, address, and role changes*.
- Salesforce writes are independent operations; completed writes are not rolled back if later work fails. Sessions retain queue/audit artifacts for recovery. See *Partial processing and recovery*.
- The application prepares response text and asks an operator to record sending; it does not itself send participant email. See *Communication and Case closure*.

### Needs owner review

- Whether dot-insensitive submitter email grouping is correct for every email domain.
- Whether “make manually” means the field is already changed or merely accepts a future handoff, and what evidence allows completion.
- Whether rejected/no-op/manual outcomes should all count as a completed queue item.
- Whether a handoff may close the source submission or Case, and who tracks external follow-up.
- Whether operator-only Account fields, future-effective moves, temporary Case notation, and Notion tasks follow the policy now encoded in Python.
- What Key Update answers require downstream action; displaying answers currently does not itself create tasks or update fields.
- Whether current Portal User provisioning eligibility, role-to-profile mapping, reuse, and deferral rules reflect policy.
- Whether email-send confirmation requires evidence beyond reviewer acknowledgement.
- Whether blank proposals may ever intentionally clear a Salesforce value.
- Whether a new web workflow needs the same decisions and approval boundaries as the current process.

### Known defects, discrepancies, and proposed enhancements covered

Open issue IDs below were checked in GitHub on 2026-12-02. The issue labels here describe issue state, not verified production impact.

| Issue | State | Covered area | How represented |
| --- | --- | --- | --- |
| [#114](https://github.com/MauxBoyle/aisc-sf/issues/114) | Open | Modernization roadmap / browser handoff | Approval-needed interface and persistence scenarios |
| [#125](https://github.com/MauxBoyle/aisc-sf/issues/125) | Open | Resumable decisions beyond CLI | Approval-needed persistence scenarios |
| [#128](https://github.com/MauxBoyle/aisc-sf/issues/128) | Open | Browser review workflow | Approval-needed interface-neutral scenarios |
| [#129](https://github.com/MauxBoyle/aisc-sf/issues/129) | Open | Realistic operator handoff validation | Review-index gap / approval needed |
| [#130](https://github.com/MauxBoyle/aisc-sf/issues/130) | Open | Auditor-facing move notice | Proposed communication scenario |
| [#131](https://github.com/MauxBoyle/aisc-sf/issues/131) | Open | Delayed Portal-access email | Proposed provisioning communication scenario |
| [#132](https://github.com/MauxBoyle/aisc-sf/issues/132) | Open | Employee-count effect on audit days/pricing | Proposed follow-up scenario |
| [#133](https://github.com/MauxBoyle/aisc-sf/issues/133) | Open | Normalization and validation gaps | Approval-needed validation scenario |
| [#134](https://github.com/MauxBoyle/aisc-sf/issues/134) | Open | Dropped/replacement Account parenting | Approval-needed relationship scenario |
| [#135](https://github.com/MauxBoyle/aisc-sf/issues/135) | Open | Membership notifications | Proposed communication scenario |
| [#136](https://github.com/MauxBoyle/aisc-sf/issues/136) | Open | Contact notes and email classification | Approval-needed Contact data scenario |
| [#137](https://github.com/MauxBoyle/aisc-sf/issues/137) | Open | Remaining master-sheet work | Approval-needed workflow boundary |
| [#138](https://github.com/MauxBoyle/aisc-sf/issues/138) | Open | User deactivation schedule | Review-index gap; explicitly not current Profile Update behavior |
| [#163](https://github.com/MauxBoyle/aisc-sf/issues/163) | Open | Prompt clarity/input validation | UI-neutralized as a decision clarity scenario; CLI specifics omitted |
| [#159](https://github.com/MauxBoyle/aisc-sf/issues/159) | Closed | Conflicting submitted Contact fields | Intended behavior recorded; compare current code/tests before approval |
| [#157](https://github.com/MauxBoyle/aisc-sf/issues/157) | Closed | Name-only role identity resolution | Identity review scenario |
| [#154](https://github.com/MauxBoyle/aisc-sf/issues/154), [#149](https://github.com/MauxBoyle/aisc-sf/issues/149) | Closed | Preserve roles / restore skipped links | Role preservation scenarios |
| [#124](https://github.com/MauxBoyle/aisc-sf/issues/124) | Closed | Future changes and temporary notation | Approval-needed scenario; operational details unresolved |
| [#123](https://github.com/MauxBoyle/aisc-sf/issues/123) | Closed | Manager handoff summary | Observed/current plus approval-needed ownership policy |
| [#122](https://github.com/MauxBoyle/aisc-sf/issues/122) | Closed | Protect name/address changes | Observed/current; desirability and completion criteria need review |
| [#121](https://github.com/MauxBoyle/aisc-sf/issues/121) | Closed | Retry-safe response drafts and closure | Recovery scenarios |
| [#120](https://github.com/MauxBoyle/aisc-sf/issues/120) | Closed | Comment/personnel-note outcomes | Per-request scenarios |
| [#119](https://github.com/MauxBoyle/aisc-sf/issues/119) | Closed | Newest submitter Contact and email reviewer alert | Case contact scenario; policy still subject to confirmation |
| [#118](https://github.com/MauxBoyle/aisc-sf/issues/118) | Closed | Routine decisions vs handoffs | Handoff scenarios |
| [#117](https://github.com/MauxBoyle/aisc-sf/issues/117) | Closed | Warnings from each source submission | Staging/warning scenarios |
| [#116](https://github.com/MauxBoyle/aisc-sf/issues/116) | Closed | Read-only role-by-role comparison | Review context scenario |
| [#115](https://github.com/MauxBoyle/aisc-sf/issues/115) | Closed | Workflow and Salesforce Flow responsibilities | Limits / external effects scenarios |
| [#46](https://github.com/MauxBoyle/aisc-sf/issues/46), [#24](https://github.com/MauxBoyle/aisc-sf/issues/24) | Closed | Per-field decisions and UI-neutral review | Contact decisions and interface-neutral scenarios |
| [#21](https://github.com/MauxBoyle/aisc-sf/issues/21) | Closed | Contact updates before role links | Role workflow ordering |
| [#17](https://github.com/MauxBoyle/aisc-sf/issues/17) | Closed | Duplicate Contact recovery | Contact recovery scenario |
| [#5](https://github.com/MauxBoyle/aisc-sf/issues/5), [#3](https://github.com/MauxBoyle/aisc-sf/issues/3), [#1](https://github.com/MauxBoyle/aisc-sf/issues/1) | Closed | Original staged/review/case automation goals | Selection, staging, communication, and Case scenarios; historical proposals require reapproval where changed |

## Potential test-coverage gaps

The diagnostic identified these as areas requiring specific audit tests or operational evidence; this index does not claim they are untested in every possible form:

- Resume after Salesforce accepts a write but audit or queue persistence fails.
- Ambiguous network timeout after Salesforce may have accepted a write.
- Whether operator-only Account work marked complete was actually applied manually.
- Partial multi-field Contact or role writes followed by an exception.
- Portal User create/update success followed by later workflow failure.
- Generated response email versus independently verified delivery.
- Reconciliation of Salesforce Case status against local queue status.
- Handoff ownership and durable evidence of completing manual/external tasks.
- Realistic end-to-end business examples for the Garrett handoff (issue #129).

Existing tests heavily exercise mocked branch behavior. See `tests/test_process_profile_updates.py`, `tests/test_profile_updates.py`, `tests/test_stage_profile_updates.py`, `tests/test_review_queue.py`, and `tests/test_participant_user_provisioning.py`; test existence is not business approval.

## Rules that remain indeterminate

- Exact definition of an acceptable Contact identity match and treatment of shared/generic addresses across all cases.
- Whether source order is an acceptable merge tie-breaker for fields with multiple nonblank values.
- Which fields may be cleared, and what a blank in a submission means.
- Which Account changes are routine, require an operator handoff, need organizational approval, or should be auto-applied.
- What makes a manual change complete and independently verifiable.
- Whether future-effective changes require a task in a particular system, who owns it, and how closure should work.
- What constitutes successful participant email delivery, auditor/member notification, or Portal invitation.
- Which Key Update answers require follow-up and which system/team owns that follow-up.
- Correct Account parent/child behavior for dropped and replacement accounts.
- Whether family-role preservation must account for Salesforce Flow side effects, legacy roles, and cross-account assignments.
- User deactivation timing and whether deactivation belongs in this capability at all.
- Which saved decisions must remain available across operators, devices, and future web sessions, and required retention/access controls.

## Source map

- [Current implementation analysis](../PROFILE_UPDATES_IMPLEMENTATION.md)
- [Workflow diagnosis and state transitions](../profile-updates-diagnostic/README.md)
- [Workflow diagrams](../profile-updates-diagnostic/diagrams/01-end-to-end-workflow.md), [staging/queue](../profile-updates-diagnostic/diagrams/02-staging-and-queue-construction.md), [review transitions](../profile-updates-diagnostic/diagrams/03-interactive-review-and-queue-transitions.md), [contact/account/roles](../profile-updates-diagnostic/diagrams/04-contact-account-and-role-processing.md), [communication/closure](../profile-updates-diagnostic/diagrams/05-communication-and-case-closure.md)
- [Implementation pseudocode](../profile-updates-pseudocode.md)
- [Decision inventory](../PROFILE_UPDATES_DECISION_INVENTORY.md)
- [Modernization discovery](../profile-update-modernization-discovery.md)
- [Write-flow map](../profile-update-write-flow-map.md)
- Primary implementation: `src/aisc_salesforce/profile_updates.py`, `stage_profile_updates.py`, `review_queue.py`, `process_profile_updates.py`, `contact_resolution.py`, `account_roles.py`, `participant_user_provisioning.py`, `review_ui.py`
- Primary automated tests: `tests/test_profile_updates.py`, `test_stage_profile_updates.py`, `test_review_queue.py`, `test_process_profile_updates.py`, `test_participant_user_provisioning.py`, `test_contact_resolution.py`

## Incremental review suggestion

Start with selection, staging, and queue behavior. Next confirm Contact identity and role preservation. Then review Account and Key Update policy, handoffs, Case/email closure, and Portal access. For each `@approval_needed` or `@discrepancy` scenario, capture a decision and an example before converting it into an executable acceptance test.
