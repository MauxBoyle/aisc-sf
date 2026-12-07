# Profile Updates behavioral specifications — draft

This document expresses candidate behavior in Gherkin-style language for human review. The feature boundaries describe business capabilities and are intentionally independent of terminal/CLI controls.

Tags indicate evidence status; definitions and limitations are in the [review index](README.md). Source and issue references follow each feature, outside the Gherkin statements.

## Submission selection and queue prioritization

**Evidence:** `ProfileUpdateStagingService.stage`, `build_case_batches`, `ProfileUpdatesWorkflow.review`; diagnostic sections 2–3 and Diagram 2; pseudocode sections 1–2; `tests/test_stage_profile_updates.py`, `tests/test_process_profile_updates.py`.

**Issues:** #3 and #5 (historical selection and workflow proposals); #27 and #31 (queue/session workflow); #104 (parent/child routing for reapplications).

```gherkin
Feature: Select and prioritize Profile Update work

  @observed_current
  Scenario: Capture only submissions eligible at the start of a new session
    Given Salesforce contains Profile Update submissions with different statuses
    When a new review session is staged
    Then only submissions whose status is New are captured
    And the session records the captured submission identifiers

  @observed_current
  Scenario: Keep different submitters' work separate
    Given two submissions belong to the same Account
    And their normalized submitter email comparison keys differ
    When the staging session groups submissions
    Then the submissions remain separate review rows

  @observed_current
  Scenario: Prioritize older Key Updates
    Given a review session contains a Key Update older than seven days
    And it also contains other eligible Case batches
    When the reviewer processes the session
    Then the older Key Update batch is prioritized
    And remaining batches follow the configured stable ordering

  @approval_needed
  Scenario: Refresh only the work captured by a session
    Given new submissions arrive after a review session is published
    When the reviewer resumes that session
    Then newly arrived submissions are not silently added to it
    And the reviewer can distinguish the captured work from later work
```

**Evidence note:** The New-status filter, captured IDs, and >7-day Key Update priority are verified implementation behavior. Whether the strict seven-day cutoff and prioritization policy are still desired is not established as a business decision. Session refresh scoping is current behavior; the reviewer-facing explanation is a proposed requirement.

## Staging, merging, and validation

**Evidence:** `stage_profile_updates.py` (`stage`, `_group_submissions`, `_merge_records`, `_build_row`, `_populate_address`, `_is_key_update`); pseudocode section 2; implementation analysis sections 2 and 4; `tests/test_stage_profile_updates.py`.

**Issues:** #3, #10, #19, #117, #133.

```gherkin
Feature: Stage and validate submitted information

  @observed_current
  Scenario: Merge submissions from the same Account and submitter
    Given multiple submissions have the same Account and normalized submitter email key
    When the submissions are staged
    Then their nonblank field values are merged into one review row
    And later nonblank values replace earlier values for the same field
    And blank values do not erase earlier nonblank values
    And comments and personnel notes remain attributable to their source submissions

  @observed_current
  Scenario: Supplement a partially submitted address for review context
    Given a submission contains at least one revised address component
    And other address components are blank
    When the submission is staged
    Then blank components are filled from the Account billing address in the staged context
    And the supplemented values are distinguishable from explicitly submitted values

  @observed_current
  Scenario: Preserve warnings for unresolved staged information
    Given a submitted Contact or Account cannot be resolved unambiguously
    When the submission is staged
    Then the row is retained for human review
    And a warning describes the unresolved condition

  @approval_needed
  Scenario: Treat a blank submitted field as an explicit request to clear it
    Given a participant intentionally leaves a field blank to request removal of its current value
    When the submission is staged and reviewed
    Then the reviewer is asked whether the Salesforce value should be cleared
    And an approved clear is recorded separately from missing information
```

**Evidence note:** Merge, address supplementation, and warning behavior are implemented and tested. Current review generally treats blank fields as absent rather than as a clear instruction. No reviewed source confirms that blank means “clear”; the final scenario is a policy question, not a recommendation.

## Contact identity resolution

**Evidence:** `contact_resolution.py` (`resolve_contact`, email normalization and candidate classification); `process_profile_updates.py` (fresh candidate collection and identity review); diagnostic sections 4–5; pseudocode section 4; `tests/test_contact_resolution.py`, `tests/test_process_profile_updates.py`.

**Issues:** #17, #39, #46, #157, #159.

```gherkin
Feature: Resolve Contact identity before changing Contact data

  @observed_current
  Scenario: Require review when identity evidence is ambiguous
    Given a submitted Contact has more than one plausible Salesforce identity
    When the system evaluates the Contact match
    Then it does not silently choose one candidate
    And the reviewer can resolve, defer, or ignore the identity according to the available choices

  @observed_current
  Scenario: Resolve a changed name-only role before reconciling its fields
    Given a role submission contains a changed name but no email address
    And the name differs from the current role Contact
    When the system reviews the role identity
    Then the current role Contact is not assumed to be the submitted person
    And Contact field reconciliation waits for an identity decision

  @discrepancy
  Scenario: Reconcile differing fields for one resolved Contact
    Given several submissions resolve to the same Contact
    And they contain different non-identity values for a Contact field
    When the Contact field is reviewed
    Then the reviewer sees the distinct values and their source submissions
    And can select a submitted value, retain the current Salesforce value, or use an available manual path
    And unrelated Account and role work remains independently reviewable
```

**Discrepancy:** Issue #159 requests distinct field values and one reviewer decision for each resolved shared Contact, without choosing by recency or majority. Current `review_queue.py` blocks conflicting Contact values for fields other than `Title` and `Phone`; the interactive path and `test_conflicting_contact_titles_default_to_combined_value_before_write` combine differing titles into one proposal (`Manager / Director`) rather than offering a choice between submitted values, current value, or manual update. Thus the scenario describes the issue's desired behavior, while current behavior differs for at least these paths. Issue #159 is closed, but the checked-out implementation and test show the requested rule is not fully represented as stated. Confirm the business rule and whether combined titles are acceptable before treating this scenario as approved.

## Contact creation and reconciliation

**Evidence:** `process_profile_updates.py` (Contact collection, reconciliation, automatic/manual execution, duplicate recovery); `contact_normalization.py`; `contact_resolution.py`; diagnostic sections 4 and 6; pseudocode section 4; contact-related tests in `test_process_profile_updates.py`.

**Issues:** #17, #19, #46, #108, #157, #159.

```gherkin
Feature: Create or reconcile Contact information

  @observed_current
  Scenario: Decide Contact fields independently
    Given the Contact identity has been resolved
    And multiple Contact fields differ from their current Salesforce values
    When the reviewer assesses the Contact
    Then each field has its own decision
    And only approved fields are included in the resulting Contact change

  @observed_current
  Scenario: Do not automatically create a Contact without an approved last name
    Given no existing Contact is selected
    And the proposed Contact has no approved last name
    When the system attempts automatic Contact creation
    Then it does not create the Contact automatically
    And the work remains available for an allowed manual or deferred path

  @observed_current
  Scenario: Recover from a Salesforce duplicate Contact response
    Given Salesforce rejects a Contact creation because of a duplicate rule
    When duplicate recovery is available
    Then the reviewer can select an appropriate existing Contact or defer the work
    And the system does not assume that a duplicate error identifies the correct person

  @approval_needed
  Scenario: Apply approved identity and Contact changes once across shared submissions
    Given several submissions identify the same Contact
    When their Contact changes are approved
    Then the Contact is created or updated once with the approved fields
    And each submission retains its own role, Account, and request outcomes
```

**Evidence note:** Per-field decisions, last-name gating, and duplicate recovery exist in code/tests. The last scenario is a business-level statement of desirable grouping and independent outcomes; verify whether it is satisfied for all combinations, especially partial failures.

## Account, address, and role changes

**Evidence:** `process_profile_updates.py` (Account review, parent routing, role assignments and departure guard); `account_roles.py`; diagnostic Diagram 4 and decision inventory; pseudocode section 4; `tests/test_process_profile_updates.py`, `tests/test_account_roles.py`.

**Issues:** #21, #29, #104, #108, #122, #134, #149, #154.

```gherkin
Feature: Apply Account changes and preserve role assignments

  @observed_current
  Scenario: Review a company name or address change as operator-owned work
    Given a submitted company name or billing address differs from Salesforce
    When the Account proposal is reviewed
    Then the system records an operator handoff instead of applying the ordinary automatic update
    And a current value that already matches is recorded as a no-op

  @observed_current
  Scenario: Update Contact details before assigning Account roles
    Given a submission includes Contact field changes and a role assignment
    When the batch is processed
    Then approved Contact work is processed before the role lookup is assigned
    And the role assignment uses the resolved Contact identity

  @observed_current
  Scenario: Preserve unrelated roles when replacing a role Contact
    Given a Contact is being removed from one Account role
    And the Contact remains assigned to another role
    When the requested replacement is processed
    Then the unrelated role assignment is preserved
    And incomplete or unsafe replacement work is reported for follow-up

  @approval_needed
  Scenario: Route a dropped Account reapplication to the correct Account family
    Given a Profile Update concerns a dropped Account and a possible replacement Account
    When Account and role changes are planned
    Then the reviewer can identify the intended Account relationship
    And no parent or child relationship is changed without an approved business rule
```

**Evidence note:** Current Python treats configured company fields as operator-only and processes Contact work before role links. Tests/issues #149 and #154 support preserving other role assignments. What counts as “operator-owned,” whether a manual handoff is complete, and how dropped/replacement Account parenting should work remain unresolved; issue #134 explicitly asks for review.

## Key Updates and effective changes

**Evidence:** `stage_profile_updates.py` (Key Data classification and answer construction); `process_profile_updates.py` (context display, future effective dates, handoff and temporary notation); diagnostic sections 4–5 and Diagram 4; pseudocode sections 2 and 4; `tests/test_stage_profile_updates.py`, `tests/test_process_profile_updates.py`.

**Issues:** #5, #115, #122, #124, #132.

```gherkin
Feature: Review Key Updates and future-effective changes

  @observed_current
  Scenario: Present Key Update answers as review context
    Given a submission is classified as a Key Data update
    When its review context is prepared
    Then the submitted answers are displayed with their labels
    And displayed answers alone do not imply that an Account field was changed

  @observed_current
  Scenario: Hand off a future-effective name or address change
    Given a name or address change has a valid future effective date
    When the proposal is reviewed
    Then the system records the operator handoff and relevant follow-up context
    And temporary Case notation may be recorded according to the current branch

  @approval_needed
  Scenario: Convert Key Update answers into owned follow-up work
    Given a Key Update answer indicates a change to personnel, equipment, software, quality systems, or executives
    When the answer is reviewed
    Then the responsible person or team and required follow-up are identified
    And completion evidence is recorded before the related work is closed

  @approval_needed
  Scenario: Flag employee-count changes that may affect audit days or pricing
    Given a submission changes employee count
    When the change is reviewed
    Then the reviewer is shown the possible audit-day or pricing impact
    And the approved policy determines whether another team must be notified
```

**Evidence note:** Current code displays Key answers but does not by itself create follow-up tasks from their content. Future-change handling relies on operator confirmation of external task/notation outcomes; the system does not independently verify the task. Issues #124 and #132 contain proposed behavior, not confirmed adopted policy.

## Operator intervention, handoff, and deferral

**Evidence:** `process_profile_updates.py` (decision, handoff, blocker, acknowledgement, stop paths); `review_ui.py`; diagnostic sections 3–6; pseudocode sections 3–4; test suite `test_process_profile_updates.py`.

**Issues:** #118, #123, #125, #129, #163.

```gherkin
Feature: Make review decisions and transfer unresolved work safely

  @observed_current
  Scenario: Verify a manually applied field change
    Given a reviewer chooses an available manual-update path
    When the reviewer reports that the Salesforce field was changed
    Then the system rereads the field
    And records verification only when the field matches the proposed value

  @observed_current
  Scenario: Defer a blocked batch and continue with independent work
    Given one Case batch has an unresolved blocker
    And another Case batch is eligible for review
    When the reviewer processes the session
    Then the blocked batch is retained for follow-up
    And the eligible batch can proceed

  @discrepancy
  Scenario: Distinguish completed manual work from accepted handoff
    Given the reviewer chooses a manual or handoff outcome
    When the queue records the outcome
    Then the outcome states whether the change was verified as complete or assigned for later work
    And queue completion alone is not treated as proof that Salesforce was changed
```

**Discrepancy:** Current outcomes and queue statuses can map manual, rejected, and no-op paths to `completed`; a handoff may be blocked or may have a different queue/Case effect depending on the branch. The diagnostic asks whether “make manually” means already done or future work and what evidence is required. Issue #163 describes unclear CLI prompts; this draft expresses the underlying need for unambiguous choices without prescribing a CLI.

## Partial processing and recovery

**Evidence:** `process_profile_updates.py` (session publication, queue transitions, exception handling and resume); `review_queue.py`; `salesforce.py`; diagnostic sections 3, 5–6; pseudocode sections 1 and 3; `tests/test_process_profile_updates.py`, `tests/test_review_queue.py`.

**Issues:** #27, #31, #35, #121, #125.

```gherkin
Feature: Recover safely when processing stops partway through

  @observed_current
  Scenario: Resume an unfinished session using its saved decisions
    Given a review session has pending or failed work
    And the session queue and audit artifacts are available
    When the reviewer resumes the same session
    Then already recorded outcomes are considered
    And unfinished work remains distinguishable from completed work

  @observed_current
  Scenario: Preserve earlier Salesforce changes when later work fails
    Given one Salesforce write succeeds
    And a later operation in the same batch fails
    When the batch is reported
    Then the earlier Salesforce write is not assumed to have rolled back
    And the remaining work is reported as failed, pending, or requiring reconciliation

  @approval_needed
  Scenario: Reconcile an uncertain write before retrying
    Given a Salesforce request times out after it may have been accepted
    When the reviewer resumes the work
    Then the current Salesforce record is read before repeating the write
    And the prior write is recorded as applied, not applied, or still uncertain
```

**Evidence note:** Session persistence and non-transactional writes are explicit current properties. The diagnostic identifies timeout-after-acceptance and audit/queue persistence failure as gaps requiring review; the last scenario is proposed recovery behavior, not a claim about current guarantees.

## Portal user management

**Evidence:** `participant_user_provisioning.py`, `required_profile_rules.py`, `user_reconciliation.py`, and caller paths in `process_profile_updates.py`; diagnostic pseudocode section 5; `tests/test_participant_user_provisioning.py`, `tests/test_process_profile_updates.py`.

**Issues:** #48 and #131; issue #138 concerns broader deactivation scheduling and is not a Profile Update feature decision.

```gherkin
Feature: Provide eligible participants with Portal access

  @observed_current
  Scenario: Reuse an active linked Portal user
    Given an eligible Contact already has an active linked User
    When Portal provisioning is evaluated
    Then the active User is reused
    And no replacement User is created by this path

  @observed_current
  Scenario: Defer access when required configuration or eligibility is missing
    Given a role, Account, Profile, license, or identity prerequisite is not satisfied
    When Portal provisioning is evaluated
    Then the reason is recorded for operator follow-up
    And the review does not report that access was successfully provisioned

  @approval_needed
  Scenario: Send a Portal-access message after successful provisioning
    Given a new participant User has been created successfully
    When the approved communication delay has elapsed
    Then the participant receives the approved Portal-access message
    And retry behavior prevents duplicate or misleading messages
```

**Evidence note:** The current service can reuse an active linked User or create a missing User subject to its checks; an Applicant-only path may defer. Issue #131 explicitly asks whether delayed email can be reliable and retry-safe; no approved timing or message policy is established here. Deactivation behavior is outside this feature unless the owner expands scope.

## Communication, Case closure, and source closure

**Evidence:** `process_profile_updates.py` (`_review_request_items`, `format_response_emails`, `_finish_batch`); `profile_updates.py` (Case/source setup); diagnostic Diagram 5 and pseudocode section 5; `tests/test_process_profile_updates.py`, `tests/test_profile_updates.py`.

**Issues:** #1, #5, #8, #119–#121, #123, #124, #130, #135.

```gherkin
Feature: Communicate outcomes and close Profile Update work

  @observed_current
  Scenario: Require an outcome for each submitted comment or personnel note
    Given a source submission contains a comment or personnel note
    When the reviewer addresses the request
    Then an addressed or handoff outcome is recorded for that request
    And the outcome includes a nonblank result

  @observed_current
  Scenario: Prepare participant response text without sending it automatically
    Given reviewed changes have response information for a submitter
    When the batch reaches communication review
    Then response text is prepared and associated with the recipient
    And an operator records whether it was sent
    And the system does not represent prepared text as delivered email

  @observed_current
  Scenario: Close eligible sources while leaving the Case pending
    Given source submissions have completed their required source-level work
    And a response is unsent or other Case work remains pending
    When the batch is finalized
    Then eligible source submissions may be closed
    And the Case remains Pending

  @approval_needed
  Scenario: Notify auditors before an approved participant move
    Given a participant move has been confirmed
    And relevant upcoming Audits have assigned auditors
    When the move notice is approved
    Then the auditor receives the approved old and new address and effective-date details
    And the notice outcome is recorded for retry-safe follow-up
```

**Evidence note:** Response generation and operator send confirmation are current; actual delivery is outside Python's control. Source submissions and the Salesforce Case have separate status outcomes. Issue #130 proposes an auditor-facing notice but sender/reply-to behavior remains unsettled. Membership notice proposals are tracked in #135.

## Processing summaries and audit trail

**Evidence:** `review_queue.py` (`ReviewQueueStore`, parent status); `process_profile_updates.py` (audit append, handoff and workflow results); diagnostic sections 3, 5, and 7; pseudocode sections 1, 3, and 5; `tests/test_review_queue.py`, `tests/test_process_profile_updates.py`.

**Issues:** #117, #120, #123, #125, #132.

```gherkin
Feature: Explain processing outcomes and retain an audit trail

  @observed_current
  Scenario: Record the decision and outcome for a reviewed item
    Given a proposal or request has been reviewed
    When the review outcome is saved
    Then the audit records the decision and resulting action or handoff
    And the queue records the item's workflow status

  @discrepancy
  Scenario: Report queue completion without implying every change was written
    Given a queue item has a completed status
    And its outcome was a no-op, rejection, or verified manual action
    When a processing summary is presented
    Then the summary distinguishes the queue status from the Salesforce write outcome

  @approval_needed
  Scenario: Show an operator a concise summary of changed work and follow-up
    Given processing includes completed changes and unresolved handoffs
    When the batch summary is produced
    Then it reports the changed count without guessing what was applied
    And it identifies required follow-up and its recorded owner
```

**Discrepancy:** Current queue state and audit outcomes are separate local artifacts; a completed status is not proof of a Salesforce write. Issue #132 asks to show changed count and required follow-up without guessing an outcome. Whether every handoff must have an assigned named owner is unresolved.

## Interface independence and future web review

**Evidence:** `review_ui.py` typed review events and `ReviewUI`; `process_profile_updates.py` review decisions; `cli_review_ui.py`; issue #24; modernization discovery and current implementation analysis.

**Issues:** #24 (closed UI-neutral interface), #114, #125, #126, #128 (open modernization work).

```gherkin
Feature: Keep business review decisions available across interfaces

  @confirmed_intent
  Scenario: Present the same review decision through different interfaces
    Given a proposal requires a reviewer decision
    When it is presented through an approved review interface
    Then the same business choices and consequences are available
    And the interface does not change the underlying Salesforce action

  @approval_needed
  Scenario: Resume review using shared durable decisions
    Given a reviewer saves decisions in one session
    When an authorized reviewer resumes through another supported interface
    Then the saved decisions and remaining work are visible
    And the reviewer identity and action history are retained
```

**Evidence note:** The current Python review contract is UI-neutral, while a browser workflow, shared hosting/storage, reviewer identity, and cross-device persistence are proposed in open issues. Do not infer those capabilities from the existing protocol or CLI tests.
