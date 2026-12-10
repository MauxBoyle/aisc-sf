"""Interactive, audited processing for staged Profile Update submissions."""

from __future__ import annotations

import csv
import errno
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from difflib import SequenceMatcher
from enum import StrEnum
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from .account_roles import (
    ACCOUNT_ROLE_DEFINITIONS,
    QUALIFYING_CERTIFICATION_STATUSES,
    RoleDefinition,
)
from .contact_normalization import normalize_contact_value
from .contact_resolution import (
    ContactResolution,
    ContactResolutionClassification,
    ContactSource,
    contact_snapshot,
    family_account_ids,
    is_generic_mailbox,
    normalize_email,
    resolve_contact,
)
from .filesystem import sync_directory
from .participant_user_provisioning import (
    ParticipantUserProvisioningError,
    ParticipantUserProvisioningService,
    ProvisioningConfigurationError,
    ProvisioningOutcome,
)
from .profile_updates import AutomationCounts, escape_soql_string
from .queried_fields import (
    ACCOUNT_HISTORY_FIELDS,
    ACCOUNT_REVIEW_FIELDS,
    CONTACT_REVIEW_FIELDS,
    PROFILE_AUDIT_FIELDS,
    SUBMISSION_FIELDS,
)
from .review_decisions import ReviewDecisionPending, ReviewDecisionStore
from .review_queue import (
    CaseBatch as QueuedCaseBatch,
)
from .review_queue import (
    QueueBlocker,
    QueuePhase,
    QueueStatus,
    ReviewQueueManifest,
    ReviewQueueStore,
    build_review_queue,
    iter_changes,
    read_review_queue,
    stable_queue_id,
    write_review_queue,
)
from .review_ui import (
    AccountHistory,
    AcknowledgementAnswer,
    AcknowledgementQuestion,
    ChoiceAnswer,
    ChoiceQuestion,
    ConflictCandidate,
    ContactCard,
    ContactComparison,
    ContactComparisonRow,
    ContactFieldConflict,
    ContextLine,
    FreeTextAnswer,
    FreeTextQuestion,
    Heading,
    MappingComparison,
    MappingComparisonRow,
    Notice,
    ParentAccountChildValue,
    ParentAccountConflict,
    ParentAccountFieldConflict,
    ParentAccountHierarchyConflict,
    ParentAccountNoActiveChildren,
    ProfileUpdateOverviewRow,
    ResponseEmail,
    ReviewAnswer,
    ReviewChoice,
    ReviewEvent,
    ReviewQuestion,
    ReviewQueueSnapshot,
    ReviewUI,
    ScalarComparison,
    StagedRowSummary,
    StyledText,
    UnsupportedReviewInteractionError,
    ValidationFeedback,
    ValueFragment,
    ValueOrigin,
    WarningNotice,
    styled,
)
from .reviewer_identity import ReviewerIdentity
from .salesforce import SalesforceClient, SalesforceError
from .salesforce_enums import CaseStatus, ProfileChangeStatus
from .stage_profile_updates import (
    CSV_COLUMNS,
    ProfileUpdateStagingService,
    StagingResult,
    _write_companion_csvs,
    write_staged_profile_updates,
)

CHICAGO = ZoneInfo("America/Chicago")
STAGE_SEPARATOR = "=" * 72
ITEM_SEPARATOR = "-" * 72

ACCOUNT_PROPOSALS = [
    ("revised_company_name", "Revised_Company_Name__c", "Name", "Company Name"),
    (
        "revised_company_owner",
        "Revised_Company_Owner__c",
        "Company_Owner__c",
        "Company Owner",
    ),
    (
        "revised_facility_street",
        "Revised_Facility_Street__c",
        "BillingStreet",
        "Billing Street",
    ),
    (
        "revised_facility_city",
        "Revised_Facility_City__c",
        "BillingCity",
        "Billing City",
    ),
    (
        "revised_facility_state",
        "Revised_Facility_State__c",
        "BillingState",
        "Billing State",
    ),
    (
        "revised_facility_zip",
        "Revised_Facility_Zip__c",
        "BillingPostalCode",
        "Billing ZIP",
    ),
    (
        "revised_facility_country",
        "Revised_Facility_Country__c",
        "BillingCountry",
        "Billing Country",
    ),
]

CONTACT_SUFFIX_FIELDS = [
    ("first_name", "FirstName", "First Name"),
    ("last_name", "LastName", "Last Name"),
    ("title", "Title", "Title"),
    ("email", "Email", "Email"),
    ("phone", "Phone", "Phone"),
]

CONTACT_FIELD_LABELS = {
    "AccountId": "Account ID",
    **{
        contact_field: field_label
        for _, contact_field, field_label in CONTACT_SUFFIX_FIELDS
    },
}

ACCOUNT_EMAIL_OPENING = (
    "Thank you for updating your information with AISC. The changes are "
    "summarized below. An updated Participant Portal login will be sent by a "
    "separate email, if needed. Unless otherwise noted, previous contacts will "
    "remain in the {account_name} contact list."
)


class ProcessingError(RuntimeError):
    """The interactive workflow could not finish safely."""


class ProcessingInterrupted(ProcessingError):
    """The reviewer interrupted processing before the batch was finalized."""


class _ParentPreflightInterrupted(ProcessingInterrupted):
    """The reviewer interrupted before a blocked Parent batch made any write."""


class ProcessingStoppedEarly(Exception):
    """The reviewer deliberately stopped before the current row was reviewed."""


class ReviewDecision(StrEnum):
    """The only decisions allowed for a real Salesforce change."""

    APPLY_AUTOMATICALLY = "apply automatically"
    MAKE_MANUALLY = "make manually"
    WILL_NOT_BE_MADE = "will not be made"


class ActionStatus(StrEnum):
    """Durable outcomes written to the JSON Lines audit."""

    APPLIED = "applied"
    VERIFIED_MANUAL = "verified manually"
    REJECTED = "rejected"
    NOOP = "no-op"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    STOPPED_EARLY = "stopped early"
    DEFERRED_MANUAL = "deferred manual follow-up"
    HANDED_OFF = "handed off to operator"


_FINAL_VALUE_UNSET = object()


@dataclass(frozen=True)
class ChangeProposal:
    """One proposed field or record change shown to the reviewer."""

    source_submission_ids: tuple[str, ...]
    case_id: str
    account_id: str
    account_name: str
    submitter_email: str
    target_object: str
    target_record_id: str
    field_name: str
    label: str
    original_value: Any
    proposed_value: Any
    case_number: str = ""
    context: str = ""
    warnings: str = ""
    classification: str = ""
    comparison_key: str = ""
    candidates: tuple[dict[str, Any], ...] = ()
    selected_contact: dict[str, Any] | None = None
    reason: str = ""
    confidence: str = ""


@dataclass(frozen=True)
class ActionResult:
    """The reviewer decision and the resulting Salesforce outcome."""

    proposal: ChangeProposal
    decision: ReviewDecision | None
    status: ActionStatus
    action: str = ""
    error: str = ""
    error_code: str = ""
    salesforce_message: str = ""
    final_value: Any = _FINAL_VALUE_UNSET


@dataclass
class CaseBatch:
    """All staged rows that belong to one Account and one Case."""

    account_id: str
    case_id: str
    case_number: str
    rows: list[dict[str, str]]
    earliest_submission: datetime
    earliest_key_update: datetime | None = None

    @property
    def source_submission_ids(self) -> tuple[str, ...]:
        """Return source IDs in stable first-seen order."""
        return tuple(
            dict.fromkeys(
                source_id
                for row in self.rows
                for source_id in _json_string_list(row["source_submission_ids"])
            )
        )


@dataclass(frozen=True)
class _ParentRouting:
    """Fresh one-level Account routing selected before a Case batch writes."""

    submitted_account: dict[str, Any]
    direct_children: tuple[dict[str, Any], ...]
    target_accounts: tuple[dict[str, Any], ...]
    conflicts: tuple[ParentAccountFieldConflict, ...] = ()
    target_qualifies: bool = False
    hierarchy_conflict_children: tuple[dict[str, Any], ...] = ()

    @property
    def is_parent(self) -> bool:
        """Return whether a non-qualifying target routes work through children."""
        return bool(self.direct_children) and not self.target_qualifies

    @property
    def blocked(self) -> bool:
        """Return whether the hierarchy cannot safely receive automatic writes."""
        return bool(self.hierarchy_conflict_children) or (
            not self.target_qualifies
            and (not self.target_accounts or bool(self.conflicts))
        )


@dataclass(frozen=True)
class ProcessingResult:
    """Artifacts and counts returned after interactive review."""

    staging_path: Path
    audit_path: Path
    response_path: Path
    queue_path: Path
    completed_batches: int
    pending_batches: int
    stopped_early: bool = False


@dataclass(frozen=True)
class StagingSession:
    """One atomically published, identifiable review data set."""

    session_id: str
    path: Path
    csv_path: Path
    queue_path: Path
    row_count: int
    warning_count: int


SESSION_ID_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z(?:-\d{2,})?$")


@dataclass(frozen=True)
class _RoleResponse:
    """One completed submitted role, consolidated for response-email text."""

    account_name: str
    submitter_email: str
    label: str
    contact_details: str
    previous_details: str
    changed: bool


@dataclass(frozen=True)
class _RoleContactSnapshot:
    """One Account role and Contact copied before the batch starts writing."""

    contact_id: str
    contact: dict[str, Any] | None


@dataclass
class _ResolvedContact:
    """The runtime outcome for one batch-wide email resolution."""

    resolution: ContactResolution
    contact_id: str = ""
    ignored: bool = False
    contact_results: list[ActionResult] | None = None


@dataclass
class _ContactWorkItem:
    """Fresh proposals that resolve to one Salesforce Contact."""

    key: str
    resolution: ContactResolution
    row: dict[str, str]
    proposals: dict[str, dict[str, list[ContactSource]]]
    source_keys: set[tuple[str, str, str]]
    contact_id: str = ""
    ignored: bool = False
    original_contact: dict[str, Any] | None = None
    current_contact: dict[str, Any] | None = None
    reconciled: dict[str, str] | None = None
    write_values: dict[str, str] | None = None
    handoff_reasons: tuple[str, ...] = ()
    decisions: dict[str, ReviewDecision] | None = None
    results: dict[str, ActionResult] | None = None
    submitter_assigned: bool = False
    name_identity_review: bool = False
    incumbent_contact: dict[str, Any] | None = None
    account_ids: set[str] = field(default_factory=set)
    identity_confirmed: bool = False

    @property
    def sources(self) -> list[ContactSource]:
        """Return every source once, preserving collection order."""
        unique: dict[tuple[str, str, str], ContactSource] = {}
        for values in self.proposals.values():
            for proposal_sources in values.values():
                for source in proposal_sources:
                    unique.setdefault(
                        (source.kind, source.role, source.submission_id), source
                    )
        return list(unique.values())

    @property
    def source_submission_ids(self) -> tuple[str, ...]:
        """Return submission IDs represented by this Contact."""
        return tuple(
            dict.fromkeys(
                source.submission_id for source in self.sources if source.submission_id
            )
        )


class _QueuePublishingClient:
    """Forward Salesforce calls and bracket every mutation with a snapshot."""

    _MUTATIONS = {"create_record", "update_record", "post_feed_message"}

    def __init__(self, client: Any, publish: Callable[[], None]):
        self._client = client
        self._publish = publish

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._client, name)
        if name not in self._MUTATIONS or not callable(attribute):
            return attribute

        def mutation(*args: Any, **kwargs: Any) -> Any:
            """Publish queue snapshots before and after one Salesforce mutation."""
            self._publish()
            try:
                return attribute(*args, **kwargs)
            finally:
                self._publish()

        return mutation


class ProfileUpdateProcessingWorkflow:
    """Expose session staging, Case preparation, and interactive review."""

    def __init__(
        self,
        case_service: Any,
        staging_service: ProfileUpdateStagingService,
        processor: InteractiveProfileUpdateProcessor,
        *,
        staging_writer: Callable[
            [list[dict[str, str]], Path], Path
        ] = write_staged_profile_updates,
        output_fn: Callable[[str], None] = print,
    ):
        self.case_service = case_service
        self.staging_service = staging_service
        self.processor = processor
        self.staging_writer = staging_writer
        self.output_fn = output_fn

    def run(self, output_dir: Path) -> ProcessingResult | Any:
        """Compose the production workflow as stage, prepare, then review."""
        if self.staging_writer is write_staged_profile_updates:
            session = self.stage(output_dir)
            self.prepare(session.session_id, output_dir)
            return self.review(session.session_id, output_dir)

        # Preserve compatibility for injected pre-session test adapters and
        # third-party callers that provide the older CSV-only writer contract.
        prepare_queue = getattr(self.processor, "prepare_review_queue", None)
        if prepare_queue is not None:
            return self._run_with_preflight_queue(output_dir, prepare_queue)

        # Compatibility path for small injected processors that predate the
        # queue interface.  The production processor always uses the preflight
        # path above.
        resolve_accounts = getattr(
            self.processor, "resolve_missing_submission_accounts", None
        )
        if resolve_accounts is not None:
            self.output_fn(_section_heading("Resolving Submission Accounts"))
            repaired = resolve_accounts()
            self.output_fn(
                f"Submission Account resolution complete: {repaired} repaired."
            )

        self.output_fn(_section_heading("Preparing Profile Update Cases"))
        counts: AutomationCounts = self.case_service.run()
        if counts.failed:
            details = "; ".join(getattr(self.case_service, "errors", []))
            suffix = f": {details}" if details else ""
            raise ProcessingError(
                f"{counts.failed} required Case operation(s) failed{suffix}"
            )
        self.output_fn("Case preparation complete.")

        self.output_fn(_section_heading("Staging Profile Updates"))
        staged: StagingResult = self.staging_service.stage()
        self.output_fn(f"Staging complete: {len(staged.rows)} row(s).")

        self.output_fn(_section_heading("Publishing staging CSV"))
        staging_path = self.staging_writer(staged.rows, output_dir)
        csv_path = staging_path / "profile_updates.csv"
        self.output_fn(f"Staging CSV published: {csv_path}")

        self.output_fn(_section_heading("Validating published staging CSV"))
        rows = read_staged_profile_updates(csv_path)
        self.output_fn(f"Staging CSV validated: {len(rows)} row(s).")

        self.output_fn(_section_heading("Starting interactive review"))
        result = self.processor.review(rows, staging_path)
        if isinstance(result, ProcessingResult):
            return ProcessingResult(
                staging_path=staging_path,
                audit_path=result.audit_path,
                response_path=result.response_path,
                queue_path=result.queue_path,
                completed_batches=result.completed_batches,
                pending_batches=result.pending_batches,
                stopped_early=result.stopped_early,
            )
        return result

    def stage(self, output_dir: Path) -> StagingSession:
        """Capture current New submissions and atomically publish both artifacts."""
        self.output_fn(_section_heading("Staging Profile Update session"))
        staged: StagingResult = self.staging_service.stage()
        session = publish_staging_session(
            staged.rows,
            output_dir,
            warning_count=staged.warning_count,
            companion_rows=staged.companion_rows,
            now=getattr(self.processor, "now", None),
        )
        self.output_fn(f"Staging session published: {session.session_id}")
        self.output_fn(f"Staging CSV: {session.csv_path}")
        self.output_fn(f"Review queue: {session.queue_path}")
        return session

    def prepare(self, session_id: str, output_dir: Path) -> AutomationCounts:
        """Create or reuse Cases for captured submissions that have Accounts."""
        session, rows, manifest = load_staging_session(output_dir, session_id)
        self._load_processor_queue(rows, session.path, resume=True)
        eligible_ids = _submission_ids(rows, require_account=True).intersection(
            _unfinished_setup_submission_ids(manifest, "Case", "Case")
        )
        if not eligible_ids:
            self.output_fn(
                "No captured submissions with Accounts need Case preparation."
            )
            return AutomationCounts()

        self.output_fn(_section_heading("Preparing Profile Update Cases"))
        self.processor.transition_setup(
            "Case",
            "Case",
            QueueStatus.IN_PROGRESS,
            submission_ids=eligible_ids,
            preserve_completed=True,
        )
        try:
            counts = self._run_case_service_with_snapshots(eligible_ids)
        except Exception:
            self.processor.transition_setup(
                "Case",
                "Case",
                QueueStatus.FAILED,
                submission_ids=eligible_ids,
                preserve_completed=True,
            )
            raise
        for assignment in getattr(self.case_service, "contact_assignments", []):
            audit_path = session.path / "review_audit.jsonl"
            entry = {
                "source_submission_ids": [assignment["source_submission_id"]],
                "case_id": assignment["case_id"],
                "account_id": assignment["account_id"],
                "target_object": "Case",
                "target_record_id": assignment["case_id"],
                "field": "ContactId",
                "label": "Case Contact from newest Profile Update submitter",
                "original_value": assignment["original_contact_id"],
                "proposed_value": assignment["contact_id"],
                "final_value": assignment["contact_id"],
                "decision": "apply automatically",
                "action": "assign newest submitter Contact to Case",
                "result": ActionStatus.APPLIED.value,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            with audit_path.open("a", encoding="utf-8") as audit_file:
                audit_file.write(json.dumps(entry, ensure_ascii=False) + "\n")
                audit_file.flush()
                os.fsync(audit_file.fileno())
        if counts.failed:
            self.processor.transition_setup(
                "Case",
                "Case",
                QueueStatus.FAILED,
                submission_ids=eligible_ids,
                preserve_completed=True,
            )
            details = "; ".join(getattr(self.case_service, "errors", []))
            suffix = f": {details}" if details else ""
            raise ProcessingError(
                f"{counts.failed} required Case operation(s) failed{suffix}"
            )
        self.processor.transition_setup(
            "Case",
            "Case",
            QueueStatus.COMPLETED,
            outcome=ActionStatus.APPLIED.value,
            submission_ids=eligible_ids,
            preserve_completed=True,
        )
        self.output_fn(
            "Case preparation complete: "
            f"{counts.created} created, {counts.reused} reused, "
            f"{counts.skipped} skipped, "
            f"{counts.deferred_manual} manual follow-up required."
        )
        for followup in getattr(self.case_service, "deferred_followups", []):
            self.output_fn(f"Manual follow-up: {followup}")
        return counts

    def review(self, session_id: str, output_dir: Path) -> ProcessingResult:
        """Resume and review one exact, already-published staging session."""
        session, rows, manifest = load_staging_session(output_dir, session_id)
        self._load_processor_queue(rows, session.path, resume=True)
        completed_submission_ids = _completed_submission_ids_from_audit(
            session.path / "review_audit.jsonl"
        )
        if manifest.batches and all(
            batch.status is QueueStatus.COMPLETED
            and {
                source_id
                for row in batch.rows
                for source_id in row.source_submission_ids
            }.issubset(completed_submission_ids)
            for batch in manifest.batches
        ):
            self.output_fn(f"Staging session {session_id} is already complete.")
            return ProcessingResult(
                staging_path=session.path,
                audit_path=session.path / "review_audit.jsonl",
                response_path=session.path / "response_emails.txt",
                queue_path=session.queue_path,
                completed_batches=len(manifest.batches),
                pending_batches=0,
            )

        captured_ids = _submission_ids(rows)
        missing_account_ids = _submission_ids(rows, require_missing_account=True)
        verified_repaired_ids: set[str] = set()
        if missing_account_ids:
            self.processor.transition_setup(
                "Company_Profile_Change__c",
                "Account__c",
                QueueStatus.IN_PROGRESS,
                submission_ids=missing_account_ids,
                preserve_completed=True,
            )
            try:
                repaired = self.processor.resolve_missing_submission_accounts(
                    missing_account_ids
                )
                account_check: StagingResult = self.staging_service.stage(captured_ids)
                if _submission_ids(account_check.rows) != captured_ids:
                    raise ProcessingError(
                        "Salesforce Account verification did not return the exact "
                        "captured submission IDs."
                    )
                unresolved_ids = _submission_ids(
                    account_check.rows, require_missing_account=True
                ).intersection(missing_account_ids)
                if unresolved_ids:
                    raise ProcessingError(
                        "Not every captured submission with a blank Account was repaired."
                    )
                verified_repaired_ids = missing_account_ids - unresolved_ids
            except Exception:
                self.processor.transition_setup(
                    "Company_Profile_Change__c",
                    "Account__c",
                    QueueStatus.FAILED,
                    submission_ids=missing_account_ids,
                    preserve_completed=True,
                )
                raise
            self.processor.transition_setup(
                "Company_Profile_Change__c",
                "Account__c",
                QueueStatus.COMPLETED,
                outcome=ActionStatus.APPLIED.value,
                submission_ids=missing_account_ids,
                preserve_completed=True,
            )
            self.output_fn(
                f"Submission Account resolution complete: {repaired} repaired."
            )

        case_submission_ids = _unfinished_setup_submission_ids(
            manifest, "Case", "Case"
        ).union(verified_repaired_ids)
        if case_submission_ids:
            self.processor.transition_setup(
                "Case",
                "Case",
                QueueStatus.IN_PROGRESS,
                submission_ids=case_submission_ids,
                preserve_completed=True,
            )
            try:
                counts = self._run_case_service_with_snapshots(case_submission_ids)
            except Exception:
                self.processor.transition_setup(
                    "Case",
                    "Case",
                    QueueStatus.FAILED,
                    submission_ids=case_submission_ids,
                    preserve_completed=True,
                )
                raise
            if counts.failed:
                self.processor.transition_setup(
                    "Case",
                    "Case",
                    QueueStatus.FAILED,
                    submission_ids=case_submission_ids,
                    preserve_completed=True,
                )
                details = "; ".join(getattr(self.case_service, "errors", []))
                suffix = f": {details}" if details else ""
                raise ProcessingError(
                    f"{counts.failed} required Case operation(s) failed{suffix}"
                )
            self.processor.transition_setup(
                "Case",
                "Case",
                QueueStatus.COMPLETED,
                outcome=ActionStatus.APPLIED.value,
                submission_ids=case_submission_ids,
                preserve_completed=True,
            )

        refreshed: StagingResult = self.staging_service.stage(captured_ids)
        refreshed_ids = _submission_ids(refreshed.rows)
        if refreshed_ids != captured_ids:
            raise ProcessingError(
                "Salesforce refresh did not return the exact captured submission IDs."
            )
        _replace_staged_profile_updates(
            session.csv_path, refreshed.rows, refreshed.companion_rows
        )
        rows = read_staged_profile_updates(session.csv_path)
        self.processor.refresh_review_queue(rows)
        return self.processor.review(rows, session.path)

    def _load_processor_queue(
        self, rows: list[dict[str, str]], artifact_dir: Path, *, resume: bool
    ) -> ReviewQueueManifest:
        loader = getattr(self.processor, "load_review_queue", None)
        if loader is None:
            return self.processor.prepare_review_queue(rows, artifact_dir)
        return loader(rows, artifact_dir, resume=resume)

    def _run_with_preflight_queue(
        self,
        output_dir: Path,
        prepare_queue: Callable[[list[dict[str, str]], Path], Any],
    ) -> ProcessingResult | Any:
        """Publish a complete queue before the first question or write."""
        self.output_fn(_section_heading("Read-only Profile Update preflight"))
        staged: StagingResult = self.staging_service.stage()
        self.output_fn(f"Preflight staging complete: {len(staged.rows)} row(s).")

        self.output_fn(_section_heading("Publishing preflight artifacts"))
        staging_path = self.staging_writer(staged.rows, output_dir)
        csv_path = staging_path / "profile_updates.csv"
        rows = read_staged_profile_updates(csv_path)
        prepare_queue(rows, staging_path)
        self.output_fn(
            f"Preflight queue published: {staging_path / 'review_queue.json'}"
        )

        resolve_accounts = getattr(
            self.processor, "resolve_missing_submission_accounts", None
        )
        if resolve_accounts is not None:
            self.processor.transition_setup(
                "Company_Profile_Change__c", "Account__c", QueueStatus.IN_PROGRESS
            )
            try:
                repaired = resolve_accounts()
            except Exception:
                self.processor.transition_setup(
                    "Company_Profile_Change__c", "Account__c", QueueStatus.FAILED
                )
                raise
            self.processor.transition_setup(
                "Company_Profile_Change__c",
                "Account__c",
                QueueStatus.COMPLETED,
                outcome=ActionStatus.APPLIED.value,
            )
            self.output_fn(
                f"Submission Account resolution complete: {repaired} repaired."
            )

        self.output_fn(_section_heading("Preparing Profile Update Cases"))
        self.processor.transition_setup("Case", "Case", QueueStatus.IN_PROGRESS)
        try:
            counts: AutomationCounts = self._run_case_service_with_snapshots()
        except Exception:
            self.processor.transition_setup("Case", "Case", QueueStatus.FAILED)
            raise
        if counts.failed:
            self.processor.transition_setup("Case", "Case", QueueStatus.FAILED)
            details = "; ".join(getattr(self.case_service, "errors", []))
            suffix = f": {details}" if details else ""
            raise ProcessingError(
                f"{counts.failed} required Case operation(s) failed{suffix}"
            )
        self.processor.transition_setup(
            "Case",
            "Case",
            QueueStatus.COMPLETED,
            outcome=ActionStatus.APPLIED.value,
        )
        self.output_fn("Case preparation complete.")

        self.output_fn(_section_heading("Refreshing staged Profile Updates"))
        refreshed: StagingResult = self.staging_service.stage()
        _replace_staged_profile_updates(
            csv_path, refreshed.rows, refreshed.companion_rows
        )
        rows = read_staged_profile_updates(csv_path)
        self.processor.refresh_review_queue(rows)
        self.output_fn(f"Staging refresh complete: {len(rows)} row(s).")

        self.output_fn(_section_heading("Starting interactive review"))
        result = self.processor.review(rows, staging_path)
        if isinstance(result, ProcessingResult):
            return replace(
                result,
                staging_path=staging_path,
            )
        return result

    def _run_case_service_with_snapshots(
        self, submission_ids: set[str] | None = None
    ) -> AutomationCounts:
        """Observe writes made inside the separate Case preparation service."""
        client = getattr(self.case_service, "client", None)
        publish = getattr(self.processor, "_publish_queue_snapshot", None)
        if client is None or publish is None:
            return (
                self.case_service.run()
                if submission_ids is None
                else self.case_service.run(submission_ids)
            )
        self.case_service.client = _QueuePublishingClient(client, publish)
        try:
            return (
                self.case_service.run()
                if submission_ids is None
                else self.case_service.run(submission_ids)
            )
        finally:
            self.case_service.client = client


def publish_staging_session(
    rows: list[dict[str, str]],
    output_dir: Path,
    *,
    warning_count: int = 0,
    companion_rows: dict[str, list[dict[str, str]]] | None = None,
    now: datetime | None = None,
) -> StagingSession:
    """Publish a complete session with an atomically claimed ID.

    On POSIX, ``os.rename`` atomically publishes a directory and refuses to
    replace a non-empty destination. On Windows, it refuses every existing
    destination. Published sessions are non-empty, so a collision can safely
    retry the next suffix. The temporary and output directories must share a
    filesystem.
    """
    timestamp = _aware_datetime(now or datetime.now(UTC)).astimezone(UTC)
    base_session_id = timestamp.strftime("%Y-%m-%dT%H-%M-%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    suffix = 0
    while True:
        session_id = (
            base_session_id if suffix == 0 else f"{base_session_id}-{suffix:02d}"
        )
        final_path = output_dir / session_id
        temporary_path = output_dir / f".{session_id}-{uuid4().hex}.tmp"
        try:
            temporary_path.mkdir()
            csv_path = temporary_path / "profile_updates.csv"
            with csv_path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
                output.flush()
                os.fsync(output.fileno())
            _write_companion_csvs(temporary_path, companion_rows)
            write_review_queue(
                build_review_queue(rows, now=timestamp),
                temporary_path / "review_queue.json",
            )
            sync_directory(temporary_path)
        except Exception:
            shutil.rmtree(temporary_path, ignore_errors=True)
            raise

        try:
            os.rename(temporary_path, final_path)
        except OSError as error:
            shutil.rmtree(temporary_path, ignore_errors=True)
            if error.errno in {errno.EEXIST, errno.ENOTEMPTY}:
                suffix += 1
                continue
            raise

        sync_directory(output_dir)
        return StagingSession(
            session_id=session_id,
            path=final_path,
            csv_path=final_path / "profile_updates.csv",
            queue_path=final_path / "review_queue.json",
            row_count=len(rows),
            warning_count=warning_count,
        )


def load_staging_session(
    output_dir: Path, session_id: str
) -> tuple[StagingSession, list[dict[str, str]], ReviewQueueManifest]:
    """Resolve one direct-child session and validate its two linked artifacts."""
    try:
        valid_timestamp = datetime.strptime(session_id[:20], "%Y-%m-%dT%H-%M-%SZ")
    except ValueError:
        valid_timestamp = None
    if not SESSION_ID_PATTERN.fullmatch(session_id) or valid_timestamp is None:
        raise ProcessingError(
            "Invalid staging session ID. Use the exact ID printed by the stage command."
        )
    root = output_dir.resolve()
    path = output_dir / session_id
    if not path.exists() or not path.is_dir() or path.is_symlink():
        raise ProcessingError(f"Staging session does not exist: {session_id}")
    if path.resolve().parent != root:
        raise ProcessingError("Staging session must be a direct child of --output-dir.")
    csv_path = path / "profile_updates.csv"
    queue_path = path / "review_queue.json"
    for artifact in (csv_path, queue_path):
        if not artifact.is_file() or artifact.is_symlink():
            raise ProcessingError(
                f"Staging session artifact is missing: {artifact.name}"
            )
    rows = read_staged_profile_updates(csv_path)
    try:
        manifest = read_review_queue(queue_path)
    except ValueError as error:
        raise ProcessingError(str(error)) from error
    csv_ids = _submission_ids(rows)
    queue_ids = {
        source_id
        for batch in manifest.batches
        for row in batch.rows
        for source_id in row.source_submission_ids
    }
    if csv_ids != queue_ids:
        raise ProcessingError(
            "Staging CSV and review queue contain different submission IDs."
        )
    warning_count = sum(
        len(row.get("warnings", "").splitlines())
        for row in rows
        if row.get("warnings", "")
    )
    return (
        StagingSession(
            session_id=session_id,
            path=path,
            csv_path=csv_path,
            queue_path=queue_path,
            row_count=len(rows),
            warning_count=warning_count,
        ),
        rows,
        manifest,
    )


def _submission_ids(
    rows: list[dict[str, str]],
    *,
    require_account: bool = False,
    require_missing_account: bool = False,
) -> set[str]:
    selected: set[str] = set()
    for row in rows:
        has_account = bool(row.get("account_id", "").strip())
        if require_account and not has_account:
            continue
        if require_missing_account and has_account:
            continue
        selected.update(_json_string_list(row["source_submission_ids"]))
    return selected


def _unfinished_setup_submission_ids(
    manifest: ReviewQueueManifest, object_name: str, field: str
) -> set[str]:
    return {
        source_id
        for change in iter_changes(manifest)
        if change.phase is QueuePhase.SETUP
        and change.salesforce.object_name == object_name
        and change.field == field
        and change.status is not QueueStatus.COMPLETED
        for source_id in change.source_submission_ids
    }


def _completed_submission_ids_from_audit(path: Path) -> set[str]:
    """Return submissions with a durable successful review-finalization entry."""
    if not path.is_file():
        return set()
    completed: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise ProcessingError(f"Review audit could not be read: {error}") from error
    for number, line in enumerate(lines, start=1):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as error:
            raise ProcessingError(
                f"Review audit line {number} is not valid JSON."
            ) from error
        if not isinstance(entry, dict):
            raise ProcessingError(f"Review audit line {number} is not a JSON object.")
        if (
            entry.get("target_object") == "Company_Profile_Change__c"
            and entry.get("field") == "Status__c"
            and entry.get("proposed_value") == ProfileChangeStatus.CLOSED
            and entry.get("result")
            in {
                ActionStatus.APPLIED.value,
                ActionStatus.NOOP.value,
                ActionStatus.VERIFIED_MANUAL.value,
            }
        ):
            record_id = entry.get("target_record_id")
            if isinstance(record_id, str) and record_id:
                completed.add(record_id)
    return completed


def read_staged_profile_updates(path: Path) -> list[dict[str, str]]:
    """Read and validate the exact CSV that was published for review."""
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source, strict=True)
            missing = [
                column
                for column in CSV_COLUMNS
                if column not in (reader.fieldnames or [])
            ]
            if missing:
                raise ProcessingError(
                    "Staging CSV is missing required columns: " + ", ".join(missing)
                )
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as error:
        raise ProcessingError(f"Staging CSV could not be read: {error}") from error
    for number, row in enumerate(rows, start=2):
        try:
            source_ids = _json_string_list(row["source_submission_ids"])
        except (TypeError, ValueError) as error:
            raise ProcessingError(
                f"Staging CSV row {number} has invalid source submission IDs."
            ) from error
        if not source_ids:
            raise ProcessingError(
                f"Staging CSV row {number} has no source submission IDs."
            )
        raw_contact_resolutions = row.get("contact_resolutions", "")
        if not isinstance(raw_contact_resolutions, str):
            raise ProcessingError(
                f"Staging CSV row {number} has invalid Contact resolutions."
            )
        contact_resolutions = raw_contact_resolutions.strip()
        if contact_resolutions:
            try:
                raw_resolutions = json.loads(contact_resolutions)
                if not isinstance(raw_resolutions, list):
                    raise TypeError
                for raw_resolution in raw_resolutions:
                    if not isinstance(raw_resolution, dict):
                        raise TypeError
                    ContactResolution.from_dict(raw_resolution)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ProcessingError(
                    f"Staging CSV row {number} has invalid Contact resolutions."
                ) from error
    return rows


def _replace_staged_profile_updates(
    path: Path,
    rows: list[dict[str, str]],
    companion_rows: dict[str, list[dict[str, str]]] | None = None,
) -> None:
    """Atomically refresh the CSV inside an already-published run folder."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        _write_companion_csvs(path.parent, companion_rows)
    finally:
        if temporary.exists():
            temporary.unlink()


def build_case_batches(
    rows: list[dict[str, str]], *, now: datetime | None = None
) -> list[CaseBatch]:
    """Group rows by Account/Case and put overdue Key Updates first."""
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in rows:
        case_id = row.get("case_id", "").strip()
        match_status = row.get("case_match_status", "").strip()
        if not case_id or match_status != "matched":
            names = row.get("source_submission_names", "")
            raise ProcessingError(
                f"Staging row {names} has a blocking Case match ({match_status or 'missing'})."
            )
        account_id = row.get("account_id", "").strip()
        if not account_id:
            raise ProcessingError(
                f"Case {case_id} has a staging row without an Account."
            )
        grouped.setdefault((account_id, case_id), []).append(row)

    batches: list[CaseBatch] = []
    for (account_id, case_id), batch_rows in grouped.items():
        batch_rows.sort(
            key=lambda row: (
                _required_datetime(row.get("earliest_submission_date", "")),
                tuple(sorted(_json_string_list(row["source_submission_ids"]))),
                stable_queue_id(
                    "staged_row",
                    object_name="Company_Profile_Change__c",
                    source_submission_ids=tuple(
                        _json_string_list(row["source_submission_ids"])
                    ),
                    target_context=f"account:{account_id}|case:{case_id}",
                ),
            )
        )
        earliest_submission = min(
            _required_datetime(row.get("earliest_submission_date", ""))
            for row in batch_rows
        )
        key_dates = [
            _required_datetime(row["earliest_key_update_date"])
            for row in batch_rows
            if row.get("has_key_updates") == "true"
            and row.get("earliest_key_update_date", "").strip()
        ]
        batches.append(
            CaseBatch(
                account_id=account_id,
                case_id=case_id,
                case_number=next(
                    (
                        row.get("case_number", "").strip()
                        for row in batch_rows
                        if row.get("case_number", "").strip()
                    ),
                    "",
                ),
                rows=batch_rows,
                earliest_submission=earliest_submission,
                earliest_key_update=min(key_dates) if key_dates else None,
            )
        )

    current = _aware_datetime(now or datetime.now(UTC))
    overdue_before = current - timedelta(days=7)
    batches.sort(
        key=lambda batch: (
            0
            if batch.earliest_key_update is not None
            and batch.earliest_key_update < overdue_before
            else 1,
            batch.earliest_submission,
            batch.account_id,
            batch.case_id,
            stable_queue_id(
                "case_batch",
                object_name="Case",
                source_submission_ids=batch.source_submission_ids,
                target_context=(f"account:{batch.account_id}|case:{batch.case_id}"),
            ),
        )
    )
    return batches


class _AuditWriter:
    def __init__(
        self,
        path: Path,
        now: Callable[[], datetime],
        reviewer: ReviewerIdentity,
    ):
        self.path = path
        self.now = now
        self.reviewer = reviewer
        self.output: TextIO | None = None

    def __enter__(self) -> _AuditWriter:
        self.output = self.path.open("a", encoding="utf-8")
        return self

    def __exit__(self, *args: Any) -> None:
        if self.output is not None:
            self.output.close()

    def append(self, result: ActionResult) -> None:
        """Write an audit event, then flush and sync it to disk."""
        if self.output is None:
            raise RuntimeError("Audit writer is not open.")
        proposal = result.proposal
        entry = {
            "source_submission_ids": list(proposal.source_submission_ids),
            "case_id": proposal.case_id,
            "case_number": proposal.case_number,
            "account_id": proposal.account_id,
            "submitter_email": proposal.submitter_email,
            "target_object": proposal.target_object,
            "target_record_id": proposal.target_record_id,
            "field": proposal.field_name,
            "label": proposal.label,
            "original_value": proposal.original_value,
            "proposed_value": proposal.proposed_value,
            "final_value": (
                result.final_value
                if result.final_value is not _FINAL_VALUE_UNSET
                else (
                    proposal.proposed_value
                    if result.status
                    in {
                        ActionStatus.APPLIED,
                        ActionStatus.VERIFIED_MANUAL,
                        ActionStatus.NOOP,
                    }
                    else proposal.original_value
                )
            ),
            "context": proposal.context,
            "warnings": proposal.warnings,
            "classification": proposal.classification,
            "comparison_key": proposal.comparison_key,
            "candidates": list(proposal.candidates),
            "selected_contact": proposal.selected_contact,
            "reason": proposal.reason,
            "confidence": proposal.confidence,
            "decision": result.decision.value if result.decision else "",
            "action": result.action,
            "result": result.status.value,
            "error": result.error,
            "error_code": result.error_code,
            "salesforce_message": result.salesforce_message,
            **self.reviewer.as_audit_fields(),
            "timestamp": self.now().astimezone(UTC).isoformat(),
        }
        self.output.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        self.output.flush()
        os.fsync(self.output.fileno())


class _ResponseWriter:
    def __init__(self, path: Path):
        self.path = path
        self.path.touch()

    def append(self, case_id: str, email: str, text: str) -> bool:
        """Append a response email once and return whether it was written.

        Returns:
            True when the response block was not already present.
        """
        block = f"Case {case_id}\nTo: {email}\n\n{text}\n\n"
        if block in self.path.read_text(encoding="utf-8"):
            return False
        with self.path.open("a", encoding="utf-8") as output:
            output.write(block)
            output.flush()
            os.fsync(output.fileno())
        return True


class InteractiveProfileUpdateProcessor:
    """Review each fresh Salesforce value and audit every decision immediately."""

    def __init__(
        self,
        client: SalesforceClient,
        ui: ReviewUI | None = None,
        *,
        input_fn: Callable[[str], str] | None = None,
        output_fn: Callable[[str], None] | None = None,
        now: datetime | None = None,
        participant_user_provisioning: ParticipantUserProvisioningService | None = None,
        provisioning_environment: dict[str, str] | None = None,
        pause_after_question: bool = False,
        reviewer_identity: ReviewerIdentity | None = None,
    ):
        self.client = client
        if ui is None:
            # Kept as a compatibility bridge for callers of the old constructor.
            # The application entry point constructs this adapter explicitly.
            from .cli_review_ui import CLIReviewUI

            ui = CLIReviewUI(
                input_fn=input_fn or input,
                output_fn=output_fn or print,
            )
        elif input_fn is not None or output_fn is not None:
            raise TypeError("Pass either ui or input_fn/output_fn, not both.")
        self.ui = ui
        self.now = _aware_datetime(now or datetime.now(UTC))
        self._audit: _AuditWriter | None = None
        self._queue_store: ReviewQueueStore | None = None
        self._active_change_id: str | None = None
        self._review_rows: list[dict[str, str]] | None = None
        self._resuming_session = False
        self._handoff_reasons: list[str] = []
        self._case_pending = False
        self._blank_pending_source_ids: set[str] = set()
        self._notation_cleanup_reminders: set[str] = set()
        self._decision_store: ReviewDecisionStore | None = None
        self._decision_session_id = ""
        self._decision_question_counts: dict[str, int] = {}
        self._active_case_id = ""
        self.participant_user_provisioning = participant_user_provisioning
        self.provisioning_environment = provisioning_environment
        self.pause_after_question = pause_after_question
        self.reviewer_identity = reviewer_identity or ReviewerIdentity.unknown()

    def prepare_review_queue(
        self, rows: list[dict[str, str]], artifact_dir: Path
    ) -> ReviewQueueManifest:
        """Build and publish the initial queue before any question or write."""
        manifest = build_review_queue(rows, now=self.now)
        self._queue_store = ReviewQueueStore(
            artifact_dir / "review_queue.json", manifest
        )
        self._resuming_session = False
        self._publish_queue_snapshot()
        return self._queue_store.manifest

    def load_review_queue(
        self,
        rows: list[dict[str, str]],
        artifact_dir: Path,
        *,
        resume: bool = False,
    ) -> ReviewQueueManifest:
        """Load the saved queue exactly, optionally resetting interrupted work."""
        manifest = read_review_queue(artifact_dir / "review_queue.json")
        row_ids = _submission_ids(rows)
        queue_ids = {
            source_id
            for batch in manifest.batches
            for row in batch.rows
            for source_id in row.source_submission_ids
        }
        if row_ids != queue_ids:
            raise ProcessingError(
                "Staging CSV and review queue contain different submission IDs."
            )
        self._queue_store = ReviewQueueStore(
            artifact_dir / "review_queue.json", manifest
        )
        self._resuming_session = True
        if resume:
            self._queue_store.resume()
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))
        return self._queue_store.manifest

    def refresh_review_queue(self, rows: list[dict[str, str]]) -> ReviewQueueManifest:
        """Refresh setup references while retaining stable item outcomes."""
        if self._queue_store is None:
            raise RuntimeError("Review queue has not been prepared.")
        self._queue_store.refresh(build_review_queue(rows, now=self.now))
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))
        return self._queue_store.manifest

    def transition_setup(
        self,
        object_name: str,
        field: str,
        status: QueueStatus,
        *,
        outcome: str | None = None,
        submission_ids: Collection[str] | None = None,
        preserve_completed: bool = False,
    ) -> None:
        """Transition every matching setup item and publish each snapshot."""
        if self._queue_store is None:
            return
        selected_ids = set(submission_ids or ())
        item_ids = [
            change.id
            for change in iter_changes(self._queue_store.manifest)
            if change.phase is QueuePhase.SETUP
            and change.salesforce.object_name == object_name
            and change.field == field
            and (
                submission_ids is None
                or bool(selected_ids.intersection(change.source_submission_ids))
            )
            and not (preserve_completed and change.status is QueueStatus.COMPLETED)
        ]
        for item_id in item_ids:
            self._queue_store.transition(item_id, status, outcome=outcome)
        if item_ids:
            self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _publish_queue_snapshot(self) -> None:
        """Persist and send the complete model through the UI-neutral boundary."""
        if self._queue_store is None:
            return
        self._queue_store.publish()
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _update_record(
        self, object_name: str, record_id: str, values: dict[str, Any]
    ) -> None:
        """Persist queue snapshots immediately around a Salesforce update."""
        self._publish_queue_snapshot()
        try:
            self.client.update_record(object_name, record_id, values)
        finally:
            self._publish_queue_snapshot()

    def _create_record(self, object_name: str, values: dict[str, Any]) -> str:
        """Persist queue snapshots immediately around a Salesforce create."""
        self._publish_queue_snapshot()
        try:
            return self.client.create_record(object_name, values)
        finally:
            self._publish_queue_snapshot()

    def _display_event(self, event: ReviewEvent) -> None:
        """Send a typed event to the injected renderer."""
        self.ui.display(event)

    def _ask_choice(self, question: ChoiceQuestion) -> str:
        """Ask a choice question and reject a mismatched UI answer."""
        self._publish_queue_snapshot()
        answer = self._ask_durably(question)
        if not isinstance(answer, ChoiceAnswer):
            raise UnsupportedReviewInteractionError(
                f"ChoiceQuestion requires ChoiceAnswer, got {type(answer).__name__}."
            )
        allowed = {choice.key: choice for choice in question.choices}
        if answer.choice.key not in allowed:
            raise UnsupportedReviewInteractionError(
                f"ChoiceAnswer key {answer.choice.key!r} is not available."
            )
        return answer.choice.key

    def _ask_free_text(self, question: FreeTextQuestion) -> str:
        """Ask a free-text question and reject a mismatched UI answer."""
        self._publish_queue_snapshot()
        answer = self._ask_durably(question)
        if not isinstance(answer, FreeTextAnswer):
            raise UnsupportedReviewInteractionError(
                f"FreeTextQuestion requires FreeTextAnswer, got {type(answer).__name__}."
            )
        return answer.text

    def _acknowledge(self, question: AcknowledgementQuestion) -> None:
        """Pause for acknowledgement and reject a mismatched UI answer."""
        self._publish_queue_snapshot()
        answer = self._ask_durably(question)
        if not isinstance(answer, AcknowledgementAnswer):
            raise UnsupportedReviewInteractionError(
                "AcknowledgementQuestion requires AcknowledgementAnswer, got "
                f"{type(answer).__name__}."
            )

    def _ask_durably(self, question: ReviewQuestion):
        """Persist the exact question before showing it and save its answer."""
        if self._decision_store is None:
            return self.ui.ask(question)
        question_data = _decision_question_data(question)
        fingerprint = hashlib.sha256(
            json.dumps(question_data, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:20]
        occurrence = self._decision_question_counts.get(fingerprint, 0)
        self._decision_question_counts[fingerprint] = occurrence + 1
        question_id = f"{self._active_case_id}:{fingerprint}:{occurrence}"
        pending = self._decision_store.save_question(
            self._decision_session_id,
            question_id,
            self._active_case_id or "",
            question_data,
        )
        saved = self._decision_store.get_answer(pending.session_id, question_id)
        if self.pause_after_question and saved is not None:
            return _restore_decision_answer(question, saved)
        if self.pause_after_question and saved is None:
            raise ReviewDecisionPending(pending)
        answer = self.ui.ask(question)
        answer_data = _decision_answer_data(answer)
        self._decision_store.validate_answer(question_data, answer_data)
        self._decision_store.submit_answer(
            pending.session_id,
            question_id,
            answer_data,
            (
                f"{pending.session_id}:{question_id}"
                if self.pause_after_question
                else str(uuid4())
            ),
        )
        return answer

    def resolve_missing_submission_accounts(
        self, submission_ids: Collection[str] | None = None
    ) -> int:
        """Let the reviewer repair blank Account lookups before Case creation."""
        selected_ids = set(submission_ids or ())
        where = f"Status__c = '{ProfileChangeStatus.NEW}' AND Account__c = NULL"
        if submission_ids is not None:
            if not selected_ids:
                return 0
            quoted_ids = ", ".join(
                f"'{escape_soql_string(record_id)}'"
                for record_id in sorted(selected_ids)
            )
            where += f" AND Id IN ({quoted_ids})"
        submissions = self.client.query_records(
            "Company_Profile_Change__c",
            ["Id", "Name", "CreatedDate", "Account__c", "Certification_ID__c"],
            where=where,
            order_by="CreatedDate ASC, Id ASC",
        )
        if submission_ids is not None:
            submissions = [
                submission
                for submission in submissions
                if _display(submission.get("Id")) in selected_ids
            ]
        repaired = 0
        for submission in submissions:
            submission_id = _required_record_text(submission, "Id", "Profile Update ID")
            submission_name = _display(submission.get("Name") or submission_id)
            certification_id = _display(submission.get("Certification_ID__c")).strip()
            account = self._choose_submission_account(submission_name, certification_id)
            account_id = _required_record_text(account, "Id", "Account ID")
            self._update_record(
                "Company_Profile_Change__c",
                submission_id,
                {"Account__c": account_id},
            )
            repaired += 1
            self._display_event(
                Notice(
                    styled(
                        "Assigned Profile Update ",
                        ValueFragment(submission_name, ValueOrigin.SUBMITTED),
                        " to ",
                        ValueFragment(_display(account.get("Name")) or account_id),
                        ".",
                    )
                )
            )
        return repaired

    def _choose_submission_account(
        self, submission_name: str, certification_id: str
    ) -> dict[str, Any]:
        """Find an Account by Certification ID, asking only when needed."""
        while True:
            if not certification_id:
                certification_id = self._ask_free_text(
                    FreeTextQuestion(
                        styled(
                            "Profile Update ",
                            ValueFragment(submission_name, ValueOrigin.SUBMITTED),
                            " has no Submission Account. Enter its Certification ID to "
                            "find the Salesforce Account: ",
                        )
                    )
                ).strip()
                if not certification_id:
                    self._display_event(
                        ValidationFeedback(styled("Certification ID cannot be blank."))
                    )
                    continue

            lookup_ids = _certification_id_lookup_candidates(certification_id)
            if len(lookup_ids) == 1:
                account_where = (
                    f"Certification_ID__c = '{escape_soql_string(lookup_ids[0])}'"
                )
            else:
                quoted_lookup_ids = ", ".join(
                    f"'{escape_soql_string(lookup_id)}'" for lookup_id in lookup_ids
                )
                account_where = f"Certification_ID__c IN ({quoted_lookup_ids})"

            accounts = self.client.query_records(
                "Account",
                ["Id", "Name", "Certification_ID__c"],
                where=account_where,
                order_by="Name ASC, Id ASC",
            )
            accounts = [account for account in accounts if _display(account.get("Id"))]
            if not accounts:
                self._display_event(
                    ValidationFeedback(
                        styled(
                            "No Account was found for Certification ID ",
                            ValueFragment(certification_id),
                            ".",
                        )
                    )
                )
                certification_id = ""
                continue

            if len(accounts) == 1:
                return accounts[0]

            choices = tuple(
                ReviewChoice(
                    str(index),
                    _account_choice_label(account),
                )
                for index, account in enumerate(accounts, start=1)
            ) + (
                ReviewChoice(
                    "different_certification_id",
                    "Use a different Certification ID",
                    ("p",),
                ),
            )
            prompt_fragments: list[str | ValueFragment] = [
                "Choose the Submission Account for Profile Update ",
                ValueFragment(submission_name, ValueOrigin.SUBMITTED),
                ":\n",
            ]
            for choice in choices:
                marker = (
                    "P" if choice.key == "different_certification_id" else choice.key
                )
                prompt_fragments.extend(
                    (f"{marker}. ", ValueFragment(choice.label), "\n")
                )
            prompt_fragments.append("Selection (default 1): ")
            selected = self._ask_choice(
                ChoiceQuestion(
                    styled(*prompt_fragments),
                    choices,
                    styled(
                        "Enter an Account number or P for a different Certification ID."
                    ),
                    default_key="1",
                )
            )
            if selected == "different_certification_id":
                certification_id = ""
                continue
            return accounts[int(selected) - 1]

    def review(
        self, rows: list[dict[str, str]], artifact_dir: Path
    ) -> ProcessingResult:
        """Review all rows and return interruption-safe local artifacts."""
        artifact_dir.mkdir(parents=True, exist_ok=True)
        audit_path = artifact_dir / "review_audit.jsonl"
        response_path = artifact_dir / "response_emails.txt"
        queue_path = artifact_dir / "review_queue.json"
        self._decision_store = ReviewDecisionStore(
            artifact_dir.parent / "review_decisions.sqlite3"
        )
        decision_store = self._decision_store
        # The artifact directory identifies a resumable review session. Keep its
        # claim owner stable across process restarts so a paused review can resume
        # its own Case claim while other sessions remain excluded.
        self._decision_session_id = str(artifact_dir.resolve())
        if self._queue_store is None:
            # Direct callers receive the same public contract as the workflow.
            self.prepare_review_queue(rows, artifact_dir)
            for object_name, field in (
                ("Company_Profile_Change__c", "Account__c"),
                ("Case", "Case"),
            ):
                self.transition_setup(
                    object_name,
                    field,
                    QueueStatus.COMPLETED,
                    outcome=ActionStatus.NOOP.value,
                )
        response_writer = _ResponseWriter(response_path)
        self._review_rows = rows
        batches = build_case_batches(rows, now=self.now)
        completed = 0
        pending = 0
        stopped_early = False
        try:
            with _AuditWriter(
                audit_path, lambda: datetime.now(UTC), self.reviewer_identity
            ) as audit:
                self._audit = audit
                for batch in batches:
                    self._active_case_id = batch.case_id
                    self._decision_question_counts = {}
                    queued_batch = self._queued_batch(batch)
                    if (
                        queued_batch is not None
                        and queued_batch.status is QueueStatus.COMPLETED
                    ):
                        completed += 1
                        continue
                    blockers = self._queued_batch_blockers(queued_batch)
                    if blockers and not self._contact_blockers_are_reviewable(blockers):
                        self._show_blocked_queue_batch(queued_batch, blockers)
                        pending += 1
                        continue
                    if (
                        queued_batch is not None
                        and queued_batch.status is QueueStatus.BLOCKED
                        and not blockers
                    ):
                        self._show_blocked_queue_batch(queued_batch, blockers)
                        pending += 1
                        continue
                    claimed = decision_store.claim_case(
                        batch.case_id, self._decision_session_id
                    )
                    if not claimed:
                        self._display_event(
                            WarningNotice(
                                styled(
                                    f"Case {batch.case_number or batch.case_id} is "
                                    "currently claimed by another review session."
                                )
                            )
                        )
                        pending += 1
                        continue
                    paused_for_decision = False
                    try:
                        is_pending = self._review_batch(batch, response_writer)
                    except ReviewDecisionPending:
                        # The external reviewer still owns this Case while the
                        # saved question is unanswered. Resume uses the same
                        # artifact path and therefore reacquires this claim.
                        paused_for_decision = True
                        raise
                    except ProcessingStoppedEarly:
                        self._append_batch_event(
                            batch,
                            ActionStatus.STOPPED_EARLY,
                            action="reviewer requested safe stop",
                            error="",
                        )
                        self._keep_case_pending(batch)
                        pending += len(batches) - completed
                        stopped_early = True
                        break
                    except _ParentPreflightInterrupted:
                        # The Case and submissions were already open, and parent
                        # preflight deliberately runs before any Salesforce write.
                        raise
                    except ProcessingInterrupted:
                        self._keep_case_pending(batch)
                        raise
                    except (KeyboardInterrupt, EOFError) as error:
                        self._append_batch_event(
                            batch,
                            ActionStatus.INTERRUPTED,
                            action="review batch",
                            error="Reviewer interrupted processing.",
                        )
                        self._keep_case_pending(batch)
                        raise ProcessingInterrupted(
                            "Profile Update review was interrupted."
                        ) from error
                    except (ProcessingError, SalesforceError) as error:
                        if isinstance(error, SalesforceError):
                            self._append_batch_event(
                                batch,
                                ActionStatus.FAILED,
                                action="review batch",
                                error=str(error),
                            )
                        self._keep_case_pending(batch)
                        if isinstance(error, ProcessingError):
                            raise
                        raise ProcessingError(str(error)) from error
                    finally:
                        if not paused_for_decision:
                            decision_store.release_case(
                                batch.case_id, self._decision_session_id
                            )
                    completed += 1
                    pending += int(is_pending)
        finally:
            self._active_case_id = ""
            self._audit = None
            self._review_rows = None
        return ProcessingResult(
            staging_path=artifact_dir,
            audit_path=audit_path,
            response_path=response_path,
            queue_path=queue_path,
            completed_batches=completed,
            pending_batches=pending,
            stopped_early=stopped_early,
        )

    def _queued_batch(self, batch: CaseBatch) -> QueuedCaseBatch | None:
        """Return the durable queue batch that represents one runtime batch."""
        if self._queue_store is None or not self._resuming_session:
            return None
        source_ids = set(batch.source_submission_ids)
        queued = next(
            (
                item
                for item in self._queue_store.manifest.batches
                if item.case.record_id == batch.case_id
                and {
                    source_id
                    for row in item.rows
                    for source_id in row.source_submission_ids
                }
                == source_ids
            ),
            None,
        )
        if queued is None:
            return None
        if queued.status is not QueueStatus.COMPLETED:
            return queued
        completed_ids = _completed_submission_ids_from_audit(
            self._queue_store.path.parent / "review_audit.jsonl"
        )
        return (
            queued if set(batch.source_submission_ids).issubset(completed_ids) else None
        )

    @staticmethod
    def _queued_batch_blockers(
        queued: QueuedCaseBatch | None,
    ) -> tuple[QueueBlocker, ...]:
        """Collect each distinct blocker from a persisted batch and its children."""
        if queued is None:
            return ()
        blockers = [*queued.blockers]
        for row in queued.rows:
            blockers.extend(row.blockers)
            for change in row.changes:
                blockers.extend(change.blockers)
        return tuple(
            QueueBlocker(code, message)
            for code, message in dict.fromkeys(
                (blocker.code, blocker.message) for blocker in blockers
            )
        )

    @staticmethod
    def _contact_blockers_are_reviewable(
        blockers: tuple[QueueBlocker, ...],
    ) -> bool:
        """Return whether every blocker can be resolved by Contact review."""
        codes = {blocker.code for blocker in blockers}
        return "ambiguous_contact" in codes and codes <= {
            "ambiguous_contact",
            "unresolved_role_contact",
        }

    def _show_blocked_queue_batch(
        self,
        queued: QueuedCaseBatch,
        blockers: tuple[QueueBlocker, ...],
    ) -> None:
        """Keep hard-blocked resumed work visible without touching Salesforce."""
        self._display_event(
            Heading(styled(ValueFragment(queued.label)), STAGE_SEPARATOR)
        )
        messages = tuple(dict.fromkeys(blocker.message for blocker in blockers))
        if not messages:
            messages = ("This batch remains blocked and requires manual follow-up.",)
        for message in messages:
            self._display_event(WarningNotice(styled(message)))

    def _review_batch(self, batch: CaseBatch, response_writer: _ResponseWriter) -> bool:
        return self._review_resilient_batch(batch, response_writer)

    def _review_departure_language(
        self,
        batch: CaseBatch,
        submissions: dict[str, dict[str, Any]],
        role_contact_snapshots: dict[tuple[str, str], _RoleContactSnapshot],
    ) -> None:
        """Route stated or uncertain departures to review without changing links."""
        status = _departure_language_status(list(submissions.values()))
        if status == "none":
            return

        excerpts = [
            f"{source_id} ({field_name}): {_display(submission.get(field_name))}"
            for source_id, submission in submissions.items()
            for field_name in ("Comments__c", "Other_Personnel_Notes__c")
            if _display(submission.get(field_name))
            and _contains_departure_language(_display(submission.get(field_name)))
        ]
        if status == "ambiguous":
            choice = self._ask_choice(
                ChoiceQuestion(
                    styled(
                        "The submitted comments contain uncertain, conditional, "
                        "or negated departure wording. Should this be reviewed as "
                        "an employee departure? "
                    ),
                    (
                        ReviewChoice("yes", "yes, review the departure"),
                        ReviewChoice("no", "no, this is not a departure"),
                    ),
                    styled("Choose yes to review Account roles and company links."),
                    styled("\n".join(excerpts)),
                )
            )
            if choice == "no":
                proposal = self._departure_review_proposal(batch, excerpts)
                self._append_audit(
                    ActionResult(
                        proposal,
                        ReviewDecision.WILL_NOT_BE_MADE,
                        ActionStatus.NOOP,
                        action="confirm wording does not report a departure",
                        final_value="no departure review requested",
                    )
                )
                return

        lookups = [role.account_lookup for role in ACCOUNT_ROLE_DEFINITIONS]
        contact_ids = tuple(
            dict.fromkeys(
                snapshot.contact_id
                for snapshot in role_contact_snapshots.values()
                if snapshot.contact_id
            )
        )
        associations: list[dict[str, Any]] = []
        company_associations: list[dict[str, Any]] = []
        try:
            if contact_ids:
                quoted_ids = ", ".join(
                    f"'{escape_soql_string(contact_id)}'" for contact_id in contact_ids
                )
                current_contacts = self.client.query_records(
                    "Contact", ["Id", "AccountId"], where=f"Id IN ({quoted_ids})"
                )
                company_associations = [
                    {
                        "contact_id": _display(contact.get("Id")),
                        "account_id": _display(contact.get("AccountId")),
                    }
                    for contact in current_contacts
                    if _display(contact.get("Id"))
                    and _display(contact.get("AccountId"))
                ]
            for contact_id in contact_ids:
                where = " OR ".join(
                    f"{field} = '{escape_soql_string(contact_id)}'" for field in lookups
                )
                accounts = self.client.query_records(
                    "Account", ["Id", "Name", *lookups], where=where
                )
                for account in accounts:
                    roles = [
                        role.label
                        for role in ACCOUNT_ROLE_DEFINITIONS
                        if _display(account.get(role.account_lookup)) == contact_id
                    ]
                    if roles:
                        associations.append(
                            {
                                "contact_id": contact_id,
                                "account_id": _display(account.get("Id")),
                                "account_name": _display(account.get("Name")),
                                "roles": roles,
                            }
                        )
        except SalesforceError as error:
            self._record_handoff(
                batch,
                "Departure wording requires a separate review of the Contact's "
                "Account roles and company associations, but Salesforce could "
                f"not verify them: {error}. Retry after resolving the lookup error. "
                "No relationship changes were authorized.",
                target_object="Contact",
                target_record_id=contact_ids[0] if contact_ids else batch.account_id,
                field_name="Account roles and company associations",
                proposed_value={"wording": excerpts},
            )
            return

        self._record_handoff(
            batch,
            "Departure wording requires a separate review of the Contact's "
            "Account roles and company associations. No relationship changes "
            "were authorized; review each relationship with the operator before "
            "making any change. "
            + (
                "Salesforce relationships found: "
                + json.dumps(associations, ensure_ascii=False, sort_keys=True)
                if associations
                else "No current Account role relationships were found for those Contacts."
            )
            + " Contact company associations: "
            + (
                json.dumps(company_associations, ensure_ascii=False, sort_keys=True)
                if company_associations
                else "none found in the captured Contact records."
            ),
            target_object="Contact",
            target_record_id=contact_ids[0] if contact_ids else batch.account_id,
            field_name="Account roles and company associations",
            proposed_value={
                "wording": excerpts,
                "relationships": associations,
                "company_associations": company_associations,
            },
        )

    @staticmethod
    def _departure_review_proposal(
        batch: CaseBatch, excerpts: list[str]
    ) -> ChangeProposal:
        """Build the audit context for a reviewer-confirmed departure question."""
        return ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object="CaseBatch",
            target_record_id=batch.case_id,
            field_name="departure_review",
            label="Departure wording review",
            original_value="uncertain departure wording",
            proposed_value=excerpts,
        )

    def _review_resilient_batch(
        self, batch: CaseBatch, response_writer: _ResponseWriter
    ) -> bool:
        """Reconcile Contacts once, then process Accounts and role links."""
        account_name = next(
            (
                row.get("account_name", "").strip()
                for row in batch.rows
                if row.get("account_name", "").strip()
            ),
            batch.account_id,
        )
        self._display_event(
            Heading(
                styled(
                    "Case ",
                    ValueFragment(batch.case_number or batch.case_id),
                    ": ",
                    ValueFragment(account_name),
                ),
                STAGE_SEPARATOR,
            )
        )
        fresh_by_id = self._fresh_case_submissions(batch)
        self._refresh_request_items_from_fresh(batch, fresh_by_id)
        self._handoff_reasons = []
        self._case_pending = False
        self._blank_pending_source_ids = set()
        self._notation_cleanup_reminders = set()
        self._record_batch_outcome(batch, "profile_change", "pending")
        identity_reasons = _operator_handoff_reasons(list(fresh_by_id.values()))
        for reason in identity_reasons:
            source_id = reason.split(":", 1)[0]
            self._record_handoff(
                batch,
                reason,
                target_object="Company_Profile_Change__c",
                target_record_id=source_id,
            )
        self._show_case_context(batch, fresh_by_id)
        routing = self._preflight_parent_routing(batch, fresh_by_id)
        if routing.blocked:
            self._defer_parent_batch(batch, routing)
        self._show_account_history(batch, list(fresh_by_id.values()))

        role_contact_snapshots = (
            {}
            if routing.blocked
            else self._capture_role_contact_snapshots(routing.target_accounts)
        )
        persisted_context = self._batch_response_context(batch)
        if persisted_context:
            try:
                stored = json.loads(persisted_context)
                role_contact_snapshots = {
                    tuple(key.split("|", 1)): _RoleContactSnapshot(
                        value["contact_id"], value["contact"]
                    )
                    for key, value in stored.items()
                }
            except (TypeError, ValueError, KeyError) as error:
                raise ProcessingError("Saved response context is invalid.") from error
        elif role_contact_snapshots:
            self._record_batch_context(
                batch,
                json.dumps(
                    {
                        f"{account_id}|{role}": {
                            "contact_id": snapshot.contact_id,
                            "contact": snapshot.contact,
                        }
                        for (
                            account_id,
                            role,
                        ), snapshot in role_contact_snapshots.items()
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            )

        self._review_departure_language(batch, fresh_by_id, role_contact_snapshots)

        # Every row overview and checkpoint happens before the first Salesforce write.
        for row in batch.rows:
            row_submissions = [
                fresh_by_id[source_id]
                for source_id in _json_string_list(row["source_submission_ids"])
            ]
            self._show_profile_update_overview(
                row, row_submissions, routing.target_accounts, role_contact_snapshots
            )
            self._checkpoint_row(row)

        if self._batch_outcomes(batch).get("case") != "closed":
            self._update_status_with_audit(
                batch,
                batch.case_id,
                "Case",
                "Status",
                CaseStatus.PENDING,
                action="prepare batch",
            )

        self._display_event(Heading(styled("Contact Updates"), STAGE_SEPARATOR))
        contact_items, source_mapping = self._collect_contact_work(batch, fresh_by_id)
        contact_items = self._resolve_contact_identities(batch, contact_items)
        contact_items.sort(
            key=lambda item: (
                item.contact_id or item.key,
                tuple(sorted(item.source_submission_ids)),
                stable_queue_id(
                    "contact_work",
                    object_name="Contact",
                    source_submission_ids=item.source_submission_ids,
                    target_context=item.contact_id or item.key,
                ),
            )
        )
        source_mapping = {
            source_key: next(
                (item.key for item in contact_items if source_key in item.source_keys),
                item_key,
            )
            for source_key, item_key in source_mapping.items()
        }
        for item in contact_items:
            item.handoff_reasons = tuple(
                reason
                for reason in identity_reasons
                if reason.split(":", 1)[0] in item.source_submission_ids
            )
            self._reconcile_contact_fields(batch, item)
        for item in contact_items:
            self._prepare_contact_decisions(batch, item)

        results: list[ActionResult] = []
        for item in contact_items:
            if item.handoff_reasons:
                continue
            results.extend(self._execute_automatic_contact_work(batch, item))

        self._display_event(
            Heading(styled("Manual Contact Follow-up"), STAGE_SEPARATOR)
        )
        for item in contact_items:
            if item.handoff_reasons:
                continue
            results.extend(self._execute_manual_contact_work(batch, item))
        self._refresh_completed_contacts(contact_items)
        for item in contact_items:
            results.extend((item.results or {}).values())

        self._display_event(Heading(styled("Account Updates"), STAGE_SEPARATOR))
        account_results: list[ActionResult] = []
        for target_index, target_account in enumerate(
            () if routing.blocked else routing.target_accounts
        ):
            target_account_id = _required_record_text(
                target_account, "Id", "Affected Account ID"
            )
            target_account_name = _display(target_account.get("Name"))
            for row in batch.rows:
                fresh_submissions = [
                    fresh_by_id[source_id]
                    for source_id in _json_string_list(row["source_submission_ids"])
                ]
                reviewed = self._review_account_proposals(
                    batch,
                    row,
                    fresh_submissions,
                    target_account_id=target_account_id,
                    target_account_name=target_account_name,
                    parent_routed=routing.is_parent,
                )
                if target_index == 0:
                    account_results.extend(reviewed)
                results.extend(reviewed)

        self._display_event(Heading(styled("Role Links"), STAGE_SEPARATOR))
        role_responses: list[_RoleResponse] = []
        for target_index, target_account in enumerate(
            () if routing.blocked else routing.target_accounts
        ):
            target_account_id = _required_record_text(
                target_account, "Id", "Affected Account ID"
            )
            target_account_name = _display(target_account.get("Name"))
            for row in batch.rows:
                fresh_submissions = [
                    fresh_by_id[source_id]
                    for source_id in _json_string_list(row["source_submission_ids"])
                ]
                reviewed, responses = self._assign_reconciled_roles(
                    batch,
                    row,
                    fresh_submissions,
                    contact_items,
                    source_mapping,
                    target_account_id=target_account_id,
                    target_account_name=target_account_name,
                    parent_routed=routing.is_parent,
                    role_contact_snapshots=role_contact_snapshots,
                )
                results.extend(reviewed)
                if target_index == 0:
                    role_responses.extend(responses)

        return self._finish_batch(
            batch,
            response_writer,
            results,
            account_results,
            role_responses,
            (
                {
                    item.contact_id
                    for item in contact_items
                    if item.contact_id and not item.handoff_reasons
                }
                if not routing.blocked
                else set()
            ),
        )

    def _collect_contact_work(
        self,
        batch: CaseBatch,
        fresh_by_id: dict[str, dict[str, Any]],
    ) -> tuple[
        list[_ContactWorkItem],
        dict[tuple[str, str, str], str],
    ]:
        """Collect only fresh, explicitly submitted Contact values."""
        staged_by_source: dict[tuple[str, str, str], ContactResolution] = {}
        staged_submitter_ids: set[str] = set()
        for row in batch.rows:
            try:
                raw_items = json.loads(row.get("contact_resolutions", "") or "[]")
            except (TypeError, ValueError) as error:
                raise ProcessingError(
                    "A staged contact_resolutions value is not valid JSON."
                ) from error
            if not isinstance(raw_items, list):
                raise ProcessingError(
                    "A staged contact_resolutions value must contain a JSON list."
                )
            for raw_item in raw_items:
                if not isinstance(raw_item, dict):
                    raise ProcessingError(
                        "A staged Contact resolution must be a JSON object."
                    )
                try:
                    resolution = ContactResolution.from_dict(raw_item)
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise ProcessingError(
                        "A staged Contact resolution has invalid fields."
                    ) from error
                has_submitter = False
                for source in resolution.sources:
                    source_key = (source.kind, source.role, source.submission_id)
                    staged_by_source[source_key] = resolution
                    has_submitter = has_submitter or source.kind == "submitter"
                if has_submitter:
                    row_source_ids = _json_string_list(row["source_submission_ids"])
                    staged_submitter_ids.update(row_source_ids)
                    for submission_id in row_source_ids:
                        staged_by_source.setdefault(
                            ("submitter", "", submission_id),
                            resolution,
                        )

        account_fields = [
            "Id",
            "ParentId",
            *(role.account_lookup for role in ACCOUNT_ROLE_DEFINITIONS),
        ]
        account = self.client.get_record("Account", batch.account_id, account_fields)
        family_ids = self._fresh_family_account_ids(batch)

        occurrences: list[
            tuple[
                ContactSource,
                dict[str, str],
                dict[str, str],
                str,
            ]
        ] = []
        name_identity_by_source: dict[
            tuple[str, str, str], tuple[bool, dict[str, Any] | None]
        ] = {}
        for row in batch.rows:
            for submission_id in _json_string_list(row["source_submission_ids"]):
                record = fresh_by_id[submission_id]
                name_identity_review = False
                incumbent_contact = None
                if submission_id in staged_submitter_ids:
                    name = normalize_contact_value("name", record.get("Name__c"))
                    first_name, last_name = _split_person_name(name)
                    details = {
                        "first_name": first_name,
                        "last_name": last_name,
                        "email": normalize_contact_value(
                            "email", record.get("Email__c")
                        ),
                        "phone": normalize_contact_value(
                            "phone", record.get("Phone__c")
                        ),
                    }
                    details = {
                        field_name: value
                        for field_name, value in details.items()
                        if value
                    }
                    if details:
                        source = ContactSource("submitter", submission_id=submission_id)
                        occurrences.append((source, details, row, ""))

                for role in ACCOUNT_ROLE_DEFINITIONS:
                    name_identity_review = False
                    incumbent_contact = None
                    details = {
                        suffix: (
                            _display(record.get(source_field))
                            if suffix == "title"
                            else normalize_contact_value(
                                suffix, record.get(source_field)
                            )
                        )
                        for suffix, source_field in role.submitted_fields
                    }
                    details = {
                        field_name: value
                        for field_name, value in details.items()
                        if value
                    }
                    if not details:
                        continue
                    source = ContactSource(
                        "role",
                        role=role.prefix,
                        submission_id=submission_id,
                    )
                    action = row.get(f"{role.prefix}_resolution_action", "").strip()
                    staged_id = row.get(
                        f"{role.prefix}_salesforce_contact_id", ""
                    ).strip()
                    current_id = _display(account.get(role.account_lookup))
                    identity_id = ""
                    # A submitted email identifies the Contact independently of
                    # the role. Only a partial proposal with no email falls back
                    # to the Contact currently linked to that role.
                    if not details.get("email") and action != "create_contact":
                        identity_id = staged_id or current_id
                    if (
                        not details.get("email")
                        and identity_id
                        and (details.get("first_name") or details.get("last_name"))
                    ):
                        incumbent_contact = self.client.get_record(
                            "Contact", identity_id, CONTACT_REVIEW_FIELDS
                        )
                        name_identity_review = any(
                            normalize_contact_value("name", incumbent_contact.get(sf))
                            != details.get(proposed)
                            for sf, proposed in (
                                ("FirstName", "first_name"),
                                ("LastName", "last_name"),
                            )
                            if details.get(proposed)
                        )
                        if name_identity_review:
                            # A name alone cannot establish that the person
                            # currently holding this role is the submitter.
                            identity_id = ""
                    staged_resolution = staged_by_source.get(
                        ("role", role.prefix, submission_id)
                    )
                    selected = (
                        staged_resolution.selected_contact
                        if staged_resolution is not None
                        else None
                    )
                    if (
                        not details.get("email")
                        and not identity_id
                        and not name_identity_review
                        and selected is not None
                    ):
                        identity_id = _display(selected.get("Id"))
                    occurrences.append((source, details, row, identity_id))
                    name_identity_by_source[
                        (source.kind, source.role, source.submission_id)
                    ] = (name_identity_review, incumbent_contact)

        email_identity_ids: dict[str, set[str]] = {}
        for _, details, _, identity_id in occurrences:
            _, comparison_key, _ = normalize_email(details.get("email"))
            if comparison_key and identity_id:
                email_identity_ids.setdefault(comparison_key, set()).add(identity_id)

        grouped: dict[str, _ContactWorkItem] = {}
        source_mapping: dict[tuple[str, str, str], str] = {}
        invalid_index = 0
        for source, details, row, identity_id in occurrences:
            normalized_email, comparison_key, warnings = normalize_email(
                details.get("email")
            )
            linked_ids = email_identity_ids.get(comparison_key, set())
            if not identity_id and len(linked_ids) == 1:
                identity_id = next(iter(linked_ids))
            if identity_id:
                key = f"id:{identity_id}"
            elif comparison_key:
                key = f"email:{comparison_key}"
            else:
                invalid_index += 1
                key = (
                    f"unresolved:{invalid_index}:{source.kind}:"
                    f"{source.role}:{source.submission_id}"
                )
            source_key = (source.kind, source.role, source.submission_id)
            source_mapping[source_key] = key
            item = grouped.get(key)
            if item is None:
                if identity_id:
                    contact = self.client.get_record(
                        "Contact", identity_id, CONTACT_REVIEW_FIELDS
                    )
                    resolution = ContactResolution(
                        ContactResolutionClassification.USE_EXISTING,
                        normalized_email,
                        comparison_key,
                        sources=[source],
                        selected_contact=contact,
                        reason=(
                            "The fresh Salesforce Contact ID identified the "
                            "existing Contact."
                        ),
                        confidence="exact Contact ID",
                        warnings=warnings,
                    )
                else:
                    classification = (
                        ContactResolutionClassification.CREATE_NEW
                        if source.kind == "role"
                        and row.get(f"{source.role}_resolution_action", "").strip()
                        == "create_contact"
                        else ContactResolutionClassification.AMBIGUOUS
                    )
                    resolution = ContactResolution(
                        classification,
                        normalized_email,
                        comparison_key,
                        sources=[source],
                        reason="Fresh Contact proposals require matching.",
                        confidence="unresolved",
                        warnings=warnings,
                    )
                item = _ContactWorkItem(
                    key,
                    resolution,
                    row,
                    proposals={},
                    source_keys=set(),
                    contact_id=identity_id,
                )
                grouped[key] = item
            elif source not in item.resolution.sources:
                item.resolution.sources.append(source)
            item.source_keys.add(source_key)
            account_id = _display(row.get("account_id"))
            if account_id:
                item.account_ids.add(account_id)
            name_identity_review, incumbent_contact = name_identity_by_source.get(
                source_key, (False, None)
            )
            if name_identity_review:
                item.name_identity_review = True
                item.incumbent_contact = incumbent_contact
            for field_name, value in details.items():
                item.proposals.setdefault(field_name, {}).setdefault(value, []).append(
                    source
                )

        contacts: list[dict[str, Any]] = []
        for item in grouped.values():
            if item.contact_id or not item.resolution.normalized_email:
                continue
            contacts.extend(
                self.client.query_records(
                    "Contact",
                    CONTACT_REVIEW_FIELDS,
                    where=(
                        "Email = "
                        f"'{escape_soql_string(item.resolution.normalized_email)}'"
                    ),
                    order_by="Id ASC",
                )
            )
        if family_ids:
            quoted_ids = ", ".join(
                f"'{escape_soql_string(account_id)}'"
                for account_id in sorted(family_ids)
            )
            contacts.extend(
                self.client.query_records(
                    "Contact",
                    CONTACT_REVIEW_FIELDS,
                    where=f"AccountId IN ({quoted_ids})",
                    order_by="AccountId ASC, Id ASC",
                )
            )
        contacts = list(
            {
                _display(contact.get("Id")) or repr(contact): dict(contact)
                for contact in contacts
            }.values()
        )

        for item in grouped.values():
            if item.contact_id:
                continue
            if item.name_identity_review:
                submitted_first = next(iter(item.proposals.get("first_name", {})), "")
                submitted_last = next(iter(item.proposals.get("last_name", {})), "")
                item.resolution.classification = (
                    ContactResolutionClassification.AMBIGUOUS
                )
                item.resolution.reason = (
                    "A changed name does not identify the current role Contact."
                )
                item.resolution.confidence = "name requires operator choice"
                item.resolution.candidates = [
                    contact
                    for contact in contacts
                    if submitted_first
                    and submitted_last
                    and family_ids
                    and _display(contact.get("AccountId")) in family_ids
                    and normalize_contact_value("name", contact.get("FirstName"))
                    == submitted_first
                    and normalize_contact_value("name", contact.get("LastName"))
                    == submitted_last
                ]
                continue
            if (
                not item.resolution.comparison_key
                and item.resolution.classification
                is not ContactResolutionClassification.CREATE_NEW
            ):
                item.ignored = True
                item.resolution.reason = (
                    "A partial Contact proposal has no current role Contact ID "
                    "and no valid email."
                )
                item.resolution.warnings.append(
                    "The Contact proposal was ignored because it cannot be "
                    "identified safely."
                )
                continue
            if not item.resolution.comparison_key:
                continue
            submitted = {
                field_name: next(iter(values))
                for field_name, values in item.proposals.items()
                if values
            }
            fresh_resolution = resolve_contact(
                item.resolution.normalized_email,
                contacts,
                family_ids,
                sources=item.resolution.sources,
                submitted=submitted,
            )
            fresh_resolution.warnings = list(
                dict.fromkeys([*item.resolution.warnings, *fresh_resolution.warnings])
            )
            item.resolution = fresh_resolution
        # Keep different email identities separate even when they appeared in
        # the same role. Role assignment happens later, after every submitted
        # Contact has been reviewed and brought up to date.
        return list(grouped.values()), source_mapping

    def _resolve_contact_identities(
        self,
        batch: CaseBatch,
        items: list[_ContactWorkItem],
    ) -> list[_ContactWorkItem]:
        """Finish identity choices and merge items that select the same ID."""
        for item in items:
            if item.ignored:
                self._audit_resolution(
                    batch,
                    item.row,
                    item.resolution,
                    ActionStatus.REJECTED,
                    "ignore Contact without safe identity",
                )
                continue
            if item.name_identity_review:
                state = self._review_role_name_identity(batch, item)
            elif (
                item.resolution.classification
                is ContactResolutionClassification.CREATE_NEW
                and self._is_shared_proposed_contact(item)
            ):
                state = self._confirm_shared_new_contact(batch, item)
            else:
                state = self._review_resolution_choice(batch, item.row, item.resolution)
            item.contact_id = state.contact_id
            item.ignored = state.ignored

        merged: dict[str, _ContactWorkItem] = {}
        for item in items:
            key = f"id:{item.contact_id}" if item.contact_id else item.key
            existing = merged.get(key)
            if existing is None:
                item.key = key
                merged[key] = item
                continue
            existing.source_keys.update(item.source_keys)
            existing.ignored = existing.ignored and item.ignored
            for source in item.resolution.sources:
                if source not in existing.resolution.sources:
                    existing.resolution.sources.append(source)
            for field_name, values in item.proposals.items():
                for value, sources in values.items():
                    target = existing.proposals.setdefault(field_name, {}).setdefault(
                        value, []
                    )
                    target.extend(source for source in sources if source not in target)
        return list(merged.values())

    def _is_shared_proposed_contact(self, item: _ContactWorkItem) -> bool:
        """Return whether a proposed identity appears in multiple roles or Accounts."""
        role_sources = {
            (source.role, source.submission_id)
            for source in item.resolution.sources
            if source.kind == "role"
        }
        if len(role_sources) > 1:
            return True
        if self._review_rows is None:
            return False
        scope = _display(item.row.get("contact_identity_scope")) or _display(
            item.row.get("account_id")
        )
        account_ids: set[str] = set(item.account_ids)
        for row in self._review_rows:
            row_scope = _display(row.get("contact_identity_scope")) or _display(
                row.get("account_id")
            )
            if row_scope != scope:
                continue
            try:
                resolutions = json.loads(row.get("contact_resolutions", "") or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(resolutions, list):
                continue
            if any(
                isinstance(resolution, dict)
                and resolution.get("classification") == "create_new"
                and str(
                    resolution.get("comparison_key")
                    or resolution.get("normalized_email")
                    or ""
                )
                == item.resolution.comparison_key
                for resolution in resolutions
            ):
                account_id = _display(row.get("account_id"))
                if account_id:
                    account_ids.add(account_id)
        return len(account_ids) > 1

    def _confirm_shared_new_contact(
        self, batch: CaseBatch, item: _ContactWorkItem
    ) -> _ResolvedContact:
        """Require explicit identity approval before shared Contact creation."""
        self._display_event(
            Heading(
                styled("Proposed shared Contact identity", ITEM_SEPARATOR),
                ITEM_SEPARATOR,
            )
        )
        self._display_event(
            Notice(
                styled(
                    "The same proposed person appears in multiple roles or related "
                    "Accounts. Confirm that these submissions describe one Contact "
                    "before the fields are reconciled."
                )
            )
        )
        self._show_contact_details(
            "Proposed Contact",
            {
                "FirstName": item.resolution.submitted.get("first_name", ""),
                "LastName": item.resolution.submitted.get("last_name", ""),
                "Title": item.resolution.submitted.get("title", ""),
                "Email": item.resolution.submitted.get("email", ""),
                "Phone": item.resolution.submitted.get("phone", ""),
            },
        )
        try:
            confirmed = self._prompt_yes_no(
                styled("Treat these occurrences as one new Contact? [yes/no]: ")
            )
        except StopIteration as error:
            raise ProcessingError(
                "A shared proposed Contact requires explicit identity confirmation."
            ) from error
        if not confirmed:
            item.ignored = True
            self._audit_resolution(
                batch,
                item.row,
                item.resolution,
                ActionStatus.REJECTED,
                "reject shared proposed Contact identity",
            )
            return _ResolvedContact(item.resolution, ignored=True)
        item.identity_confirmed = True
        self._audit_resolution(
            batch,
            item.row,
            item.resolution,
            ActionStatus.VERIFIED_MANUAL,
            "confirm shared proposed Contact identity",
        )
        return _ResolvedContact(item.resolution)

    def _shared_contact_field_change(self, item: _ContactWorkItem, field: str):
        """Find the durable queue item shared by batches for this Contact field."""
        if self._queue_store is None:
            return None
        comparison_key = item.resolution.comparison_key
        scope = _display(item.row.get("contact_identity_scope")) or _display(
            item.row.get("account_id")
        )
        temporary_context = (
            f"contact:{scope}:email:{comparison_key}"
            if comparison_key and scope
            else f"email:{comparison_key}"
            if comparison_key
            else ""
        )
        return next(
            (
                change
                for change in iter_changes(self._queue_store.manifest)
                if change.phase is QueuePhase.CONTACT
                and (
                    (item.contact_id and change.salesforce.record_id == item.contact_id)
                    or (
                        temporary_context
                        and not change.salesforce.record_id
                        and change.context == temporary_context
                    )
                )
                and change.field == field
            ),
            None,
        )

    def _include_shared_contact_field_proposals(self, item: _ContactWorkItem) -> None:
        """Load Title/Phone proposals from other batches for this resolved Contact."""
        if (
            not item.contact_id and not item.identity_confirmed
        ) or self._review_rows is None:
            return
        comparison_key = item.resolution.comparison_key
        for row in self._review_rows:
            try:
                resolutions = json.loads(row.get("contact_resolutions", "") or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(resolutions, list):
                continue
            for resolution in resolutions:
                if not isinstance(resolution, dict):
                    continue
                selected = resolution.get("selected_contact")
                selected_id = (
                    _display(selected.get("Id")) if isinstance(selected, dict) else ""
                )
                same_confirmed_contact = bool(
                    item.contact_id and selected_id == item.contact_id
                )
                same_proposed_identity = (
                    not selected_id
                    and comparison_key
                    and str(
                        resolution.get("comparison_key")
                        or resolution.get("normalized_email")
                        or ""
                    )
                    == comparison_key
                    and resolution.get("classification") == "create_new"
                    and (
                        _display(row.get("contact_identity_scope"))
                        or _display(row.get("account_id"))
                    )
                    == (
                        _display(item.row.get("contact_identity_scope"))
                        or _display(item.row.get("account_id"))
                    )
                )
                if not same_confirmed_contact and not same_proposed_identity:
                    continue
                source_account_id = _display(row.get("account_id"))
                if source_account_id:
                    item.account_ids.add(source_account_id)
                field_proposals = resolution.get("field_proposals")
                if isinstance(field_proposals, list) and field_proposals:
                    contributions = [
                        (proposal.get("submitted", {}), [proposal.get("source")])
                        for proposal in field_proposals
                        if isinstance(proposal, dict)
                    ]
                else:
                    submitted = resolution.get("submitted")
                    sources = resolution.get("sources")
                    if not isinstance(submitted, dict) or not isinstance(sources, list):
                        continue
                    contributions = [(submitted, sources)]
                for submitted, sources in contributions:
                    if not isinstance(submitted, dict) or not isinstance(sources, list):
                        continue
                    for suffix in ("title", "phone"):
                        value = normalize_contact_value(suffix, submitted.get(suffix))
                        if not value:
                            continue
                        for source_data in sources:
                            if not isinstance(source_data, dict):
                                continue
                            source = ContactSource(
                                str(source_data.get("kind", "role")),
                                role=str(source_data.get("role", "")),
                                submission_id=str(source_data.get("submission_id", "")),
                            )
                            if (
                                not source.submission_id
                                or source.submission_id in item.source_submission_ids
                            ):
                                continue
                            if any(
                                source in existing_sources
                                for existing_sources in item.proposals.get(
                                    suffix, {}
                                ).values()
                            ):
                                continue
                            candidates = item.proposals.setdefault(
                                suffix, {}
                            ).setdefault(value, [])
                            if source not in candidates:
                                candidates.append(source)
                            if source not in item.resolution.sources:
                                item.resolution.sources.append(source)

    def _reconcile_contact_fields(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
    ) -> None:
        """Resolve every field conflict without writing to Salesforce."""
        if item.ignored:
            item.reconciled = {}
            item.write_values = {}
            return
        if item.contact_id:
            item.current_contact = self.client.get_record(
                "Contact", item.contact_id, CONTACT_REVIEW_FIELDS
            )
            item.original_contact = dict(item.current_contact)
        else:
            item.current_contact = {}
            item.original_contact = {}
        self._include_shared_contact_field_proposals(item)

        if (
            item.contact_id
            and is_generic_mailbox(_display((item.current_contact or {}).get("Email")))
            and any(
                len(item.proposals.get(field, {})) > 1
                for field in ("first_name", "last_name")
            )
        ):
            reason = (
                "Different replacement names were submitted for the same shared "
                f"mailbox Contact {item.contact_id}; clarify the intended name."
            )
            self._record_handoff(
                batch,
                reason,
                target_object="Contact",
                target_record_id=item.contact_id,
                field_name="Name",
                proposed_value={
                    field: list(item.proposals.get(field, {}))
                    for field in ("first_name", "last_name")
                    if item.proposals.get(field)
                },
            )
            item.ignored = True
            item.reconciled = {}
            item.write_values = {}
            return

        reconciled: dict[str, str] = {}
        for suffix, contact_field, field_label in CONTACT_SUFFIX_FIELDS:
            values = item.proposals.get(suffix, {})
            if (
                suffix == "email"
                and item.resolution.classification
                is ContactResolutionClassification.LIKELY_TYPO
            ):
                values = {}
            if not values:
                continue
            queued_field = self._shared_contact_field_change(item, contact_field)
            saved_decision = None
            if queued_field is not None and queued_field.outcome:
                prefix = "contact_field_decision:"
                if queued_field.outcome.startswith(prefix):
                    try:
                        saved_decision = json.loads(queued_field.outcome[len(prefix) :])
                    except (TypeError, ValueError):
                        saved_decision = None
            if isinstance(saved_decision, str):
                reconciled[suffix] = saved_decision
                continue
            if suffix == "title":
                # A Contact has one Salesforce Title field. Keep the distinct
                # submitted titles together so role-specific values remain
                # visible in provenance while giving the reviewer one useful
                # default to approve or change. Case-only differences are the
                # same title, so preserve the first submitted spelling.
                reconciled[suffix] = _reconcile_title_values(values)
                continue
            if len(values) == 1:
                reconciled[suffix] = next(iter(values))
                continue
            current = _display((item.current_contact or {}).get(contact_field))
            self._display_event(
                ContactFieldConflict(
                    field_label,
                    ValueFragment(current),
                    tuple(
                        ConflictCandidate(
                            str(index),
                            ValueFragment(value, ValueOrigin.SUBMITTED),
                            ValueFragment(self._format_contact_sources(sources)),
                        )
                        for index, (value, sources) in enumerate(
                            values.items(), start=1
                        )
                    ),
                )
            )
            conflict_sources = "\n".join(
                f"{value}: {self._format_contact_sources(sources)}"
                for value, sources in values.items()
            )
            while True:
                try:
                    answer = self._ask_choice(
                        ChoiceQuestion(
                            styled(
                                "Choose reconciled ",
                                ValueFragment(field_label),
                                f" [1-{len(values)}/current]: ",
                            ),
                            tuple(
                                ReviewChoice(str(index), value)
                                for index, value in enumerate(values, start=1)
                            )
                            + (ReviewChoice("current", "current"),),
                            styled("Choose a candidate number or current."),
                        )
                    )
                except StopIteration as error:
                    proposal = self._contact_proposal(
                        batch,
                        item,
                        field_name=contact_field,
                        label=f"{field_label} conflict",
                        original_value=current,
                        proposed_value="",
                        warnings=conflict_sources,
                    )
                    self._append_audit(
                        ActionResult(
                            proposal,
                            None,
                            ActionStatus.FAILED,
                            action="resolve Contact field conflict",
                            error=(
                                f"Conflicting {field_label} values require an "
                                "explicit choice."
                            ),
                        )
                    )
                    raise ProcessingError(
                        f"Conflicting {field_label} values require an explicit choice."
                    ) from error
                except (KeyboardInterrupt, EOFError) as error:
                    proposal = self._contact_proposal(
                        batch,
                        item,
                        field_name=contact_field,
                        label=f"{field_label} conflict",
                        original_value=current,
                        proposed_value="",
                        warnings=conflict_sources,
                    )
                    self._append_audit(
                        ActionResult(
                            proposal,
                            None,
                            ActionStatus.INTERRUPTED,
                            action="resolve Contact field conflict",
                            error="Reviewer interrupted conflict resolution.",
                        )
                    )
                    raise ProcessingInterrupted(
                        "Profile Update review was interrupted."
                    ) from error
                if answer == "current":
                    chosen = current
                    break
                if answer.isdigit() and 1 <= int(answer) <= len(values):
                    chosen = list(values)[int(answer) - 1]
                    break
            reconciled[suffix] = chosen
            proposal = self._contact_proposal(
                batch,
                item,
                field_name=contact_field,
                label=f"{field_label} conflict",
                original_value=current,
                proposed_value=chosen,
                warnings=conflict_sources,
            )
            self._append_audit(
                ActionResult(
                    proposal,
                    None,
                    ActionStatus.VERIFIED_MANUAL,
                    action="resolve Contact field conflict",
                )
            )
            if queued_field is not None and self._queue_store is not None:
                self._queue_store.transition(
                    queued_field.id,
                    QueueStatus.COMPLETED,
                    outcome="contact_field_decision:" + json.dumps(chosen),
                )
                self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

        item.reconciled = reconciled
        current = item.current_contact or {}
        item.write_values = {
            contact_field: reconciled[suffix]
            for suffix, contact_field, _ in CONTACT_SUFFIX_FIELDS
            if suffix in reconciled
            and reconciled[suffix]
            and not _values_equal(current.get(contact_field), reconciled[suffix])
        }
        # Shared mailboxes remain attached to the company. When a submission
        # changes only the role email and supplies no replacement name, give
        # the retained Contact a predictable company/purpose name for review.
        # Explicit submitted names always take precedence; conflicting names
        # have already been routed to the operator by the identity preflight.
        if (
            item.contact_id
            and is_generic_mailbox(_display((item.current_contact or {}).get("Email")))
            and not item.proposals.get("first_name")
            and not item.proposals.get("last_name")
            and item.proposals.get("email")
        ):
            mailbox = _display((item.current_contact or {}).get("Email"))
            purpose = _mailbox_purpose(mailbox)
            account = self.client.get_record(
                "Account", batch.account_id, ["Id", "Name"]
            )
            company = _display(account.get("Name"))
            if company and purpose:
                reconciled["first_name"] = company
                reconciled["last_name"] = purpose
                item.reconciled = reconciled
                current = item.current_contact or {}
                item.write_values = {
                    field: value
                    for field, value in {
                        "FirstName": company,
                        "LastName": purpose,
                    }.items()
                    if not _values_equal(current.get(field), value)
                }
        # A shared address can still be attached to roles outside this Case.
        # Before changing its displayed name, verify every Account role that
        # points at it. An incomplete lookup must never authorize the write.
        if (
            item.contact_id
            and is_generic_mailbox(_display(current.get("Email")))
            and any(field in item.write_values for field in ("FirstName", "LastName"))
        ):
            contact_id = item.contact_id
            lookups = [role.account_lookup for role in ACCOUNT_ROLE_DEFINITIONS]
            where = " OR ".join(
                f"{field} = '{escape_soql_string(contact_id)}'" for field in lookups
            )
            try:
                linked_accounts = self.client.query_records(
                    "Account", ["Id", "ParentId", "Name", *lookups], where=where
                )
                target = self.client.get_record(
                    "Account", batch.account_id, ["Id", "ParentId"]
                )
                family_accounts = [target]
                parent_id = _display(target.get("ParentId"))
                if parent_id:
                    family_accounts.extend(
                        self.client.query_records(
                            "Account",
                            ["Id", "ParentId"],
                            where=(
                                f"Id = '{escape_soql_string(parent_id)}' OR "
                                f"ParentId = '{escape_soql_string(parent_id)}'"
                            ),
                        )
                    )
                allowed_family = family_account_ids(target, family_accounts)
                outside = [
                    account
                    for account in linked_accounts
                    if _display(account.get("Id")) not in allowed_family
                ]
            except SalesforceError as error:
                item.ignored = True
                item.write_values = {}
                self._record_handoff(
                    batch,
                    f"Could not verify every Account role for shared mailbox Contact "
                    f"{contact_id}: {error}. The Contact name remains unchanged; "
                    "review its Account links before retrying the submitted name change.",
                    target_object="Contact",
                    target_record_id=contact_id,
                    field_name="Name",
                    proposed_value={
                        "FirstName": reconciled.get("first_name"),
                        "LastName": reconciled.get("last_name"),
                    },
                )
                return
            if outside:
                item.ignored = True
                item.write_values = {}
                names = ", ".join(
                    _display(account.get("Name")) or _display(account.get("Id"))
                    for account in outside
                )
                self._record_handoff(
                    batch,
                    f"Shared mailbox Contact {contact_id} is linked to Accounts outside this company family ({names}); review the departure before changing its name.",
                    target_object="Contact",
                    target_record_id=contact_id,
                    field_name="Name",
                    proposed_value={
                        "FirstName": reconciled.get("first_name"),
                        "LastName": reconciled.get("last_name"),
                    },
                )

    @staticmethod
    def _format_contact_sources(sources: list[ContactSource]) -> str:
        return ", ".join(
            (
                f"{source.submission_id or '(unknown submission)'} / "
                f"{source.role.replace('_', ' ').title()}"
                if source.kind == "role"
                else f"{source.submission_id or '(unknown submission)'} / Submitter"
            )
            for source in sources
        )

    def _show_reconciled_contact(self, item: _ContactWorkItem) -> None:
        identity = self._contact_review_identity(item)
        current = item.current_contact or {}
        reconciled = item.reconciled or {}
        rows = []
        for suffix, contact_field, field_label in CONTACT_SUFFIX_FIELDS:
            values = item.proposals.get(suffix, {})
            if not values:
                continue
            sources = [
                source
                for proposal_sources in values.values()
                for source in proposal_sources
            ]
            rows.append(
                ContactComparisonRow(
                    field_label,
                    ValueFragment(_display(current.get(contact_field))),
                    ValueFragment(reconciled.get(suffix, ""), ValueOrigin.SUBMITTED),
                    ValueFragment(self._format_contact_sources(sources)),
                )
            )
        self._display_event(ContactComparison(ValueFragment(identity), tuple(rows)))

    def _prepare_contact_decisions(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
    ) -> None:
        """Show one Contact table, then decide each submitted field separately."""
        if item.ignored:
            return
        self._show_reconciled_contact(item)
        item.decisions = {}
        item.results = {}
        has_last_name = bool((item.reconciled or {}).get("last_name"))
        if not item.contact_id and not has_last_name:
            self._display_event(
                WarningNotice(
                    styled(
                        "This Contact cannot be created automatically because the "
                        "required Last Name field is missing."
                    )
                )
            )

        current = item.current_contact or {}
        for suffix, contact_field, field_label in CONTACT_SUFFIX_FIELDS:
            if suffix not in (item.reconciled or {}):
                continue
            proposal = self._contact_field_proposal(
                batch, item, suffix, contact_field, field_label
            )
            if _values_equal(current.get(contact_field), proposal.proposed_value):
                result = ActionResult(
                    proposal,
                    None,
                    ActionStatus.NOOP,
                    action="Contact field already current",
                    final_value=current.get(contact_field),
                )
                item.results[contact_field] = result
                self._append_audit(result)
                self._display_event(
                    Notice(
                        styled(
                            ValueFragment(field_label),
                            ": already current; no change needed.",
                        )
                    )
                )
                continue

            self._show_proposal(proposal)
            decision = self._review_decision(
                proposal,
                automatic_allowed=bool(item.contact_id) or has_last_name,
                action=f"review Contact {field_label}",
            )
            item.decisions[contact_field] = decision
            if decision is ReviewDecision.WILL_NOT_BE_MADE:
                result = ActionResult(
                    proposal,
                    decision,
                    ActionStatus.REJECTED,
                    action="no Contact field write",
                    final_value=current.get(contact_field),
                )
                item.results[contact_field] = result
                self._append_audit(result)

    def _contact_field_proposal(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
        suffix: str,
        contact_field: str,
        field_label: str,
    ) -> ChangeProposal:
        """Build the audit and queue identity for one Contact field."""
        return self._contact_proposal(
            batch,
            item,
            field_name=contact_field,
            label=f"Contact {field_label}: {self._contact_review_identity(item)}",
            original_value=(item.original_contact or {}).get(contact_field),
            proposed_value=(item.reconciled or {}).get(suffix, ""),
        )

    def _execute_automatic_contact_work(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
    ) -> list[ActionResult]:
        """Apply every approved field in at most one automatic Contact write."""
        if item.ignored:
            return []
        decisions = item.decisions or {}
        approved = {
            field_name: value
            for field_name, value in (item.write_values or {}).items()
            if decisions.get(field_name) is ReviewDecision.APPLY_AUTOMATICALLY
        }
        if not approved:
            return []

        if not item.contact_id and (
            decisions.get("LastName") is not ReviewDecision.APPLY_AUTOMATICALLY
        ):
            if any(
                decision is ReviewDecision.MAKE_MANUALLY
                for decision in decisions.values()
            ):
                return []
            error = "A new Contact requires an approved Last Name."
            self._fail_contact_fields(
                batch, item, approved, error, action="create Contact"
            )
            raise ProcessingError(error)

        action = (
            "update Contact from approved fields"
            if item.contact_id
            else "create Contact from approved fields"
        )
        result_status = ActionStatus.APPLIED
        recovery_error: SalesforceError | None = None
        original_target = item.contact_id
        if item.contact_id:
            try:
                fresh_contact = self.client.get_record(
                    "Contact", item.contact_id, ["Id", *approved]
                )
                changed_since_preview = {
                    field_name: fresh_contact.get(field_name)
                    for field_name, value in approved.items()
                    if not _values_equal(
                        fresh_contact.get(field_name),
                        (item.original_contact or {}).get(field_name),
                    )
                    and not _values_equal(fresh_contact.get(field_name), value)
                }
                if changed_since_preview:
                    error = (
                        "Contact fields changed in Salesforce after the preview; "
                        "the proposed update was not applied."
                    )
                    self._fail_contact_fields(
                        batch,
                        item,
                        approved,
                        error,
                        action="final Salesforce check",
                    )
                    raise ProcessingError(error)
                approved = {
                    field_name: value
                    for field_name, value in approved.items()
                    if not _values_equal(fresh_contact.get(field_name), value)
                }
                if not approved:
                    return []
                self._update_record("Contact", item.contact_id, approved)
            except SalesforceError as error:
                self._fail_contact_fields(
                    batch,
                    item,
                    approved,
                    str(error),
                    action=action,
                    error_code=error.error_code or "",
                    salesforce_message=error.salesforce_message or "",
                )
                raise ProcessingError(str(error)) from error
        else:
            payload = {
                "AccountId": self._contact_owner_account_id(batch, item),
                **approved,
            }
            aggregate = self._contact_proposal(
                batch,
                item,
                field_name="Contact",
                label=f"Contact: {self._contact_review_identity(item)}",
                original_value={},
                proposed_value=payload,
            )
            try:
                item.contact_id = self._create_record("Contact", payload)
            except SalesforceError as error:
                if _is_duplicate_contact_error(error):
                    recovery = self._recover_duplicate_contact(
                        batch,
                        item.row,
                        aggregate,
                        item.resolution,
                        error,
                        append_audit=False,
                    )
                    if recovery.status is ActionStatus.REJECTED:
                        item.ignored = True
                        for field_name in approved:
                            suffix, field_label = self._contact_field_metadata(
                                field_name
                            )
                            proposal = self._contact_field_proposal(
                                batch, item, suffix, field_name, field_label
                            )
                            result = ActionResult(
                                proposal,
                                ReviewDecision.WILL_NOT_BE_MADE,
                                ActionStatus.REJECTED,
                                action=recovery.action,
                                error=recovery.error,
                                error_code=recovery.error_code,
                                salesforce_message=recovery.salesforce_message,
                                final_value=proposal.original_value,
                            )
                            item.results[field_name] = result
                            self._append_audit(result)
                        return []
                    item.contact_id = recovery.proposal.target_record_id
                    item.current_contact = dict(item.resolution.selected_contact or {})
                    action = recovery.action
                    result_status = ActionStatus.VERIFIED_MANUAL
                    recovery_error = error
                else:
                    self._fail_contact_fields(
                        batch,
                        item,
                        approved,
                        str(error),
                        action=action,
                        error_code=error.error_code or "",
                        salesforce_message=error.salesforce_message or "",
                    )
                    raise ProcessingError(str(error)) from error

        if result_status is ActionStatus.APPLIED:
            item.current_contact = {
                **(item.current_contact or {}),
                "Id": item.contact_id,
                **approved,
            }
        item.resolution.selected_contact = item.current_contact
        for field_name, proposed_value in approved.items():
            suffix, field_label = self._contact_field_metadata(field_name)
            proposal = self._contact_field_proposal(
                batch, item, suffix, field_name, field_label
            )
            proposal = replace(proposal, target_record_id=item.contact_id)
            final_value = (
                proposed_value
                if result_status is ActionStatus.APPLIED
                else (item.current_contact or {}).get(field_name)
            )
            result = ActionResult(
                proposal,
                ReviewDecision.APPLY_AUTOMATICALLY,
                result_status,
                action=action,
                error=str(recovery_error) if recovery_error is not None else "",
                error_code=(
                    recovery_error.error_code or ""
                    if recovery_error is not None
                    else ""
                ),
                salesforce_message=(
                    recovery_error.salesforce_message or ""
                    if recovery_error is not None
                    else ""
                ),
                final_value=final_value,
            )
            item.results[field_name] = result
            self._append_audit(result)

        if not original_target:
            return self._assign_created_submitter_if_needed(batch, item)
        return []

    @staticmethod
    def _contact_owner_account_id(batch: CaseBatch, item: _ContactWorkItem) -> str:
        """Choose the shared parent as Contact home for multiple related Accounts."""
        scope = _display(item.row.get("contact_identity_scope"))
        if len(item.account_ids) > 1 and scope:
            return scope
        return batch.account_id

    def _fail_contact_fields(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
        values: dict[str, str],
        error: str,
        *,
        action: str,
        error_code: str = "",
        salesforce_message: str = "",
    ) -> None:
        """Audit the same grouped-write failure against each approved field."""
        for field_name in values:
            suffix, field_label = self._contact_field_metadata(field_name)
            proposal = self._contact_field_proposal(
                batch, item, suffix, field_name, field_label
            )
            result = ActionResult(
                proposal,
                ReviewDecision.APPLY_AUTOMATICALLY,
                ActionStatus.FAILED,
                action=action,
                error=error,
                error_code=error_code,
                salesforce_message=salesforce_message,
                final_value=proposal.original_value,
            )
            item.results[field_name] = result
            self._append_audit(result)

    def _execute_manual_contact_work(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
    ) -> list[ActionResult]:
        """Process manual fields only after every automatic Contact write."""
        if item.ignored:
            return []
        decisions = item.decisions or {}
        manual_fields = [
            field_name
            for field_name, decision in decisions.items()
            if decision is ReviewDecision.MAKE_MANUALLY
        ]
        if not manual_fields:
            return []

        created_manually = not item.contact_id
        if created_manually:
            first_field = manual_fields[0]
            suffix, field_label = self._contact_field_metadata(first_field)
            proposal = self._contact_field_proposal(
                batch, item, suffix, first_field, field_label
            )
            try:
                while True:
                    contact_id = self._ask_free_text(
                        FreeTextQuestion(
                            styled(
                                "Create the Contact in Salesforce using every "
                                "approved and manual field, then enter its Contact "
                                "ID: "
                            )
                        )
                    ).strip()
                    if contact_id:
                        break
                    self._display_event(
                        ValidationFeedback(
                            styled("A Contact ID is required for manual verification.")
                        )
                    )
                fresh = self.client.get_record(
                    "Contact", contact_id, CONTACT_REVIEW_FIELDS
                )
            except (KeyboardInterrupt, EOFError) as error:
                self._manual_contact_failure(
                    item,
                    proposal,
                    ActionStatus.INTERRUPTED,
                    "Reviewer interrupted processing.",
                )
                raise ProcessingInterrupted(
                    "Profile Update review was interrupted."
                ) from error
            except SalesforceError as error:
                self._manual_contact_failure(
                    item, proposal, ActionStatus.FAILED, str(error)
                )
                raise ProcessingError(str(error)) from error
            if not _values_equal(fresh.get("AccountId"), batch.account_id):
                error = "The manually created Contact belongs to a different Account."
                self._manual_contact_failure(item, proposal, ActionStatus.FAILED, error)
                raise ProcessingError(error)
            item.contact_id = contact_id
            item.current_contact = fresh
            item.resolution.selected_contact = fresh

            for field_name, decision in decisions.items():
                if decision is not ReviewDecision.APPLY_AUTOMATICALLY:
                    continue
                suffix, field_label = self._contact_field_metadata(field_name)
                approved_proposal = replace(
                    self._contact_field_proposal(
                        batch, item, suffix, field_name, field_label
                    ),
                    target_record_id=contact_id,
                )
                final_value = fresh.get(field_name)
                if not _values_equal(final_value, approved_proposal.proposed_value):
                    error = (
                        "The manually created Contact does not match an approved "
                        f"{field_label} value."
                    )
                    result = ActionResult(
                        approved_proposal,
                        decision,
                        ActionStatus.FAILED,
                        action="verify approved field after manual Contact creation",
                        error=error,
                        final_value=final_value,
                    )
                    item.results[field_name] = result
                    self._append_audit(result)
                    raise ProcessingError(error)
                result = ActionResult(
                    approved_proposal,
                    decision,
                    ActionStatus.VERIFIED_MANUAL,
                    action="verify approved field after manual Contact creation",
                    final_value=final_value,
                )
                item.results[field_name] = result
                self._append_audit(result)

        for field_name in manual_fields:
            self._verify_manual_contact_field(batch, item, field_name)

        if created_manually:
            return self._assign_created_submitter_if_needed(batch, item)
        return []

    def _verify_manual_contact_field(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
        field_name: str,
    ) -> None:
        suffix, field_label = self._contact_field_metadata(field_name)
        proposal = self._contact_field_proposal(
            batch, item, suffix, field_name, field_label
        )
        proposal = replace(proposal, target_record_id=item.contact_id)
        try:
            self._acknowledge(
                AcknowledgementQuestion(
                    styled(
                        "Make the Contact ",
                        ValueFragment(field_label),
                        " change in Salesforce, then press Enter to verify it: ",
                    )
                )
            )
            fresh = self.client.get_record(
                "Contact", item.contact_id, ["Id", field_name]
            )
            final_value = fresh.get(field_name)
            if not _values_equal(final_value, proposal.proposed_value):
                self._display_event(
                    ScalarComparison(
                        f"Manual Contact {field_label} verification",
                        ValueFragment(_display(final_value)),
                        ValueFragment(
                            _display(proposal.proposed_value), ValueOrigin.SUBMITTED
                        ),
                    )
                )
                accepted = self._prompt_yes_no(
                    styled(
                        "Accept the current Salesforce ",
                        ValueFragment(field_label),
                        " value? [yes/no] (default yes): ",
                    ),
                    default_yes=True,
                )
                if not accepted:
                    error = "The differing Salesforce Contact value was not accepted."
                    self._manual_contact_failure(
                        item,
                        proposal,
                        ActionStatus.FAILED,
                        error,
                        final_value=final_value,
                    )
                    raise ProcessingError(error)
        except (KeyboardInterrupt, EOFError) as error:
            self._manual_contact_failure(
                item,
                proposal,
                ActionStatus.INTERRUPTED,
                "Reviewer interrupted processing.",
            )
            raise ProcessingInterrupted(
                "Profile Update review was interrupted."
            ) from error
        except SalesforceError as error:
            self._manual_contact_failure(
                item, proposal, ActionStatus.FAILED, str(error)
            )
            raise ProcessingError(str(error)) from error

        result = ActionResult(
            proposal,
            ReviewDecision.MAKE_MANUALLY,
            ActionStatus.VERIFIED_MANUAL,
            action="verify Contact field manually",
            final_value=final_value,
        )
        item.results[field_name] = result
        self._append_audit(result)
        item.current_contact = {**(item.current_contact or {}), field_name: final_value}

    def _manual_contact_failure(
        self,
        item: _ContactWorkItem,
        proposal: ChangeProposal,
        status: ActionStatus,
        error: str,
        *,
        final_value: Any = _FINAL_VALUE_UNSET,
    ) -> None:
        result = ActionResult(
            proposal,
            ReviewDecision.MAKE_MANUALLY,
            status,
            action="verify Contact field manually",
            error=error,
            final_value=final_value,
        )
        item.results[proposal.field_name] = result
        self._append_audit(result)

    @staticmethod
    def _contact_field_metadata(field_name: str) -> tuple[str, str]:
        for suffix, contact_field, field_label in CONTACT_SUFFIX_FIELDS:
            if contact_field == field_name:
                return suffix, field_label
        raise ValueError(f"Unknown Contact field {field_name!r}.")

    def _assign_created_submitter_if_needed(
        self, batch: CaseBatch, item: _ContactWorkItem
    ) -> list[ActionResult]:
        if item.submitter_assigned or not any(
            source.kind == "submitter" for source in item.sources
        ):
            return []
        answer = self._ask_choice(
            ChoiceQuestion(
                styled(
                    "Verify that the newly created submitter Contact matches "
                    "the person who submitted this Profile Update? [Y/N] "
                ),
                (
                    ReviewChoice("verify", "Yes, verify identity", ("y", "yes")),
                    ReviewChoice(
                        "defer", "No, leave Case open for follow-up", ("n", "no")
                    ),
                ),
                styled("Choose Y to verify or N to defer Case linking."),
            )
        )
        if answer != "verify":
            raise ProcessingStoppedEarly
        item.submitter_assigned = True
        return [
            self._assign_created_submitter_to_case(
                batch, item.row, item.resolution, item.contact_id
            )
        ]

    def _refresh_completed_contacts(self, items: list[_ContactWorkItem]) -> None:
        """Refresh final Contact state before role links and response text."""
        for item in items:
            if item.ignored or not item.contact_id:
                continue
            item.current_contact = self.client.get_record(
                "Contact", item.contact_id, CONTACT_REVIEW_FIELDS
            )
            item.resolution.selected_contact = item.current_contact

    def _contact_proposal(
        self,
        batch: CaseBatch,
        item: _ContactWorkItem,
        *,
        field_name: str,
        label: str,
        original_value: Any,
        proposed_value: Any,
        warnings: str = "",
    ) -> ChangeProposal:
        """Build a Contact proposal with every contributing source ID."""
        base = self._proposal(
            batch,
            item.row,
            target_object="Contact",
            target_record_id=item.contact_id or "(new)",
            field_name=field_name,
            label=label,
            original_value=original_value,
            proposed_value=proposed_value,
            resolution=item.resolution,
        )
        return ChangeProposal(
            **{
                **base.__dict__,
                "source_submission_ids": item.source_submission_ids,
                "warnings": "\n".join(
                    value for value in (base.warnings, warnings) if value
                ),
            }
        )

    def _fresh_family_account_ids(self, batch: CaseBatch) -> set[str]:
        target = self.client.get_record("Account", batch.account_id, ["Id", "ParentId"])
        parent_id = _display(target.get("ParentId"))
        family_accounts = [target]
        if parent_id:
            family_accounts.extend(
                self.client.query_records(
                    "Account",
                    ["Id", "ParentId"],
                    where=(
                        f"Id = '{escape_soql_string(parent_id)}' OR "
                        f"ParentId = '{escape_soql_string(parent_id)}'"
                    ),
                    order_by="Id ASC",
                )
            )
        return family_account_ids(target, family_accounts)

    def _review_resolution_choice(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        resolution: ContactResolution,
    ) -> _ResolvedContact:
        """Finish all operator choices without changing Salesforce."""
        if resolution.classification is ContactResolutionClassification.USE_EXISTING:
            self._audit_resolution(
                batch,
                row,
                resolution,
                ActionStatus.NOOP,
                "automatic exact Contact selection",
            )
            return _ResolvedContact(
                resolution,
                contact_id=_display((resolution.selected_contact or {}).get("Id")),
            )

        if resolution.classification is ContactResolutionClassification.CREATE_NEW:
            self._audit_resolution(
                batch,
                row,
                resolution,
                ActionStatus.NOOP,
                "no safe existing Contact match",
            )
            return _ResolvedContact(resolution)

        if resolution.classification is ContactResolutionClassification.LIKELY_TYPO:
            candidate = resolution.selected_contact or resolution.candidates[0]
            self._show_contact_details("Suggested Contact", candidate)
            candidate_email, candidate_key, _ = normalize_email(candidate.get("Email"))
            self._display_event(
                WarningNotice(
                    styled(
                        "Likely email typo: ",
                        ValueFragment(resolution.normalized_email),
                        " was compared as ",
                        ValueFragment(resolution.comparison_key),
                        ". The suggested correction is ",
                        ValueFragment(candidate_email or "(blank)"),
                        " (",
                        ValueFragment(candidate_key or "no valid key"),
                        ").",
                    )
                )
            )
            try:
                confirmed = self._prompt_yes_no(
                    styled("Use this suggested Contact? [yes/no]: ")
                )
            except StopIteration as error:
                raise ProcessingError(
                    "A likely typo Contact requires operator confirmation."
                ) from error
            if confirmed:
                resolution.selected_contact = candidate
                self._audit_resolution(
                    batch,
                    row,
                    resolution,
                    ActionStatus.VERIFIED_MANUAL,
                    "confirm likely typo Contact",
                )
                return _ResolvedContact(
                    resolution, contact_id=_display(candidate.get("Id"))
                )
            resolution.classification = ContactResolutionClassification.AMBIGUOUS
            resolution.reason = "The operator rejected the likely typo suggestion."

        return self._prompt_ambiguous_resolution(batch, row, resolution)

    def _review_role_name_identity(
        self, batch: CaseBatch, item: _ContactWorkItem
    ) -> _ResolvedContact:
        """Resolve a changed role name before allowing Contact field review."""
        resolution = item.resolution
        incumbent = item.incumbent_contact or {}
        self._display_event(
            Heading(styled("Role name identity review", ITEM_SEPARATOR), ITEM_SEPARATOR)
        )
        self._show_contact_details(
            "Current role Contact (identity unconfirmed)", incumbent
        )
        for index, candidate in enumerate(resolution.candidates, start=1):
            self._show_contact_details(f"Exact-name family match {index}", candidate)

        choices = tuple(
            ReviewChoice(str(index), f"Select exact-name Contact {index}")
            for index in range(1, len(resolution.candidates) + 1)
        )
        if is_generic_mailbox(_display(incumbent.get("Email"))):
            choices += (
                ReviewChoice("rename", "Rename this shared or functional Contact"),
            )
        choices += (
            ReviewChoice("create", "Create a new Contact", ("c",)),
            ReviewChoice("defer", "Defer and leave the Case pending", ("d",)),
        )
        answer = self._ask_choice(
            ChoiceQuestion(
                styled("Choose the Contact identity for this changed role name: "),
                choices,
                styled("Identity selection does not approve the role assignment."),
            )
        )
        if answer == "defer":
            self._audit_resolution(
                batch,
                item.row,
                resolution,
                ActionStatus.DEFERRED_MANUAL,
                "defer changed role name identity",
            )
            raise ProcessingStoppedEarly
        if answer == "create":
            resolution.classification = ContactResolutionClassification.CREATE_NEW
            resolution.selected_contact = None
            resolution.reason = (
                "The operator chose to create a Contact for the submitted name."
            )
            self._audit_resolution(
                batch,
                item.row,
                resolution,
                ActionStatus.NOOP,
                "operator chose create Contact",
            )
            return _ResolvedContact(resolution)
        if answer == "rename":
            resolution.classification = ContactResolutionClassification.USE_EXISTING
            resolution.selected_contact = incumbent
            resolution.reason = "The operator explicitly chose to rename the shared or functional Contact."
            self._audit_resolution(
                batch,
                item.row,
                resolution,
                ActionStatus.VERIFIED_MANUAL,
                "operator chose shared Contact rename",
            )
            return _ResolvedContact(
                resolution, contact_id=_display(incumbent.get("Id"))
            )
        if answer.isdigit() and 1 <= int(answer) <= len(resolution.candidates):
            selected = resolution.candidates[int(answer) - 1]
            resolution.classification = ContactResolutionClassification.USE_EXISTING
            resolution.selected_contact = selected
            resolution.reason = "The operator selected an exact-name family Contact."
            self._audit_resolution(
                batch,
                item.row,
                resolution,
                ActionStatus.VERIFIED_MANUAL,
                "operator selected exact-name Contact",
            )
            return _ResolvedContact(resolution, contact_id=_display(selected.get("Id")))
        raise ProcessingError(
            "A changed role name requires an explicit identity choice."
        )

    def _prompt_ambiguous_resolution(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        resolution: ContactResolution,
    ) -> _ResolvedContact:
        self._display_event(
            Heading(
                styled(
                    "Contact resolution for ",
                    ValueFragment(
                        resolution.normalized_email or "(invalid email)",
                        ValueOrigin.SUBMITTED,
                    ),
                ),
                ITEM_SEPARATOR,
            )
        )
        for index, candidate in enumerate(resolution.candidates, start=1):
            self._show_contact_details(f"Candidate {index}", candidate)
        while True:
            candidate_range = (
                f"1-{len(resolution.candidates)}, " if resolution.candidates else ""
            )
            try:
                answer = self._ask_choice(
                    ChoiceQuestion(
                        styled(f"Contact choice [{candidate_range}create/ignore]: "),
                        tuple(
                            ReviewChoice(str(index), f"Candidate {index}")
                            for index in range(1, len(resolution.candidates) + 1)
                        )
                        + (
                            ReviewChoice("create", "create", ("c",)),
                            ReviewChoice("ignore", "ignore", ("i",)),
                        ),
                        styled("Choose a candidate number, create, or ignore."),
                    )
                )
            except StopIteration as error:
                self._audit_resolution(
                    batch,
                    row,
                    resolution,
                    ActionStatus.FAILED,
                    "resolve ambiguous Contact",
                )
                raise ProcessingError(
                    "Multiple Salesforce Contacts require an explicit "
                    "operator selection."
                ) from error
            if answer == "create":
                resolution.classification = ContactResolutionClassification.CREATE_NEW
                resolution.selected_contact = None
                resolution.reason = "The operator chose to create a new Contact."
                self._audit_resolution(
                    batch,
                    row,
                    resolution,
                    ActionStatus.NOOP,
                    "operator selected create new Contact",
                )
                return _ResolvedContact(resolution)
            if answer == "ignore":
                resolution.selected_contact = None
                resolution.reason = "The operator ignored this email entry."
                self._audit_resolution(
                    batch,
                    row,
                    resolution,
                    ActionStatus.REJECTED,
                    "operator ignored Contact resolution",
                )
                return _ResolvedContact(resolution, ignored=True)
            if answer.isdigit() and 1 <= int(answer) <= len(resolution.candidates):
                selected = resolution.candidates[int(answer) - 1]
                resolution.selected_contact = selected
                resolution.reason = "The operator selected an existing Contact."
                self._audit_resolution(
                    batch,
                    row,
                    resolution,
                    ActionStatus.VERIFIED_MANUAL,
                    "operator selected existing Contact",
                )
                return _ResolvedContact(
                    resolution, contact_id=_display(selected.get("Id"))
                )

    def _audit_resolution(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        resolution: ContactResolution,
        status: ActionStatus,
        action: str,
    ) -> None:
        proposal = self._proposal(
            batch,
            row,
            target_object="Contact",
            target_record_id=_display((resolution.selected_contact or {}).get("Id")),
            field_name="resolution",
            label="Contact resolution",
            original_value="",
            proposed_value=resolution.normalized_email,
            resolution=resolution,
        )
        self._append_audit(ActionResult(proposal, None, status, action=action))

    def _assign_created_submitter_to_case(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        resolution: ContactResolution,
        contact_id: str,
    ) -> ActionResult:
        proposal = self._proposal(
            batch,
            row,
            target_object="Case",
            target_record_id=batch.case_id,
            field_name="ContactId",
            label="Case Submitter Contact",
            original_value="",
            proposed_value=contact_id,
            resolution=resolution,
        )
        try:
            self._update_record("Case", batch.case_id, {"ContactId": contact_id})
        except SalesforceError as error:
            result = ActionResult(
                proposal,
                None,
                ActionStatus.FAILED,
                action="assign created submitter Contact to Case",
                error=str(error),
            )
            self._append_audit(result)
            raise ProcessingError(str(error)) from error
        result = ActionResult(
            proposal,
            None,
            ActionStatus.APPLIED,
            action="assign created submitter Contact to Case",
        )
        self._append_audit(result)
        return result

    def _assign_reconciled_roles(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        submissions: list[dict[str, Any]],
        items: list[_ContactWorkItem],
        source_mapping: dict[tuple[str, str, str], str],
        *,
        target_account_id: str,
        target_account_name: str,
        parent_routed: bool,
        role_contact_snapshots: dict[tuple[str, str], _RoleContactSnapshot],
    ) -> tuple[list[ActionResult], list[_RoleResponse]]:
        """Link roles using the preserved source mapping; never mutate Contacts."""
        results: list[ActionResult] = []
        responses: list[_RoleResponse] = []
        items_by_key = {item.key: item for item in items}
        for role in ACCOUNT_ROLE_DEFINITIONS:
            submitted = _submitted_role_values(submissions, row, role)
            if not any(submitted.values()):
                continue
            original = role_contact_snapshots[(target_account_id, role.prefix)]
            original_contact = original.contact
            item: _ContactWorkItem | None = None
            for submission in reversed(submissions):
                if not any(
                    normalize_contact_value(suffix, submission.get(source_field))
                    for suffix, source_field in role.submitted_fields
                ):
                    continue
                source_key = (
                    "role",
                    role.prefix,
                    _display(submission.get("Id")),
                )
                mapped_key = source_mapping.get(source_key)
                if mapped_key:
                    item = items_by_key.get(mapped_key)
                    break
            if item is None or item.ignored or not item.contact_id:
                reason = (
                    f"{role.label} role could not be linked because its submitted "
                    "Contact could not be safely resolved. Review the submitted "
                    "Contact details, then retry the Case."
                )
                self._record_handoff(
                    batch,
                    reason,
                    target_object="Account",
                    target_record_id=target_account_id,
                    field_name=role.account_lookup,
                    proposed_value=(
                        item.resolution.normalized_email
                        if item is not None
                        else "submitted Contact unresolved"
                    ),
                )
                responses.append(
                    self._build_role_response(
                        row,
                        role.label,
                        original_contact,
                        original_contact,
                        changed=False,
                    )
                )
                continue
            if item.handoff_reasons:
                self._record_handoff(
                    batch,
                    f"{role.label} role link is held because its Contact requires "
                    "operator follow-up: " + "; ".join(item.handoff_reasons),
                    target_object="Account",
                    target_record_id=target_account_id,
                    field_name=role.account_lookup,
                    proposed_value=item.contact_id,
                )
                continue

            # A routine replacement changes only this submitted Account role.
            # Other role links and the Contact's Account association stay intact.
            if original.contact_id and original.contact_id != item.contact_id:
                lookups = [
                    definition.account_lookup for definition in ACCOUNT_ROLE_DEFINITIONS
                ]
                where = " OR ".join(
                    f"{field} = '{escape_soql_string(original.contact_id)}'"
                    for field in lookups
                )
                try:
                    linked_accounts = self.client.query_records(
                        "Account", ["Id", "Name", *lookups], where=where
                    )
                except SalesforceError as error:
                    self._record_handoff(
                        batch,
                        f"Could not verify every Account role for outgoing Contact "
                        f"{original.contact_id}: {error}. The requested role link "
                        "remains unchanged; retry after resolving the Salesforce "
                        "lookup error.",
                        target_object="Contact",
                        target_record_id=original.contact_id,
                        field_name="Account roles",
                    )
                    continue
                other_roles = [
                    (
                        f"{linked_role.label} on "
                        f"{_display(account.get('Name')) or _display(account.get('Id'))}"
                    )
                    for account in linked_accounts
                    for linked_role in ACCOUNT_ROLE_DEFINITIONS
                    if _display(account.get(linked_role.account_lookup))
                    == original.contact_id
                    and not (
                        _display(account.get("Id")) == target_account_id
                        and linked_role.account_lookup == role.account_lookup
                    )
                ]
                if other_roles:
                    self._display_event(
                        Notice(
                            styled(
                                f"{_contact_summary(original_contact) or original.contact_id} "
                                "also holds these Account roles: "
                                f"{'; '.join(other_roles)}. They will stay unchanged, "
                                "and the Contact will remain associated with its company."
                            )
                        )
                    )

            final_contact = item.current_contact
            if final_contact is None:
                final_contact = self.client.get_record(
                    "Contact", item.contact_id, CONTACT_REVIEW_FIELDS
                )
            result = self._review_proposal(
                self._proposal(
                    batch,
                    row,
                    target_object="Account",
                    target_record_id=target_account_id,
                    field_name=role.account_lookup,
                    label=(
                        f"{role.label} Account Role — "
                        f"{target_account_name or target_account_id}"
                        if parent_routed
                        else f"{role.label} Account Role"
                    ),
                    proposed_value=item.contact_id,
                    resolution=item.resolution,
                ),
                original_display=_contact_name_email(original_contact),
                proposed_display=_contact_name_email(final_contact),
            )
            results.append(result)
            if (
                original.contact_id
                and original.contact_id != item.contact_id
                and result.status
                in {ActionStatus.APPLIED, ActionStatus.VERIFIED_MANUAL}
            ):
                self._ensure_departure_note(
                    batch,
                    original.contact_id,
                    role.label,
                    original_contact,
                    final_contact,
                    target_account_name,
                )
            previous_contact = original_contact
            contact_changed = any(
                result.status in {ActionStatus.APPLIED, ActionStatus.VERIFIED_MANUAL}
                for result in (item.results or {}).values()
            )
            changed = contact_changed or result.status in {
                ActionStatus.APPLIED,
                ActionStatus.VERIFIED_MANUAL,
            }
            responses.append(
                self._build_role_response(
                    row,
                    role.label,
                    (
                        final_contact
                        if result.status is not ActionStatus.REJECTED
                        else previous_contact
                    ),
                    previous_contact,
                    changed=changed,
                )
            )
        return results, responses

    def _ensure_departure_note(
        self,
        batch: CaseBatch,
        contact_id: str,
        role_label: str,
        former_contact: dict[str, Any] | None,
        replacement: dict[str, Any] | None,
        account_name: str,
    ) -> None:
        """Create one retry-safe Salesforce Note for a confirmed departure."""
        source_ids = ", ".join(sorted(batch.source_submission_ids))
        title = f"Profile Update departure: {role_label} ({source_ids})"
        former_name = _contact_summary(former_contact) or contact_id
        replacement_name = (
            _contact_summary(replacement) or "(replacement not identified)"
        )
        body = (
            f"{former_name} was removed as {role_label} for {account_name}. "
            f"Replacement: {replacement_name}. Profile Update source(s): {source_ids}."
        )
        where = (
            f"ParentId = '{escape_soql_string(contact_id)}' AND "
            f"Title = '{escape_soql_string(title)}'"
        )
        try:
            existing = self.client.query_records(
                "Note", ["Id", "Title", "Body", "ParentId"], where=where
            )
            if any(_display(note.get("Body")) == body for note in existing):
                return
            self._create_record(
                "Note",
                {"ParentId": contact_id, "Title": title, "Body": body},
            )
        except SalesforceError as error:
            self._record_handoff(
                batch,
                f"The role change was completed, but the Contact Note could not be verified or created: {error}",
                target_object="Contact",
                target_record_id=contact_id,
                field_name="Notes",
                proposed_value=body,
            )

    @staticmethod
    def _contact_review_identity(item: _ContactWorkItem) -> str:
        """Return a person/email label that does not depend on a role."""
        contact = item.current_contact or item.resolution.selected_contact or {}
        reconciled = item.reconciled or {}
        name = " ".join(
            value
            for value in (
                reconciled.get("first_name") or _display(contact.get("FirstName")),
                reconciled.get("last_name") or _display(contact.get("LastName")),
            )
            if value
        )
        email = (
            reconciled.get("email")
            or item.resolution.normalized_email
            or _display(contact.get("Email"))
        )
        if name and email:
            return f"{name} <{email}>"
        return name or email or "(unidentified)"

    def _finish_batch(
        self,
        batch: CaseBatch,
        response_writer: _ResponseWriter,
        results: list[ActionResult],
        account_results: list[ActionResult],
        role_responses: list[_RoleResponse],
        contact_ids: set[str],
    ) -> bool:
        request_responses = self._review_request_items(batch)
        emails = format_response_emails(
            account_results, role_responses, request_responses
        )
        all_sent = True
        for email, text in emails.items():
            response_writer.append(batch.case_id, email, text)
            self._display_event(
                ResponseEmail(ValueFragment(email, ValueOrigin.SUBMITTED), text)
            )
            saved = self._batch_outcomes(batch).get(f"email:{email}")
            if saved == "sent":
                sent = True
            else:
                sent = self._prompt_yes_no(
                    styled(
                        "Was the response email to ",
                        ValueFragment(email, ValueOrigin.SUBMITTED),
                        " sent? [yes/no]: ",
                    )
                )
            self._record_batch_outcome(
                batch, f"email:{email}", "sent" if sent else "not_sent"
            )
            all_sent = all_sent and sent
            if not sent:
                self._record_handoff(
                    batch,
                    f"The response email to {email} remains unsent, so the Case "
                    "cannot close. Next step: send the prepared email and resume "
                    "this review session to confirm it.",
                    target_object="Case",
                    target_record_id=batch.case_id,
                    field_name="response_email",
                    proposed_value=email,
                    update_queue=False,
                )

        if self._batch_outcomes(batch).get("future_change_task") == "created":
            plan_outcome = self._batch_outcomes(batch).get("future_change_plan")
            if plan_outcome != "sent":
                plan_choice = self._ask_choice(
                    ChoiceQuestion(
                        styled(
                            "Have you sent the participant the plan for the future "
                            "company or facility change on Case ",
                            ValueFragment(batch.case_number or batch.case_id),
                            " (effective ",
                            ValueFragment(
                                ", ".join(
                                    _future_effective_dates(
                                        batch, self.now.astimezone(CHICAGO).date()
                                    )
                                )
                            ),
                            ")? ",
                        ),
                        (
                            ReviewChoice(
                                "yes", "yes, the participant received the plan"
                            ),
                            ReviewChoice("no", "no, the plan is still pending"),
                        ),
                        styled(
                            "The Case can close after the participant receives this plan."
                        ),
                    )
                )
                plan_outcome = "sent" if plan_choice == "yes" else "pending"
                self._record_batch_outcome(batch, "future_change_plan", plan_outcome)
            if plan_outcome != "sent":
                all_sent = False
                self._record_handoff(
                    batch,
                    "The participant's future-change plan remains unsent, so the "
                    "Case cannot close. Next step: send the plan and resume this "
                    "review session to confirm delivery.",
                    target_object="Case",
                    target_record_id=batch.case_id,
                    field_name="future_change_plan",
                    proposed_value=batch.case_number or batch.case_id,
                    update_queue=False,
                )
            else:
                self._block_future_change_queue(batch)

        successful_without_email = any(
            result.status in {ActionStatus.APPLIED, ActionStatus.VERIFIED_MANUAL}
            and not result.proposal.submitter_email.strip()
            for result in results
        )
        missing_role_email = any(
            not response.submitter_email.strip() for response in role_responses
        )
        if successful_without_email or missing_role_email:
            self._record_handoff(
                batch,
                "Completed Profile Update work has no submitter email address "
                "for its response, so the Case cannot close. Next step: confirm "
                "the correct recipient and record the response through the "
                "approved email process.",
                target_object="Case",
                target_record_id=batch.case_id,
                field_name="response_recipient",
                update_queue=False,
            )
        all_sent = all_sent and not successful_without_email and not missing_role_email
        if (
            not self._blank_pending_source_ids
            and self.participant_user_provisioning is not None
        ):
            self._provision_missing_participant_users(batch, contact_ids)
        if self._handoff_reasons:
            self._show_manager_handoff_summary(batch, results, account_results)
        for source_id in batch.source_submission_ids:
            if source_id in self._blank_pending_source_ids:
                self._display_event(
                    WarningNotice(
                        styled(
                            f"Profile Update {source_id} remains open because its blank-submission response is pending."
                        )
                    )
                )
                continue
            unresolved_requests = [
                change
                for change in self._queued_request_items(batch)
                if source_id in change.source_submission_ids and change.outcome is None
            ]
            if unresolved_requests:
                self._display_event(
                    WarningNotice(
                        styled(
                            f"Profile Update {source_id} remains open because "
                            "a submitted request has no recorded result."
                        )
                    )
                )
                continue
            source_outcome = f"profile_change:{source_id}"
            if self._batch_outcomes(batch).get(source_outcome) != "closed":
                self._update_status_with_audit(
                    batch,
                    source_id,
                    "Company_Profile_Change__c",
                    "Status__c",
                    ProfileChangeStatus.CLOSED,
                )
                self._record_batch_outcome(batch, source_outcome, "closed")
            self._record_batch_outcome(batch, "profile_change", "closed")
        case_status = (
            CaseStatus.PENDING
            if self._case_pending or not all_sent
            else CaseStatus.CLOSED
        )
        case_outcome = "closed" if case_status is CaseStatus.CLOSED else "pending"
        if self._batch_outcomes(batch).get("case") != case_outcome:
            self._update_status_with_audit(
                batch,
                batch.case_id,
                "Case",
                "Status",
                case_status,
            )
            self._record_batch_outcome(batch, "case", case_outcome)
        return self._case_pending or not all_sent

    def _show_manager_handoff_summary(
        self,
        batch: CaseBatch,
        results: list[ActionResult],
        account_results: list[ActionResult],
    ) -> None:
        """Display a copyable summary of completed work and manager follow-up."""
        lines = [f"Manager handoff summary — Case {batch.case_number or batch.case_id}"]
        completed = [
            result
            for result in results
            if result.status in {ActionStatus.APPLIED, ActionStatus.VERIFIED_MANUAL}
        ]
        if completed:
            lines.append("Completed changes:")
            lines.extend(
                f"- {result.proposal.label}: "
                f"{_display(result.proposal.original_value) or '(blank)'} → "
                f"{_display(result.final_value if result.final_value is not _FINAL_VALUE_UNSET else result.proposal.proposed_value)}"
                for result in completed
            )
        else:
            lines.append("Completed changes: none recorded")
        if self._handoff_reasons:
            lines.append("Pending decisions:")
            lines.extend(
                f"- {reason}" for reason in dict.fromkeys(self._handoff_reasons)
            )
        else:
            lines.append("Pending decisions: none recorded")

        key_answers = list(
            dict.fromkeys(
                row.get("key_answers", "").strip()
                for row in batch.rows
                if row.get("key_answers", "").strip()
            )
        )
        if key_answers:
            lines.append("Key Update answers:")
            lines.extend(f"- {answer.replace(chr(10), '; ')}" for answer in key_answers)

        moves = [
            result
            for result in account_results
            if result.proposal.field_name
            in {
                "BillingStreet",
                "BillingCity",
                "BillingState",
                "BillingPostalCode",
                "BillingCountry",
            }
            and result.proposal.original_value != result.proposal.proposed_value
        ]
        if moves:
            lines.append("Facility move:")
            lines.extend(
                f"- {result.proposal.label}: {_display(result.proposal.original_value) or '(blank)'} → {_display(result.proposal.proposed_value)}"
                for result in moves
            )
            lines.append(
                "- Driving time: no route distance is available; estimate at 30 miles per hour when the distance is known."
            )

        try:
            audits = self.client.query_records(
                "Cert_Audit__c",
                list(dict.fromkeys(PROFILE_AUDIT_FIELDS)),
                where=f"Cert_Account__c = '{escape_soql_string(batch.account_id)}'",
                order_by="Cert_Audit_Date__c ASC",
            )
            timeline = _manager_audit_timeline(audits, self.now.date())
            lines.append("Audit timeline:")
            lines.extend(
                f"- {entry}" for entry in timeline or ["No qualifying Audits found."]
            )
        except Exception as error:
            lines.append(
                f"Audit timeline unavailable: {_display(error) or 'Salesforce query failed'}."
            )
        if self._handoff_reasons:
            lines.append(
                "Suggested next step: review the pending decisions above and coordinate with the manager."
            )
        self._display_event(Notice(styled("\n".join(lines))))

    def _batch_outcomes(self, batch: CaseBatch) -> dict[str, str]:
        if self._queue_store is None:
            return {}
        return next(
            (
                dict(item.outcomes)
                for item in self._queue_store.manifest.batches
                if item.case.record_id == batch.case_id
            ),
            {},
        )

    def _batch_response_context(self, batch: CaseBatch) -> str:
        if self._queue_store is None:
            return ""
        return next(
            (
                item.response_context
                for item in self._queue_store.manifest.batches
                if item.case.record_id == batch.case_id
            ),
            "",
        )

    def _record_batch_context(self, batch: CaseBatch, context: str) -> None:
        if self._queue_store is None:
            return
        queued = next(
            (
                item
                for item in self._queue_store.manifest.batches
                if item.case.record_id == batch.case_id
            ),
            None,
        )
        if queued is not None:
            self._queue_store.record_batch_state(queued.id, response_context=context)

    def _record_batch_outcome(self, batch: CaseBatch, key: str, value: str) -> None:
        if self._queue_store is not None:
            queue_batch = next(
                (
                    item
                    for item in self._queue_store.manifest.batches
                    if item.case.record_id == batch.case_id
                ),
                None,
            )
            if queue_batch is not None:
                self._queue_store.record_batch_state(
                    queue_batch.id, outcome=(key, value)
                )
            self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _queued_request_items(self, batch: CaseBatch):
        if self._queue_store is None:
            return ()
        source_ids = set(batch.source_submission_ids)
        return tuple(
            change
            for queued_batch in self._queue_store.manifest.batches
            if queued_batch.case.record_id == batch.case_id
            for row in queued_batch.rows
            for change in row.changes
            if change.context == "request_item"
            and source_ids.intersection(change.source_submission_ids)
        )

    def _refresh_request_items_from_fresh(
        self, batch: CaseBatch, submissions: dict[str, dict[str, Any]]
    ) -> None:
        """Backfill request queue items from fresh records, including older CSVs."""
        if self._review_rows is None:
            return
        source_ids = set(batch.source_submission_ids)
        changed = False
        for row in self._review_rows:
            row_sources = set(_json_string_list(row.get("source_submission_ids", "[]")))
            if not source_ids.intersection(row_sources):
                continue
            # New staging snapshots carry this field, even when it is empty.
            # Only older CSVs that predate the field need a live-record backfill.
            if "request_items" in row:
                continue
            requests = [
                {
                    "source_submission_id": source_id,
                    "field": field_name,
                    "value": _display(submissions[source_id].get(field_name)),
                }
                for source_id in sorted(source_ids.intersection(row_sources))
                for field_name in ("Comments__c", "Other_Personnel_Notes__c")
                if _display(submissions[source_id].get(field_name))
            ]
            serialized = json.dumps(requests, ensure_ascii=False, sort_keys=True)
            if row.get("request_items") != serialized:
                row["request_items"] = serialized
                changed = True
        if changed:
            self.refresh_review_queue(self._review_rows)

    def _review_request_items(self, batch: CaseBatch):
        """Record an addressed or handed-off result for every open request."""
        from .review_ui import FreeTextQuestion

        responses = []
        for change in self._queued_request_items(batch):
            if change.outcome is not None:
                # Queue outcomes are stored as "addressed: ..." or "handed off: ...".
                outcome, _, result = change.outcome.partition(": ")
                email = self._request_submitter_email(batch, change)
                responses.append((email, change.label, outcome, result))
                continue
            decision = self._ask_choice(
                ChoiceQuestion(
                    styled(
                        "Request: ",
                        ValueFragment(
                            str(change.proposed_value), ValueOrigin.SUBMITTED
                        ),
                        "\nWas this request addressed or handed off? ",
                    ),
                    (
                        ReviewChoice("addressed", "addressed"),
                        ReviewChoice("handed_off", "handed off"),
                    ),
                    styled("Choose addressed or handed off."),
                )
            )
            while True:
                answer = self.ui.ask(
                    FreeTextQuestion(styled("Briefly record the result: "))
                )
                if not isinstance(answer, FreeTextAnswer):
                    raise UnsupportedReviewInteractionError(
                        "Request result requires a free-text answer."
                    )
                result = answer.text.strip()
                if result:
                    break
                self._display_event(ValidationFeedback(styled("Enter a brief result.")))
            wording = "handed off" if decision == "handed_off" else "addressed"
            proposal = ChangeProposal(
                source_submission_ids=change.source_submission_ids,
                case_id=batch.case_id,
                account_id=batch.account_id,
                account_name=batch.rows[0].get("account_name", ""),
                submitter_email="",
                target_object="Company_Profile_Change__c",
                target_record_id=change.salesforce.record_id,
                field_name=change.field,
                label=change.label,
                original_value="",
                proposed_value=change.proposed_value,
            )
            self._append_audit(
                ActionResult(
                    proposal,
                    None,
                    ActionStatus.HANDED_OFF
                    if decision == "handed_off"
                    else ActionStatus.VERIFIED_MANUAL,
                    action=f"request {wording}",
                    error=result,
                )
            )
            stored = f"{wording}: {result}"
            if self._queue_store is not None:
                self._queue_store.transition(
                    change.id, QueueStatus.COMPLETED, outcome=stored
                )
                self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))
            if decision == "handed_off":
                self._handoff_reasons.append(f"{change.label} was handed off: {result}")
                self._case_pending = True
            responses.append(
                (
                    self._request_submitter_email(batch, change),
                    change.label,
                    wording,
                    result,
                )
            )
        return responses

    def _request_submitter_email(self, batch: CaseBatch, change) -> str:
        if self._review_rows is None:
            return ""
        source_id = change.source_submission_ids[0]
        row = next(
            (
                row
                for row in batch.rows
                if source_id in _json_string_list(row["source_submission_ids"])
            ),
            None,
        )
        return row.get("submitter_email", "").strip() if row else ""

    def _provision_missing_participant_users(
        self, batch: CaseBatch, contact_ids: set[str]
    ) -> None:
        """Create required external Users before finalizing this batch.

        Raising here is intentional: the outer review handler records the Case
        as pending, while the source Profile Updates remain New for a retry.
        """
        if self.provisioning_environment is None:
            self._record_batch_outcome(batch, "portal_user", "deferred")
            self._record_handoff(
                batch,
                "Portal User provisioning configuration is unavailable.",
                target_object="User",
                target_record_id="",
                field_name="Provisioning",
            )
            return
        try:
            outcomes = self.participant_user_provisioning.provision(
                contact_ids,
                self.provisioning_environment,
            )
        except ProvisioningConfigurationError as error:
            error = ParticipantUserProvisioningError(
                ProvisioningOutcome(
                    "",
                    "failed",
                    str(error),
                    "provisioning_configuration_invalid",
                )
            )
            self._append_provisioning_audit(batch, error.outcome, ActionStatus.FAILED)
            self._record_batch_outcome(batch, "portal_user", "failed")
            self._record_handoff(
                batch,
                f"Portal User provisioning failed: {error.outcome.message}",
                target_object="User",
                target_record_id=error.outcome.contact_id,
                field_name="Provisioning",
            )
            return
        except ParticipantUserProvisioningError as error:
            self._append_provisioning_audit(batch, error.outcome, ActionStatus.FAILED)
            self._record_batch_outcome(batch, "portal_user", "failed")
            self._record_handoff(
                batch,
                f"Portal User provisioning failed: {error.outcome.message}",
                target_object="User",
                target_record_id=error.outcome.contact_id,
                field_name="Provisioning",
            )
            return
        for outcome in outcomes:
            if outcome.code == "applicant_portal_access_deferred":
                try:
                    self._acknowledge(
                        AcknowledgementQuestion(
                            styled(
                                outcome.message,
                                " Press Enter to acknowledge and continue: ",
                            )
                        )
                    )
                except (KeyboardInterrupt, EOFError) as error:
                    self._append_batch_event(
                        batch,
                        ActionStatus.INTERRUPTED,
                        action="acknowledge deferred Applicant Portal access",
                        error="Reviewer interrupted processing.",
                    )
                    raise ProcessingInterrupted(
                        "Profile Update review was interrupted before Applicant "
                        "Portal access deferral was acknowledged."
                    ) from error
            status = (
                ActionStatus.APPLIED
                if outcome.action == "created"
                else ActionStatus.NOOP
            )
            if outcome.action == "created":
                self._display_event(Notice(styled(outcome.message)))
            self._append_provisioning_audit(batch, outcome, status)
            self._record_batch_outcome(
                batch,
                "portal_user",
                "deferred"
                if outcome.code == "applicant_portal_access_deferred"
                else "completed",
            )

    def _append_provisioning_audit(
        self, batch: CaseBatch, outcome: ProvisioningOutcome, status: ActionStatus
    ) -> None:
        is_configuration_failure = outcome.code == "provisioning_configuration_invalid"
        proposal = ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object=(
                "External User Provisioning Configuration"
                if is_configuration_failure
                else "User"
            ),
            target_record_id=(
                ""
                if is_configuration_failure
                else outcome.user_id or outcome.contact_id
            ),
            field_name="Provisioning",
            label="External User provisioning",
            original_value="",
            proposed_value=outcome.action,
        )
        self._append_audit(
            ActionResult(
                proposal,
                None,
                status,
                action=(
                    f"external User provisioning configuration {outcome.action}"
                    if is_configuration_failure
                    else f"external User {outcome.action}"
                ),
                error=(
                    outcome.message
                    if status is ActionStatus.FAILED
                    or outcome.code == "applicant_portal_access_deferred"
                    else outcome.warning
                ),
                error_code=outcome.code,
            )
        )

    def _checkpoint_row(self, row: dict[str, str]) -> None:
        account_name = (
            row.get("account_name", "").strip() or row.get("account_id", "").strip()
        )
        submitter_name = row.get("submitter_name", "").strip() or "(name unavailable)"
        submitter_email = (
            row.get("submitter_email", "").strip() or "(email unavailable)"
        )
        source_names = ", ".join(
            _json_string_list(row.get("source_submission_names", "[]"))
        )
        self._display_event(
            StagedRowSummary(
                ValueFragment(account_name or "(unavailable)"),
                ValueFragment(submitter_name, ValueOrigin.SUBMITTED),
                ValueFragment(submitter_email, ValueOrigin.SUBMITTED),
                ValueFragment(source_names or "(unnamed)", ValueOrigin.SUBMITTED),
                contact_details_supplemented=(
                    row.get("has_contact_derived_values") == "true"
                ),
                has_no_update_content=(row.get("has_no_update_content") == "true"),
            )
        )
        answer = self._ask_choice(
            ChoiceQuestion(
                styled(
                    "Continue with this staged row? [C/Continue/Q/Quit] "
                    "(default Continue): "
                ),
                (
                    ReviewChoice("continue", "Continue", ("c",)),
                    ReviewChoice("quit", "Quit", ("q",)),
                ),
                styled("Enter C or Continue, Q or Quit, or press Enter."),
                default_key="continue",
            )
        )
        if answer == "quit":
            raise ProcessingStoppedEarly

    def _show_profile_update_overview(
        self,
        row: dict[str, str],
        submissions: list[dict[str, Any]],
        target_accounts: tuple[dict[str, Any], ...],
        snapshots: dict[tuple[str, str], _RoleContactSnapshot],
    ) -> None:
        """Show a read-only summary of submitted data beside current Salesforce."""
        self._show_submitter_identity_warnings(submissions)
        account = target_accounts[0] if target_accounts else {}
        account_fields = (
            ("Company Name", "Revised_Company_Name__c", "Name", "revised_company_name"),
            (
                "Company Owner",
                "Revised_Company_Owner__c",
                "Company_Owner__c",
                "revised_company_owner",
            ),
            (
                "Facility Street",
                "Revised_Facility_Street__c",
                "BillingStreet",
                "revised_facility_street",
            ),
            (
                "Facility City",
                "Revised_Facility_City__c",
                "BillingCity",
                "revised_facility_city",
            ),
            (
                "Facility State",
                "Revised_Facility_State__c",
                "BillingState",
                "revised_facility_state",
            ),
            (
                "Facility ZIP",
                "Revised_Facility_Zip__c",
                "BillingPostalCode",
                "revised_facility_zip",
            ),
            (
                "Facility Country",
                "Revised_Facility_Country__c",
                "BillingCountry",
                "revised_facility_country",
            ),
        )
        for label, source_field, current_field, csv_field in account_fields:
            submitted = _latest_nonblank(submissions, source_field)
            fallback = row.get(csv_field, "").strip()
            self._display_event(
                ProfileUpdateOverviewRow(
                    "Account",
                    label,
                    ValueFragment(submitted, ValueOrigin.SUBMITTED)
                    if submitted
                    else ValueFragment("(blank)"),
                    ValueFragment(fallback, ValueOrigin.SUPPLEMENTED)
                    if fallback and not submitted
                    else ValueFragment("(none)"),
                    ValueFragment(_display(account.get(current_field)) or "(blank)"),
                )
            )

        for label, csv_field in (
            ("Key Data", "has_key_updates"),
            ("Profile", "comments"),
            ("Profile", "personnel_notes"),
        ):
            raw = row.get(csv_field, "").strip()
            self._display_event(
                ProfileUpdateOverviewRow(
                    label,
                    csv_field.replace("_", " ").title(),
                    ValueFragment(
                        raw or "(blank)",
                        ValueOrigin.SUBMITTED if raw else ValueOrigin.NEUTRAL,
                    ),
                    ValueFragment("(none)"),
                    ValueFragment("(not an Account field)"),
                )
            )
        for role in ACCOUNT_ROLE_DEFINITIONS:
            snapshot = snapshots.get((_display(account.get("Id")), role.prefix))
            current_contact = snapshot.contact if snapshot else None
            matched_contact = None
            try:
                resolutions = json.loads(row.get("contact_resolutions", "[]"))
            except json.JSONDecodeError:
                resolutions = []
            for resolution in resolutions if isinstance(resolutions, list) else []:
                if not isinstance(resolution, dict):
                    continue
                if any(
                    isinstance(source, dict)
                    and source.get("kind") == "role"
                    and source.get("role") == role.prefix
                    for source in resolution.get("sources", [])
                ):
                    selected = resolution.get("selected_contact")
                    if isinstance(selected, dict):
                        matched_contact = selected
                    break
            for suffix, source_field in role.submitted_fields:
                submitted = _latest_nonblank(submissions, source_field)
                staged = row.get(f"{role.prefix}_{suffix}", "").strip()
                supplemented = staged if staged and not submitted else ""
                current_field = {
                    "first_name": "FirstName",
                    "last_name": "LastName",
                    "title": "Title",
                    "email": "Email",
                    "phone": "Phone",
                }[suffix]
                self._display_event(
                    ProfileUpdateOverviewRow(
                        role.label,
                        suffix.replace("_", " ").title(),
                        ValueFragment(submitted, ValueOrigin.SUBMITTED)
                        if submitted
                        else ValueFragment("(blank)"),
                        ValueFragment(supplemented, ValueOrigin.SUPPLEMENTED)
                        if supplemented
                        else ValueFragment("(none)"),
                        ValueFragment(
                            _display(current_contact.get(current_field))
                            if current_contact
                            else "(no current role holder)"
                        ),
                    )
                )
            if matched_contact:
                matched_name = " ".join(
                    filter(
                        None,
                        (
                            _display(matched_contact.get("FirstName")),
                            _display(matched_contact.get("LastName")),
                        ),
                    )
                )
                self._display_event(
                    ProfileUpdateOverviewRow(
                        role.label,
                        "Matched Contact",
                        ValueFragment(
                            " ".join(
                                filter(
                                    None,
                                    (
                                        _latest_nonblank(
                                            submissions, role.first_name_field
                                        ),
                                        _latest_nonblank(
                                            submissions, role.last_name_field
                                        ),
                                    ),
                                )
                            )
                            or "(blank)",
                            ValueOrigin.SUBMITTED,
                        ),
                        ValueFragment(
                            "; ".join(
                                filter(
                                    None,
                                    (
                                        matched_name,
                                        _display(matched_contact.get("Email")),
                                    ),
                                )
                            )
                            or "(unavailable)",
                            ValueOrigin.SUPPLEMENTED,
                        ),
                        ValueFragment(
                            " ".join(
                                filter(
                                    None,
                                    (
                                        _display(current_contact.get("FirstName"))
                                        if current_contact
                                        else "",
                                        _display(current_contact.get("LastName"))
                                        if current_contact
                                        else "",
                                    ),
                                )
                            )
                            or "(no current role holder)"
                        ),
                    )
                )

    def _show_submitter_identity_warnings(
        self, submissions: list[dict[str, Any]]
    ) -> None:
        """Show source-specific identity warnings from freshly fetched submissions."""
        identities: list[tuple[str, str, str]] = []
        for submission in submissions:
            name = normalize_contact_value("name", submission.get("Name__c"))
            email = normalize_contact_value("email", submission.get("Email__c"))
            first_name, last_name = _split_person_name(name)
            source = _display(submission.get("Name") or submission.get("Id"))
            if not first_name or not last_name or not email:
                missing = []
                if not first_name or not last_name:
                    missing.append("full name")
                if not email:
                    missing.append("email")
                self._display_event(
                    WarningNotice(
                        styled(
                            f"Profile Update {source}: incomplete submitter identity "
                            f"(missing {' and '.join(missing)})."
                        )
                    )
                )
            identities.append((source, name, email))

        by_email: dict[str, list[tuple[str, str, str]]] = {}
        by_local: dict[str, list[tuple[str, str, str]]] = {}
        for identity in identities:
            _, email_key, _ = normalize_email(identity[2])
            if email_key:
                by_email.setdefault(email_key, []).append(identity)
                by_local.setdefault(email_key.split("@", 1)[0], []).append(identity)
        for group in by_email.values():
            if len({name.casefold() for _, name, _ in group if name}) > 1:
                for source, name, email in group:
                    self._display_event(
                        WarningNotice(
                            styled(
                                f"Profile Update {source}: submitted name {name!r} "
                                f"shares normalized email {email!r} with a different "
                                "submitted name."
                            )
                        )
                    )
        for group in by_local.values():
            domains = {
                email.rsplit("@", 1)[1].casefold()
                for _, _, email in group
                if "@" in email
            }
            if len(domains) > 1:
                for source, _, email in group:
                    self._display_event(
                        WarningNotice(
                            styled(
                                f"Profile Update {source}: submitter email domain "
                                f"changed to {email!r} across submissions sharing "
                                "the same normalized local part."
                            )
                        )
                    )

    def _fresh_case_submissions(self, batch: CaseBatch) -> dict[str, dict[str, Any]]:
        return {
            source_id: self.client.get_record(
                "Company_Profile_Change__c",
                source_id,
                SUBMISSION_FIELDS,
            )
            for source_id in batch.source_submission_ids
        }

    def _preflight_parent_routing(
        self,
        batch: CaseBatch,
        submissions_by_id: dict[str, dict[str, Any]],
    ) -> _ParentRouting:
        """Refetch one direct child level and validate all child-specific work."""
        account = self.client.get_record(
            "Account", batch.account_id, ACCOUNT_REVIEW_FIELDS
        )
        queried_children = self.client.query_records(
            "Account",
            ACCOUNT_REVIEW_FIELDS,
            where=(f"ParentId = '{escape_soql_string(batch.account_id)}'"),
            order_by="Id ASC",
        )
        direct_children = tuple(
            sorted(
                (
                    child
                    for child in queried_children
                    if not _display(child.get("ParentId"))
                    or _display(child.get("ParentId")) == batch.account_id
                ),
                key=lambda child: _display(child.get("Id")),
            )
        )
        target_qualifies = (
            _display(account.get("Cert_Certification_Status__c"))
            in QUALIFYING_CERTIFICATION_STATUSES
        )
        active_children = tuple(
            child
            for child in direct_children
            if _display(child.get("Cert_Certification_Status__c"))
            in QUALIFYING_CERTIFICATION_STATUSES
        )
        if not direct_children:
            routing = _ParentRouting(
                account,
                (),
                (account,) if target_qualifies else (),
                target_qualifies=target_qualifies,
            )
            self._refresh_affected_account_queue(batch, routing)
            return routing
        hierarchy_conflict_children = active_children if target_qualifies else ()
        conflicts: list[ParentAccountFieldConflict] = []
        if active_children and not target_qualifies:
            seen: set[tuple[str, str]] = set()
            for field_name, label, requested in self._parent_field_requests(
                batch, submissions_by_id
            ):
                identity = (field_name, requested)
                if identity in seen:
                    continue
                seen.add(identity)
                values = [child.get(field_name) for child in active_children]
                if all(_values_equal(values[0], value) for value in values[1:]):
                    continue
                conflicts.append(
                    ParentAccountFieldConflict(
                        label,
                        ValueFragment(requested, ValueOrigin.SUBMITTED),
                        tuple(
                            ParentAccountChildValue(
                                ValueFragment(_display(child.get("Id"))),
                                ValueFragment(
                                    _display(child.get("Name")) or "(unnamed)"
                                ),
                                ValueFragment(_display(child.get(field_name))),
                            )
                            for child in active_children
                        ),
                    )
                )
        routing = _ParentRouting(
            account,
            direct_children,
            (account,) if target_qualifies else active_children,
            tuple(conflicts),
            target_qualifies,
            hierarchy_conflict_children,
        )
        self._refresh_affected_account_queue(batch, routing)
        return routing

    def _refresh_affected_account_queue(
        self,
        batch: CaseBatch,
        routing: _ParentRouting,
    ) -> None:
        """Keep child references and child-specific queue IDs fresh before writes."""
        affected_accounts = json.dumps(
            [
                {
                    "id": _display(account.get("Id")),
                    "name": _display(account.get("Name")),
                    "certification_status": _display(
                        account.get("Cert_Certification_Status__c")
                    ),
                }
                for account in routing.target_accounts
                if _display(account.get("Id"))
            ],
            ensure_ascii=False,
            sort_keys=True,
        )
        for row in batch.rows:
            row["is_parent_account"] = "true" if routing.is_parent else "false"
            row["affected_accounts"] = affected_accounts
        if self._queue_store is None or self._review_rows is None:
            return
        self._queue_store.refresh(build_review_queue(self._review_rows, now=self.now))
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _parent_field_requests(
        self,
        batch: CaseBatch,
        submissions_by_id: dict[str, dict[str, Any]],
    ) -> list[tuple[str, str, str]]:
        """Return only Account fields and role lookups actually submitted."""
        requests: list[tuple[str, str, str]] = []
        for row in batch.rows:
            submissions = [
                submissions_by_id[source_id]
                for source_id in _json_string_list(row["source_submission_ids"])
            ]
            for _, source_field, account_field, label in ACCOUNT_PROPOSALS:
                requested = _latest_nonblank(submissions, source_field)
                if requested:
                    requests.append((account_field, label, requested))
            for role in ACCOUNT_ROLE_DEFINITIONS:
                submitted = _submitted_role_values(submissions, row, role)
                has_fresh_role_value = any(
                    _latest_nonblank(submissions, source_field)
                    for _, source_field in role.submitted_fields
                )
                if not has_fresh_role_value:
                    continue
                requested = row.get(f"{role.prefix}_salesforce_contact_id", "").strip()
                if not requested:
                    name = " ".join(
                        value
                        for value in (
                            submitted.get("first_name", ""),
                            submitted.get("last_name", ""),
                        )
                        if value
                    )
                    email = submitted.get("email", "")
                    requested = (
                        f"{name} <{email}>"
                        if name and email
                        else name or email or "new Contact"
                    )
                requests.append(
                    (
                        role.account_lookup,
                        f"{role.label} Account Role",
                        requested,
                    )
                )
        return requests

    def _defer_parent_batch(
        self,
        batch: CaseBatch,
        routing: _ParentRouting,
    ) -> bool:
        """Explain, acknowledge, audit, and defer one unsafe Parent batch."""
        parent = routing.submitted_account
        parent_label = _display(parent.get("Name")) or batch.rows[0].get(
            "account_name", ""
        )
        parent_display = f"{parent_label or '(unnamed)'} ({batch.account_id})"
        if routing.hierarchy_conflict_children:
            self._display_event(
                ParentAccountHierarchyConflict(
                    ValueFragment(parent_display),
                    tuple(
                        ParentAccountChildValue(
                            ValueFragment(_display(child.get("Id"))),
                            ValueFragment(_display(child.get("Name")) or "(unnamed)"),
                            ValueFragment(
                                _display(child.get("Cert_Certification_Status__c"))
                            ),
                        )
                        for child in routing.hierarchy_conflict_children
                    ),
                )
            )
            reason = (
                "Submitted Account and qualifying direct children create an unsafe "
                "hierarchy."
            )
        elif routing.conflicts:
            self._display_event(
                ParentAccountConflict(
                    ValueFragment(parent_display),
                    routing.conflicts,
                )
            )
            reason = "Active direct child Account values conflict."
        else:
            self._display_event(
                ParentAccountNoActiveChildren(
                    ValueFragment(parent_display),
                    tuple(
                        ParentAccountChildValue(
                            ValueFragment(_display(child.get("Id"))),
                            ValueFragment(_display(child.get("Name")) or "(unnamed)"),
                            ValueFragment(
                                _display(child.get("Cert_Certification_Status__c"))
                            ),
                        )
                        for child in routing.direct_children
                    ),
                )
            )
            reason = "Parent Account has no active direct children."
        try:
            self._acknowledge(
                AcknowledgementQuestion(
                    styled(
                        "This Case batch needs manual follow-up and will remain "
                        "open. Press Enter to acknowledge and continue: "
                    )
                )
            )
        except (KeyboardInterrupt, EOFError) as error:
            self._append_batch_event(
                batch,
                ActionStatus.INTERRUPTED,
                action="acknowledge deferred parent Account batch",
                error="Reviewer interrupted processing.",
            )
            raise _ParentPreflightInterrupted(
                "Profile Update review was interrupted during parent preflight."
            ) from error
        self._append_batch_event(
            batch,
            ActionStatus.DEFERRED_MANUAL,
            action="defer parent Account batch for manual follow-up",
            error=reason,
        )
        self._handoff_reasons.append(reason)
        self._case_pending = True
        return True

    def _show_case_context(
        self,
        batch: CaseBatch,
        submissions_by_id: dict[str, dict[str, Any]],
    ) -> None:
        account_name = next(
            (
                row.get("account_name", "").strip()
                for row in batch.rows
                if row.get("account_name", "").strip()
            ),
            batch.account_id,
        )
        self._display_event(ContextLine("Account", (ValueFragment(account_name),)))
        submitters: dict[str, tuple[list[str], str]] = {}
        for row in batch.rows:
            name = row.get("submitter_name", "").strip() or "(name unavailable)"
            email = row.get("submitter_email", "").strip() or "(email unavailable)"
            normalized = email.casefold() if email != "(email unavailable)" else ""
            key = normalized or f"missing:{name.casefold()}:{email}"
            names, shown_email = submitters.setdefault(key, ([], email))
            if name not in names:
                names.append(name)
        for names, email in submitters.values():
            self._display_event(
                ContextLine(
                    "Submitter",
                    styled(
                        ValueFragment(" / ".join(names), ValueOrigin.SUBMITTED),
                        " <",
                        ValueFragment(email, ValueOrigin.SUBMITTED),
                        ">",
                    ),
                )
            )
        self._display_event(
            Notice(
                styled("Include all submitters when preparing the participant email.")
            )
        )

        for submission in submissions_by_id.values():
            self._display_event(
                Notice(
                    styled(
                        "Profile Update ",
                        ValueFragment(
                            _display(submission.get("Name") or submission.get("Id")),
                            ValueOrigin.SUBMITTED,
                        ),
                        " (status: ",
                        ValueFragment(_display(submission.get("Status__c"))),
                        ")",
                    )
                )
            )
            comments = _display(submission.get("Comments__c"))
            notes = _display(submission.get("Other_Personnel_Notes__c"))
            if comments:
                self._display_event(
                    ContextLine(
                        "Comments",
                        (ValueFragment(comments, ValueOrigin.SUBMITTED),),
                    )
                )
            if notes:
                self._display_event(
                    ContextLine(
                        "Other Personnel notes",
                        (ValueFragment(notes, ValueOrigin.SUBMITTED),),
                    )
                )

        self._show_unique_row_context(
            batch.rows,
            "effective_date",
            "Effective date",
            origin=ValueOrigin.SUBMITTED,
        )
        self._show_unique_row_context(
            batch.rows,
            "key_answers",
            "Key Update answers",
            origin=ValueOrigin.SUBMITTED,
        )
        self._show_unique_row_context(
            batch.rows,
            "warnings",
            "Warnings",
            warning=True,
        )

    def _show_unique_row_context(
        self,
        rows: list[dict[str, str]],
        field_name: str,
        label: str,
        *,
        origin: ValueOrigin = ValueOrigin.NEUTRAL,
        warning: bool = False,
    ) -> None:
        values = dict.fromkeys(
            row.get(field_name, "").strip()
            for row in rows
            if row.get(field_name, "").strip()
        )
        for value in values:
            fragment = ValueFragment(value, origin)
            if warning:
                self._display_event(WarningNotice(styled(f"{label}: ", fragment)))
            else:
                self._display_event(ContextLine(label, (fragment,)))

    def _show_account_history(
        self,
        batch: CaseBatch,
        submissions: list[dict[str, Any]],
    ) -> None:
        account_id = batch.account_id
        blank_submissions = [
            submission
            for submission in submissions
            if _display(submission.get("CreatedDate"))
            and _display(submission.get("Type__c")) == "Key Data"
            and any(
                row.get("has_no_update_content") == "true"
                and _display(submission.get("Id"))
                in _json_string_list(row.get("source_submission_ids", "[]"))
                for row in batch.rows
            )
        ]
        timestamps = blank_submissions or submissions
        if blank_submissions:
            windows = {
                (
                    (
                        _required_datetime(_display(item.get("CreatedDate")))
                        - timedelta(hours=6)
                    )
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                    (
                        _required_datetime(_display(item.get("CreatedDate")))
                        + timedelta(hours=6)
                    )
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
                for item in timestamps
            }
            regular_dates = {
                _required_datetime(_display(item.get("CreatedDate")))
                .astimezone(CHICAGO)
                .date()
                for item in submissions
                if item not in blank_submissions and _display(item.get("CreatedDate"))
            }
            windows.update(
                (
                    datetime.combine(day, time.min, tzinfo=CHICAGO)
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                    (
                        datetime.combine(day, time.min, tzinfo=CHICAGO)
                        + timedelta(days=1)
                    )
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
                for day in regular_dates
            )
        else:
            days = {
                _required_datetime(_display(item.get("CreatedDate")))
                .astimezone(CHICAGO)
                .date()
                for item in timestamps
            }
            windows = {
                (
                    datetime.combine(day, time.min, tzinfo=CHICAGO)
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                    (
                        datetime.combine(day, time.min, tzinfo=CHICAGO)
                        + timedelta(days=1)
                    )
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
                for day in days
            }
        if not windows:
            return
        # Merge overlapping windows so a submission near midnight is covered
        # by timestamps, not by its local calendar date.
        parsed = sorted(
            (
                datetime.strptime(a, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
                datetime.strptime(b, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
            )
            for a, b in windows
        )
        merged: list[tuple[datetime, datetime]] = []
        for start_dt, end_dt in parsed:
            if merged and start_dt <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end_dt))
            else:
                merged.append((start_dt, end_dt))
        for start_dt, end_dt in merged:
            start = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            end = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            history = self.client.query_records(
                "AccountHistory",
                ACCOUNT_HISTORY_FIELDS,
                where=(
                    f"AccountId = '{escape_soql_string(account_id)}' "
                    f"AND CreatedDate >= {start} AND CreatedDate < {end}"
                ),
                order_by="CreatedDate ASC, Id ASC",
            )
            for item in history:
                self._display_event(
                    AccountHistory(
                        ValueFragment(_display(item.get("Field"))),
                        ValueFragment(_display(item.get("OldValue"))),
                        ValueFragment(_display(item.get("NewValue"))),
                        ValueFragment(_display(item.get("CreatedDate"))),
                        ValueFragment(
                            _display((item.get("CreatedBy") or {}).get("Name"))
                        ),
                    )
                )
        if blank_submissions:
            # Keep each history result attached to its own submission. A Case
            # batch can contain submissions with different evidence outcomes.
            response_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
            distinct_contacts: list[str] = []
            for submission in blank_submissions:
                source_id = _display(submission.get("Id"))
                submitted_at = _required_datetime(
                    _display(submission.get("CreatedDate"))
                )
                start = (
                    (submitted_at - timedelta(hours=6))
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ")
                )
                end = (
                    (submitted_at + timedelta(hours=6))
                    .astimezone(UTC)
                    .strftime("%Y-%m-%dT%H:%M:%SZ")
                )
                entries = self.client.query_records(
                    "AccountHistory",
                    ACCOUNT_HISTORY_FIELDS,
                    where=(
                        f"AccountId = '{escape_soql_string(account_id)}' AND CreatedDate >= {start} AND CreatedDate < {end}"
                    ),
                    order_by="CreatedDate ASC, Id ASC",
                )
                evidence_found = any(
                    _display((entry.get("CreatedBy") or {}).get("Name")).casefold()
                    == "susan thomas"
                    for entry in entries
                )
                choice = "acknowledge" if evidence_found else "clarify"
                self._display_event(
                    Notice(
                        styled(
                            f"Profile Update {source_id}: "
                            + (
                                "Account History contains a change by Susan Thomas within six hours; prepare an acknowledgment."
                                if evidence_found
                                else "no matching Account History change by Susan Thomas was found within six hours; request clarification."
                            )
                        )
                    )
                )
                detail = _display(submission.get("Comments__c")) or _display(
                    submission.get("Other_Personnel_Notes__c")
                )
                if detail:
                    self._display_event(
                        ContextLine(
                            f"Clarification text from Profile Update {source_id}",
                            styled(detail),
                        )
                    )
                email = _display(submission.get("Email__c")).strip()
                if email and email not in distinct_contacts:
                    distinct_contacts.append(email)
                response_groups.setdefault((email, choice), []).append(submission)
            self._display_event(
                ContextLine(
                    "Distinct submitters to contact",
                    styled(
                        ", ".join(distinct_contacts)
                        if distinct_contacts
                        else "(no email available)"
                    ),
                )
            )
            for (email, choice), grouped_submissions in response_groups.items():
                group_source_ids = {
                    _display(item.get("Id")) for item in grouped_submissions
                }
                proposal = ChangeProposal(
                    source_submission_ids=tuple(sorted(group_source_ids)),
                    case_id=batch.case_id,
                    account_id=account_id,
                    account_name=batch.rows[0].get("account_name", ""),
                    submitter_email=email,
                    target_object="Case",
                    target_record_id=batch.case_id,
                    field_name="blank_submission_response",
                    label="Blank submission response",
                    original_value="",
                    proposed_value=choice,
                    context=(
                        "Susan Thomas history match"
                        if choice == "acknowledge"
                        else "No history match"
                    ),
                )
                self._append_audit(
                    ActionResult(
                        proposal,
                        None,
                        ActionStatus.NOOP,
                        action="record blank submission response choice",
                    )
                )
                details = list(
                    dict.fromkeys(
                        _display(item.get("Comments__c"))
                        or _display(item.get("Other_Personnel_Notes__c"))
                        for item in grouped_submissions
                        if _display(item.get("Comments__c"))
                        or _display(item.get("Other_Personnel_Notes__c"))
                    )
                )
                body = (
                    "Thank you for your submission. We have reviewed the information provided."
                    if choice == "acknowledge"
                    else "Thank you for your submission. Could you please clarify the information noted below?\n\n"
                    + (
                        "\n".join(details)
                        if details
                        else "Please provide the missing update details."
                    )
                )
                if not email:
                    self._blank_pending_source_ids.update(group_source_ids)
                    self._handoff_reasons.append(
                        "Blank submission response is pending because no submitter email is available."
                    )
                    self._case_pending = True
                    continue
                self._display_event(
                    ResponseEmail(ValueFragment(email, ValueOrigin.SUBMITTED), body)
                )
                sent = self._prompt_yes_no(
                    styled(
                        "Was the response email to ",
                        ValueFragment(email),
                        " sent? [yes/no]: ",
                    )
                )
                result = ActionResult(
                    replace(proposal, submitter_email=email),
                    None,
                    ActionStatus.VERIFIED_MANUAL
                    if sent
                    else ActionStatus.DEFERRED_MANUAL,
                    action="confirm blank submission response email",
                )
                self._append_audit(result)
                if not sent:
                    self._handoff_reasons.append(
                        f"Blank submission response email to {email} is still pending."
                    )
                    self._case_pending = True
                    self._blank_pending_source_ids.update(group_source_ids)

    def _review_account_proposals(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        submissions: list[dict[str, Any]],
        *,
        target_account_id: str,
        target_account_name: str,
        parent_routed: bool,
    ) -> list[ActionResult]:
        results = []
        for csv_name, source_field, account_field, label in ACCOUNT_PROPOSALS:
            proposed = row.get(csv_name, "").strip()
            fresh_value = _latest_nonblank(submissions, source_field)
            if fresh_value:
                proposed = fresh_value
            elif parent_routed:
                # Parent routing intentionally leaves unsubmitted child fields alone.
                continue
            if not proposed:
                continue
            if _operator_only_account_field(account_field):
                try:
                    current = self.client.get_record(
                        "Account", target_account_id, ["Id", account_field]
                    ).get(account_field)
                except SalesforceError as error:
                    failed = ActionResult(
                        self._proposal(
                            batch,
                            row,
                            target_object="Account",
                            target_record_id=target_account_id,
                            field_name=account_field,
                            label=label,
                            proposed_value=proposed,
                        ),
                        None,
                        ActionStatus.FAILED,
                        action="refresh before operator handoff",
                        error=str(error),
                    )
                    self._append_audit(failed)
                    raise ProcessingError(str(error)) from error
                if _values_equal(current, proposed):
                    proposal = self._proposal(
                        batch,
                        row,
                        target_object="Account",
                        target_record_id=target_account_id,
                        field_name=account_field,
                        label=label,
                        proposed_value=proposed,
                        original_value=current,
                    )
                    result = ActionResult(
                        proposal, None, ActionStatus.NOOP, action="already current"
                    )
                    self._append_audit(result)
                    results.append(result)
                    continue
                handoff_reason = f"{label} change requires operator review."
                future_date = _future_effective_date(
                    row, self.now.astimezone(CHICAGO).date()
                )
                is_name_or_address = account_field in {
                    "Name",
                    "BillingStreet",
                    "BillingCity",
                    "BillingState",
                    "BillingPostalCode",
                    "BillingCountry",
                }
                is_future_name_or_address = (
                    future_date is not None and is_name_or_address
                )
                if is_future_name_or_address:
                    self._confirm_future_change_task(batch, (future_date,))
                if is_future_name_or_address:
                    handoff_reason += (
                        f" Do not apply before effective date {future_date}."
                    )
                if is_name_or_address and account_field == "Name":
                    reminder = self._record_temporary_notation(
                        batch,
                        key="fka",
                        notation="f.k.a.",
                        confirm_used=is_future_name_or_address,
                        cleanup=(
                            "Remove f.k.a. after the first subsequent Audit Review "
                            "changes from In Progress to Completed."
                        ),
                    )
                    if reminder:
                        handoff_reason += f" {reminder}"
                elif is_name_or_address and account_field.startswith("Billing"):
                    reminder = self._record_temporary_notation(
                        batch,
                        key="pending_address",
                        notation="(pending address change)",
                        confirm_used=is_future_name_or_address,
                        cleanup=(
                            "Remove (pending address change) shortly after the "
                            "scheduled auditor visit; no Audit completion-status "
                            "check is required."
                        ),
                    )
                    if reminder:
                        handoff_reason += f" {reminder}"
                if _is_combined_move_review(row):
                    handoff_reason += (
                        " This facility move is combined with a company-name or "
                        "Certification/Principal Contact change and needs closer review."
                    )
                self._record_handoff(
                    batch,
                    handoff_reason,
                    target_object="Account",
                    target_record_id=target_account_id,
                    field_name=account_field,
                    proposed_value=proposed,
                    keep_case_pending=(
                        not is_future_name_or_address or _is_combined_move_review(row)
                    ),
                    update_queue=not is_future_name_or_address,
                )
                continue
            proposal = self._proposal(
                batch,
                row,
                target_object="Account",
                target_record_id=target_account_id,
                field_name=account_field,
                label=(
                    f"{label} — {target_account_name or target_account_id}"
                    if parent_routed
                    else label
                ),
                proposed_value=proposed,
            )
            results.append(self._review_proposal(proposal))
        return results

    def _confirm_future_change_task(
        self, batch: CaseBatch, effective_dates: tuple[str, ...]
    ) -> None:
        """Pause a future Account change until its linked Notion task exists."""
        if self._batch_outcomes(batch).get("future_change_task") == "created":
            return
        case_label = batch.case_number or batch.case_id
        choice = self._ask_choice(
            ChoiceQuestion(
                styled(
                    "Create a Notion task linked to Case ",
                    ValueFragment(case_label),
                    " for the future company or facility change effective ",
                    ValueFragment(", ".join(effective_dates)),
                    ". Confirm once the task exists. Has it been created? ",
                ),
                (
                    ReviewChoice("yes", "yes, the Notion task exists"),
                    ReviewChoice("no", "no, create it later"),
                ),
                styled("Choose yes only after the Case-linked Notion task exists."),
            )
        )
        if choice != "yes":
            self._record_batch_outcome(batch, "future_change_task", "pending")
            raise ProcessingInterrupted(
                "The Case-linked Notion task is not confirmed; this review is "
                "pending and can be retried after the task is created."
            )
        self._record_batch_outcome(batch, "future_change_task", "created")

    def _record_temporary_notation(
        self,
        batch: CaseBatch,
        *,
        key: str,
        notation: str,
        confirm_used: bool,
        cleanup: str,
    ) -> str:
        """Persist notation use, asking only when a future change may use it."""
        outcome_key = f"notation:{key}"
        outcome = self._batch_outcomes(batch).get(outcome_key)
        if outcome is None:
            if confirm_used:
                prompt = styled(
                    "Did you add f.k.a. to the Salesforce Case for this company-name change? "
                    if notation == "f.k.a."
                    else "Was the temporary notation ",
                    *(() if notation == "f.k.a." else (ValueFragment(notation),)),
                    *(
                        ()
                        if notation == "f.k.a."
                        else (" used in Salesforce for this Case? ",)
                    ),
                )
                used = self._ask_choice(
                    ChoiceQuestion(
                        prompt,
                        (
                            ReviewChoice("yes", "yes"),
                            ReviewChoice("no", "no"),
                        ),
                        styled("Answer yes or no."),
                    )
                )
                outcome = "used" if used == "yes" else "not_used"
            else:
                # Temporary notations apply only while a future change is pending.
                # Save an explicit state without consuming an unrelated UI answer.
                outcome = "not_used"
            self._record_batch_outcome(batch, outcome_key, outcome)
        if outcome != "used" or key in self._notation_cleanup_reminders:
            return ""
        self._notation_cleanup_reminders.add(key)
        self._display_event(WarningNotice(styled(cleanup)))
        return cleanup

    def _block_future_change_queue(self, batch: CaseBatch) -> None:
        """Mark scheduled operator changes as handed off after the plan is sent."""
        if self._queue_store is None:
            return
        today = self.now.astimezone(CHICAGO).date()
        future_dates = set(_future_effective_dates(batch, today))
        future_source_ids = {
            source_id
            for row in batch.rows
            if row.get("effective_date", "").strip() in future_dates
            for source_id in _json_string_list(row["source_submission_ids"])
        }
        account_fields = {
            "Name",
            "BillingStreet",
            "BillingCity",
            "BillingState",
            "BillingPostalCode",
            "BillingCountry",
        }
        item_ids = [
            change.id
            for change in iter_changes(self._queue_store.manifest)
            if change.phase is QueuePhase.ACCOUNT
            and change.salesforce.object_name == "Account"
            and change.field in account_fields
            and change.status is QueueStatus.PENDING
            and future_source_ids.intersection(change.source_submission_ids)
        ]
        for item_id in item_ids:
            self._queue_store.transition(
                item_id,
                QueueStatus.BLOCKED,
                outcome="future change plan sent; operator follow-up remains",
            )
        if item_ids:
            self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _capture_role_contact_snapshots(
        self,
        target_accounts: tuple[dict[str, Any], ...],
    ) -> dict[tuple[str, str], _RoleContactSnapshot]:
        """Copy every target Account's role Contacts before the first write."""
        snapshots: dict[tuple[str, str], _RoleContactSnapshot] = {}
        contacts_by_id: dict[str, dict[str, Any]] = {}
        for account in target_accounts:
            account_id = _required_record_text(account, "Id", "Affected Account ID")
            for role in ACCOUNT_ROLE_DEFINITIONS:
                contact_id = _display(account.get(role.account_lookup))
                contact = None
                if contact_id:
                    if contact_id not in contacts_by_id:
                        contacts_by_id[contact_id] = dict(
                            self.client.get_record(
                                "Contact",
                                contact_id,
                                CONTACT_REVIEW_FIELDS,
                            )
                        )
                    contact = dict(contacts_by_id[contact_id])
                snapshots[(account_id, role.prefix)] = _RoleContactSnapshot(
                    contact_id,
                    contact,
                )
        return snapshots

    def _build_role_response(
        self,
        row: dict[str, str],
        role_label: str,
        final_contact: dict[str, Any] | None,
        original_contact: dict[str, Any] | None,
        *,
        changed: bool,
    ) -> _RoleResponse:
        current = _contact_summary(final_contact)
        previous = _contact_summary(original_contact)
        return _RoleResponse(
            account_name=row.get("account_name", ""),
            submitter_email=row.get("submitter_email", ""),
            label=f"{role_label} Contact",
            contact_details=current,
            previous_details=(previous if changed and previous != current else ""),
            changed=changed,
        )

    def _recover_duplicate_contact(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        proposal: ChangeProposal,
        resolution: ContactResolution,
        error: SalesforceError,
        *,
        append_audit: bool = True,
    ) -> ActionResult:
        """Recover a Contact create that Salesforce's duplicate rule blocked."""
        if append_audit:
            self._append_audit(
                ActionResult(
                    proposal,
                    ReviewDecision.APPLY_AUTOMATICALLY,
                    ActionStatus.FAILED,
                    action="Salesforce duplicate rule blocked Contact create",
                    error=str(error),
                    error_code=error.error_code or "",
                    salesforce_message=error.salesforce_message or "",
                )
            )
        self._display_event(
            WarningNotice(
                styled(
                    "Salesforce blocked this Contact create as a possible duplicate."
                )
            )
        )
        while True:
            choice = self._ask_choice(
                ChoiceQuestion(
                    styled(
                        "Duplicate recovery [1/create manually, "
                        "2/update an existing Contact manually, "
                        "3/use a Contact with another email, "
                        "4/ignore this entry]: "
                    ),
                    (
                        ReviewChoice("create_manually", "create manually", ("1",)),
                        ReviewChoice(
                            "update_manually",
                            "update an existing Contact manually",
                            ("2",),
                        ),
                        ReviewChoice(
                            "alternate_email",
                            "use a Contact with another email",
                            ("3",),
                        ),
                        ReviewChoice("ignore", "ignore this entry", ("4",)),
                    ),
                    styled("Choose 1, 2, 3, or 4."),
                    pre_prompt_events=self._duplicate_recovery_context(proposal, error),
                )
            )
            if choice == "ignore":
                resolution.reason = (
                    "The operator ignored a Salesforce duplicate-rule failure."
                )
                ignored_proposal = ChangeProposal(
                    **{
                        **proposal.__dict__,
                        "reason": resolution.reason,
                    }
                )
                ignored = ActionResult(
                    ignored_proposal,
                    ReviewDecision.WILL_NOT_BE_MADE,
                    ActionStatus.REJECTED,
                    action="ignore duplicate Contact entry",
                    error=str(error),
                    error_code=error.error_code or "",
                    salesforce_message=error.salesforce_message or "",
                )
                if append_audit:
                    self._append_audit(ignored)
                return ignored

            if choice == "alternate_email":
                alternate = self._ask_free_text(
                    FreeTextQuestion(
                        styled("Enter the existing Contact's other email: ")
                    )
                )
                normalized, _, warnings = normalize_email(alternate)
                if warnings or not normalized:
                    self._display_event(
                        ValidationFeedback(styled("Enter a valid email address."))
                    )
                    continue
                contact = self._select_contact_by_email(normalized)
                action = "use alternate-email Contact after duplicate failure"
            else:
                instruction = (
                    "Create the Contact manually"
                    if choice == "create_manually"
                    else "Update an existing Contact manually"
                )
                self._acknowledge(
                    AcknowledgementQuestion(
                        styled(
                            instruction,
                            ", then press Enter to verify by email: ",
                        )
                    )
                )
                contact = self._select_contact_by_email(resolution.normalized_email)
                action = (
                    "verify manual Contact creation after duplicate failure"
                    if choice == "create_manually"
                    else "verify manual Contact update after duplicate failure"
                )
            if contact is None:
                self._display_event(
                    ValidationFeedback(
                        styled(
                            "No Contact was found with that email; choose a recovery "
                            "option again."
                        )
                    )
                )
                continue
            contact_id = _display(contact.get("Id"))
            resolution.selected_contact = contact
            resolution.reason = "The operator completed duplicate-create recovery."
            verified_proposal = ChangeProposal(
                **{
                    **proposal.__dict__,
                    "target_record_id": contact_id,
                    "selected_contact": contact_snapshot(contact),
                    "reason": resolution.reason,
                }
            )
            result = ActionResult(
                verified_proposal,
                ReviewDecision.MAKE_MANUALLY,
                ActionStatus.VERIFIED_MANUAL,
                action=action,
            )
            if append_audit:
                self._append_audit(result)
            return result

    def _duplicate_recovery_context(
        self, proposal: ChangeProposal, error: SalesforceError
    ) -> tuple[ReviewEvent, ...]:
        """Build the submitted values and Salesforce error shown before recovery."""
        proposed = proposal.proposed_value
        if not isinstance(proposed, dict):
            raise ProcessingError(
                "Duplicate Contact recovery requires a field payload."
            )
        contact_name = (
            " ".join(
                value
                for value in (
                    _display(proposed.get("FirstName")),
                    _display(proposed.get("LastName")),
                )
                if value
            )
            or "(unnamed)"
        )
        rows = tuple(
            MappingComparisonRow(
                CONTACT_FIELD_LABELS[field_name],
                ValueFragment(""),
                ValueFragment(_display(proposed[field_name]), ValueOrigin.SUBMITTED),
            )
            for field_name in ("FirstName", "LastName", "Title", "Email", "Phone")
            if field_name in proposed
        )
        return (
            Heading(styled("Duplicate Contact recovery context"), "-" * 72),
            ContextLine(
                "Contact name",
                styled(ValueFragment(contact_name, ValueOrigin.SUBMITTED)),
            ),
            MappingComparison("Proposed Contact fields", rows, is_new=True),
            ContextLine("Case number", styled(ValueFragment(proposal.case_number))),
            ContextLine("Account", styled(ValueFragment(proposal.account_name))),
            ContextLine(
                "Salesforce error code",
                styled(ValueFragment(error.error_code or "(not provided)")),
            ),
            ContextLine(
                "Salesforce error message",
                styled(ValueFragment(error.salesforce_message or str(error))),
            ),
        )

    def _select_contact_by_email(self, email: str) -> dict[str, Any] | None:
        contacts = self.client.query_records(
            "Contact",
            CONTACT_REVIEW_FIELDS,
            where=f"Email = '{escape_soql_string(email)}'",
            order_by="Id ASC",
        )
        if not contacts:
            return None
        if len(contacts) == 1:
            return dict(contacts[0])
        for index, contact in enumerate(contacts, start=1):
            self._show_contact_details(f"Candidate {index}", contact)
        answer = self._ask_choice(
            ChoiceQuestion(
                styled(f"Select Contact [1-{len(contacts)}]: "),
                tuple(
                    ReviewChoice(str(index), f"Candidate {index}")
                    for index in range(1, len(contacts) + 1)
                ),
                styled("Choose one candidate number."),
            )
        )
        return dict(contacts[int(answer) - 1])

    def _proposal(
        self,
        batch: CaseBatch,
        row: dict[str, str],
        *,
        target_object: str,
        target_record_id: str,
        field_name: str,
        label: str,
        proposed_value: Any,
        original_value: Any | None = None,
        resolution: ContactResolution | None = None,
    ) -> ChangeProposal:
        return ChangeProposal(
            source_submission_ids=tuple(
                _json_string_list(row["source_submission_ids"])
            ),
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=row.get("account_name", ""),
            submitter_email=row.get("submitter_email", ""),
            target_object=target_object,
            target_record_id=target_record_id,
            field_name=field_name,
            label=label,
            original_value=original_value,
            proposed_value=proposed_value,
            context=_proposal_context(row),
            warnings="\n".join(
                value
                for value in (
                    row.get("warnings", ""),
                    ("\n".join(resolution.warnings) if resolution is not None else ""),
                )
                if value
            ),
            classification=(
                resolution.classification.value if resolution is not None else ""
            ),
            comparison_key=(
                resolution.comparison_key if resolution is not None else ""
            ),
            candidates=(
                tuple(contact_snapshot(item) for item in resolution.candidates)
                if resolution is not None
                else ()
            ),
            selected_contact=(
                contact_snapshot(resolution.selected_contact)
                if resolution is not None and resolution.selected_contact is not None
                else None
            ),
            reason=resolution.reason if resolution is not None else "",
            confidence=resolution.confidence if resolution is not None else "",
        )

    def _review_proposal(
        self,
        proposal: ChangeProposal,
        *,
        original_display: str | None = None,
        proposed_display: str | None = None,
    ) -> ActionResult:
        """Refresh and present a proposal before asking for a decision."""
        try:
            fresh = self.client.get_record(
                proposal.target_object,
                proposal.target_record_id,
                ["Id", proposal.field_name],
            )
        except SalesforceError as error:
            failed = ActionResult(
                proposal,
                None,
                ActionStatus.FAILED,
                action="fetch current value",
                error=str(error),
            )
            self._append_audit(failed)
            raise ProcessingError(str(error)) from error
        proposal = ChangeProposal(
            **{
                **proposal.__dict__,
                "original_value": fresh.get(proposal.field_name),
            }
        )
        if _values_equal(proposal.original_value, proposal.proposed_value):
            result = ActionResult(
                proposal,
                None,
                ActionStatus.NOOP,
                action="already current",
            )
            self._append_audit(result)
            self._display_event(
                Notice(
                    styled(
                        ValueFragment(proposal.label),
                        ": already current; no change needed.",
                    )
                )
            )
            return result

        self._show_proposal(
            proposal,
            original_display=original_display,
            proposed_display=proposed_display,
        )
        decision = self._review_decision(proposal)
        return self._execute_proposal(proposal, decision)

    def _review_decision(
        self,
        proposal: ChangeProposal,
        *,
        automatic_allowed: bool = True,
        action: str = "review",
    ) -> ReviewDecision:
        """Ask for one validated reviewer decision and audit interruptions."""
        self._transition_proposal(proposal, QueueStatus.IN_PROGRESS)
        try:
            return self._prompt_decision(automatic_allowed=automatic_allowed)
        except (KeyboardInterrupt, EOFError) as error:
            interrupted = ActionResult(
                proposal,
                None,
                ActionStatus.INTERRUPTED,
                action=action,
                error="Reviewer interrupted processing.",
            )
            self._append_audit(interrupted)
            raise ProcessingInterrupted(
                "Profile Update review was interrupted."
            ) from error

    def _execute_proposal(
        self,
        proposal: ChangeProposal,
        decision: ReviewDecision,
    ) -> ActionResult:
        """Execute an already-made decision and persist its audit result."""
        if decision is ReviewDecision.WILL_NOT_BE_MADE:
            result = ActionResult(
                proposal,
                decision,
                ActionStatus.REJECTED,
                action="no Salesforce write",
            )
            self._append_audit(result)
            return result
        if decision is ReviewDecision.MAKE_MANUALLY:
            try:
                self._acknowledge(
                    AcknowledgementQuestion(
                        styled(
                            "Make the change in Salesforce, then press Enter to verify it: "
                        )
                    )
                )
                verified = self.client.get_record(
                    proposal.target_object,
                    proposal.target_record_id,
                    ["Id", proposal.field_name],
                )
            except (KeyboardInterrupt, EOFError) as error:
                interrupted = ActionResult(
                    proposal,
                    decision,
                    ActionStatus.INTERRUPTED,
                    action="manual verification",
                    error="Reviewer interrupted processing.",
                )
                self._append_audit(interrupted)
                raise ProcessingInterrupted(
                    "Profile Update review was interrupted."
                ) from error
            except SalesforceError as error:
                failed = ActionResult(
                    proposal,
                    decision,
                    ActionStatus.FAILED,
                    action="manual verification",
                    error=str(error),
                )
                self._append_audit(failed)
                raise ProcessingError(str(error)) from error
            if not _values_equal(
                verified.get(proposal.field_name), proposal.proposed_value
            ):
                error = (
                    f"Salesforce {proposal.label} does not match the proposed value."
                )
                failed = ActionResult(
                    proposal,
                    decision,
                    ActionStatus.FAILED,
                    action="manual verification",
                    error=error,
                )
                self._append_audit(failed)
                raise ProcessingError(error)
            result = ActionResult(
                proposal,
                decision,
                ActionStatus.VERIFIED_MANUAL,
                action="manual verification",
            )
            self._append_audit(result)
            return result

        try:
            fresh = self.client.get_record(
                proposal.target_object,
                proposal.target_record_id,
                ["Id", proposal.field_name],
            )
            fresh_value = fresh.get(proposal.field_name)
            if not _values_equal(fresh_value, proposal.original_value):
                error = (
                    f"{proposal.label} changed in Salesforce after the preview; "
                    "the proposed update was not applied."
                )
                failed = ActionResult(
                    proposal,
                    decision,
                    ActionStatus.FAILED,
                    action="final Salesforce check",
                    error=error,
                    final_value=fresh_value,
                )
                self._append_audit(failed)
                raise ProcessingError(error)
            self._update_record(
                proposal.target_object,
                proposal.target_record_id,
                {proposal.field_name: proposal.proposed_value},
            )
        except SalesforceError as error:
            failed = ActionResult(
                proposal,
                decision,
                ActionStatus.FAILED,
                action="update Salesforce",
                error=str(error),
            )
            self._append_audit(failed)
            raise ProcessingError(str(error)) from error
        result = ActionResult(
            proposal,
            decision,
            ActionStatus.APPLIED,
            action="update Salesforce",
        )
        self._append_audit(result)
        return result

    def _show_proposal(
        self,
        proposal: ChangeProposal,
        *,
        original_display: str | None = None,
        proposed_display: str | None = None,
    ) -> None:
        current = (
            original_display
            if original_display is not None
            else _display(proposal.original_value)
        )
        proposed = (
            proposed_display
            if proposed_display is not None
            else _display(proposal.proposed_value)
        )
        if (
            original_display is None
            and proposed_display is None
            and isinstance(proposal.original_value, dict)
            and isinstance(proposal.proposed_value, dict)
        ):
            self._show_mapping_proposal(proposal)
            portal_preview = self._portal_user_preview(proposal)
            if portal_preview:
                self._display_event(
                    ContextLine("Portal User access", styled(portal_preview))
                )
            return
        self._display_event(
            ScalarComparison(
                proposal.label,
                ValueFragment(current),
                ValueFragment(proposed, ValueOrigin.SUBMITTED),
            )
        )
        portal_preview = self._portal_user_preview(proposal)
        if portal_preview:
            self._display_event(
                ContextLine("Portal User access", styled(portal_preview))
            )

    def _portal_user_preview(self, proposal: ChangeProposal) -> str:
        """Describe the expected Portal User outcome alongside a write preview."""
        if proposal.target_object == "Contact":
            contact_id = proposal.target_record_id
        elif proposal.target_object == "Account" and proposal.field_name in {
            role.account_lookup for role in ACCOUNT_ROLE_DEFINITIONS
        }:
            contact_id = _display(proposal.proposed_value)
        else:
            return ""
        if not contact_id or contact_id == "(new)":
            return "Deferred until the Contact is created and linked to a role."
        if self.participant_user_provisioning is None:
            return "No Portal User provisioning service is configured in this run."
        if not isinstance(
            self.participant_user_provisioning, ParticipantUserProvisioningService
        ):
            return "Portal access is checked after approved role links finish."
        try:
            users = self.client.query_records(
                "User",
                ["Id", "IsActive", "ContactId"],
                where=(
                    f"ContactId = '{escape_soql_string(contact_id)}' "
                    "AND IsActive = TRUE"
                ),
            )
        except SalesforceError:
            return "Outcome requires operator follow-up if provisioning fails."
        if users:
            return "Reuse the existing active Portal User."
        if proposal.target_object == "Contact":
            return "Defer until the approved role links are complete."
        if proposal.target_object == "Account":
            try:
                account = self.client.get_record(
                    "Account",
                    proposal.target_record_id,
                    ["Id", "Cert_Certification_Status__c"],
                )
            except SalesforceError:
                return "Outcome will be checked after the role link is refreshed."
            if account.get("Cert_Certification_Status__c") == "Initials":
                return "Defer Portal access until the Account is certified."
            if account.get("Cert_Certification_Status__c") == "Certified":
                return "Create a Portal User after the approved role link."
        return "Defer until the role is eligible on a Certified Account."

    def _show_mapping_proposal(self, proposal: ChangeProposal) -> None:
        """Show dictionary-backed changes as readable field comparisons."""
        current = proposal.original_value
        proposed = proposal.proposed_value
        is_new = not proposal.target_record_id or proposal.target_record_id == "(new)"
        rows = []
        for field_name, proposed_value in proposed.items():
            label = CONTACT_FIELD_LABELS.get(field_name, field_name)
            rows.append(
                MappingComparisonRow(
                    label,
                    ValueFragment(_display(current.get(field_name))),
                    ValueFragment(_display(proposed_value), ValueOrigin.SUBMITTED),
                )
            )
        self._display_event(MappingComparison(proposal.label, tuple(rows), is_new))

    def _show_contact_details(
        self,
        heading: str,
        contact: dict[str, Any],
    ) -> None:
        name = " ".join(
            value
            for value in (
                _display(contact.get("FirstName")),
                _display(contact.get("LastName")),
            )
            if value
        )
        self._display_event(
            ContactCard(
                heading,
                ValueFragment(name),
                ValueFragment(_display(contact.get("Title"))),
                ValueFragment(_display(contact.get("Email"))),
                ValueFragment(_display(contact.get("Phone"))),
            )
        )

    def _prompt_decision(self, *, automatic_allowed: bool = True) -> ReviewDecision:
        choices = (
            (
                ReviewChoice(
                    ReviewDecision.APPLY_AUTOMATICALLY.value,
                    ReviewDecision.APPLY_AUTOMATICALLY.value,
                    ("a",),
                ),
            )
            if automatic_allowed
            else ()
        )
        choices += (
            ReviewChoice(
                ReviewDecision.MAKE_MANUALLY.value,
                ReviewDecision.MAKE_MANUALLY.value,
                ("m",),
            ),
            ReviewChoice(
                ReviewDecision.WILL_NOT_BE_MADE.value,
                ReviewDecision.WILL_NOT_BE_MADE.value,
                ("n",),
            ),
        )
        answer = self._ask_choice(
            ChoiceQuestion(
                styled(
                    "Decision [A/apply automatically / M/make manually / "
                    "N/will not be made]: "
                ),
                choices,
                styled(
                    "Enter A, M, or N, or one of the three complete decision phrases."
                    if automatic_allowed
                    else "This incomplete Contact cannot be created automatically; "
                    "choose make manually or will not be made."
                ),
            )
        )
        try:
            return ReviewDecision(answer)
        except ValueError as error:
            raise UnsupportedReviewInteractionError(
                f"Unknown review decision answer {answer!r}."
            ) from error

    def _prompt_yes_no(self, prompt: StyledText, *, default_yes: bool = False) -> bool:
        answer = self._ask_choice(
            ChoiceQuestion(
                prompt,
                (
                    ReviewChoice("yes", "yes"),
                    ReviewChoice("no", "no"),
                ),
                styled("Enter yes or no."),
                default_key="yes" if default_yes else None,
            )
        )
        return answer == "yes"

    def _update_status_with_audit(
        self,
        batch: CaseBatch,
        record_id: str,
        object_name: str,
        field_name: str,
        status: str,
        *,
        action: str = "finalize batch",
    ) -> None:
        proposal = ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object=object_name,
            target_record_id=record_id,
            field_name=field_name,
            label=f"{object_name} {field_name}",
            original_value="",
            proposed_value=status,
        )
        try:
            self._update_record(object_name, record_id, {field_name: status})
        except SalesforceError as error:
            result = ActionResult(
                proposal,
                None,
                ActionStatus.FAILED,
                action=action,
                error=str(error),
            )
            self._append_audit(result)
            raise ProcessingError(str(error)) from error
        result = ActionResult(
            proposal,
            None,
            ActionStatus.APPLIED,
            action=action,
        )
        self._append_audit(result)

    def _keep_case_pending(self, batch: CaseBatch) -> None:
        proposal = ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object="Case",
            target_record_id=batch.case_id,
            field_name="Status",
            label="Case Status",
            original_value="",
            proposed_value=CaseStatus.PENDING,
        )
        try:
            self._update_record("Case", batch.case_id, {"Status": CaseStatus.PENDING})
        except SalesforceError as error:
            self._append_audit(
                ActionResult(
                    proposal,
                    None,
                    ActionStatus.FAILED,
                    action="keep interrupted batch pending",
                    error=str(error),
                )
            )
        else:
            self._append_audit(
                ActionResult(
                    proposal,
                    None,
                    ActionStatus.APPLIED,
                    action="keep interrupted batch pending",
                )
            )

    def _append_batch_event(
        self,
        batch: CaseBatch,
        status: ActionStatus,
        *,
        action: str,
        error: str,
    ) -> None:
        proposal = ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object="CaseBatch",
            target_record_id=batch.case_id,
            field_name="workflow",
            label="Case batch workflow",
            original_value="",
            proposed_value="complete",
        )
        self._append_audit(
            ActionResult(
                proposal,
                None,
                status,
                action=action,
                error=error,
            )
        )

    def _record_handoff(
        self,
        batch: CaseBatch,
        reason: str,
        *,
        target_object: str,
        target_record_id: str,
        field_name: str = "",
        proposed_value: Any = "",
        keep_case_pending: bool = True,
        update_queue: bool = True,
    ) -> None:
        """Record an operator handoff without stopping unrelated Case work."""
        self._handoff_reasons.append(reason)
        self._case_pending = self._case_pending or keep_case_pending
        self._display_event(WarningNotice(styled(reason)))
        proposal = ChangeProposal(
            source_submission_ids=batch.source_submission_ids,
            case_id=batch.case_id,
            case_number=batch.case_number,
            account_id=batch.account_id,
            account_name=batch.rows[0].get("account_name", ""),
            submitter_email="",
            target_object=target_object,
            target_record_id=target_record_id,
            field_name=field_name or "operator_handoff",
            label="Operator handoff",
            original_value="",
            proposed_value=proposed_value,
            reason=reason,
            context="\n".join(
                f"Effective date: {value}" for value in _batch_effective_dates(batch)
            ),
        )
        self._append_audit(
            ActionResult(
                proposal,
                None,
                ActionStatus.HANDED_OFF,
                action="route decision to operator",
                error=reason,
            ),
            update_queue=update_queue,
        )

    def _append_audit(self, result: ActionResult, *, update_queue: bool = True) -> None:
        if self._audit is None:
            raise RuntimeError("Audit writer is unavailable.")
        self._audit.append(result)
        if not update_queue:
            return
        if result.status in {
            ActionStatus.APPLIED,
            ActionStatus.VERIFIED_MANUAL,
            ActionStatus.REJECTED,
            ActionStatus.NOOP,
        }:
            status = QueueStatus.COMPLETED
        elif result.status is ActionStatus.STOPPED_EARLY:
            status = QueueStatus.STOPPED_EARLY
        elif result.status in {ActionStatus.FAILED, ActionStatus.INTERRUPTED}:
            status = QueueStatus.FAILED
        elif result.status is ActionStatus.DEFERRED_MANUAL:
            status = QueueStatus.BLOCKED
        elif result.status is ActionStatus.HANDED_OFF:
            status = QueueStatus.BLOCKED
        else:
            return
        if (
            result.status is ActionStatus.DEFERRED_MANUAL
            and result.proposal.target_object == "CaseBatch"
        ):
            self._block_queue_batch(result.proposal, outcome=result.status.value)
            return
        transitioned = self._transition_proposal(
            result.proposal,
            status,
            outcome=result.status.value,
        )
        if not transitioned and result.status in {
            ActionStatus.STOPPED_EARLY,
            ActionStatus.FAILED,
            ActionStatus.INTERRUPTED,
            ActionStatus.DEFERRED_MANUAL,
            ActionStatus.HANDED_OFF,
        }:
            self._transition_default(status, outcome=result.status.value)

    def _block_queue_batch(
        self,
        proposal: ChangeProposal,
        *,
        outcome: str,
    ) -> None:
        """Map a manual-follow-up audit event to an explicit blocked batch."""
        if self._queue_store is None:
            return
        source_ids = set(proposal.source_submission_ids)
        batch = next(
            (
                queued
                for queued in self._queue_store.manifest.batches
                if queued.case.record_id == proposal.case_id
                and {
                    source_id
                    for row in queued.rows
                    for source_id in row.source_submission_ids
                }
                == source_ids
            ),
            None,
        )
        if batch is None:
            return
        self._queue_store.block_batch(
            batch.id,
            QueueBlocker(
                "parent_account_manual_follow_up",
                "Parent Account routing requires manual follow-up.",
            ),
            outcome=outcome,
        )
        self._active_change_id = None
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _transition_default(
        self, status: QueueStatus, *, outcome: str | None = None
    ) -> None:
        if self._queue_store is None:
            return
        item_id = (
            self._active_change_id or self._queue_store.manifest.default_next_item_id
        )
        if item_id is None:
            return
        self._queue_store.transition(item_id, status, outcome=outcome)
        self._active_change_id = None
        self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))

    def _transition_proposal(
        self,
        proposal: ChangeProposal,
        status: QueueStatus,
        *,
        outcome: str | None = None,
    ) -> bool:
        """Map an executed proposal back to one or more discovered changes."""
        if self._queue_store is None:
            return False
        changes = list(iter_changes(self._queue_store.manifest))
        target_contexts = [proposal.target_record_id]
        if proposal.target_object == "Contact" and proposal.comparison_key:
            target_contexts.append(f"email:{proposal.comparison_key}")
        exact_ids = {
            stable_queue_id(
                "proposed_change",
                object_name=proposal.target_object,
                source_submission_ids=proposal.source_submission_ids,
                target_context=target_context,
                field=proposal.field_name,
            )
            for target_context in target_contexts
        }
        item_ids = [change.id for change in changes if change.id in exact_ids]
        if proposal.target_object == "Contact" and not item_ids:
            source_ids = set(proposal.source_submission_ids)
            field_candidates = {
                change.id
                for change in changes
                if change.phase is QueuePhase.CONTACT
                and change.field == proposal.field_name
                and set(change.source_submission_ids) == source_ids
            }
            if len(field_candidates) == 1:
                item_ids.extend(field_candidates)
        item_ids = list(dict.fromkeys(item_ids))
        for item_id in item_ids:
            existing = next(
                (change for change in changes if change.id == item_id), None
            )
            durable_contact_decision = (
                existing.outcome
                if existing is not None
                and existing.outcome
                and existing.outcome.startswith("contact_field_decision:")
                else outcome
            )
            self._queue_store.transition(
                item_id, status, outcome=durable_contact_decision
            )
        if item_ids:
            self._active_change_id = (
                item_ids[0] if status is QueueStatus.IN_PROGRESS else None
            )
            self._display_event(ReviewQueueSnapshot(self._queue_store.manifest))
        return bool(item_ids)


def format_response_emails(
    results: list[ActionResult],
    role_responses: list[_RoleResponse] | None = None,
    request_responses: list[tuple[str, str, str, str]] | None = None,
) -> dict[str, str]:
    """Return one response paragraph per submitter email."""
    grouped: dict[str, list[ChangeProposal]] = {}
    for result in results:
        if result.status not in {
            ActionStatus.APPLIED,
            ActionStatus.VERIFIED_MANUAL,
        }:
            continue
        proposal = result.proposal
        email = proposal.submitter_email.strip()
        if not email:
            continue
        grouped.setdefault(email, []).append(proposal)

    roles_by_email: dict[str, list[_RoleResponse]] = {}
    for response in role_responses or []:
        email = response.submitter_email.strip()
        if not email:
            continue
        roles_by_email.setdefault(email, []).append(response)

    requests_by_email: dict[str, list[tuple[str, str, str]]] = {}
    for email, label, outcome, result in request_responses or []:
        if email.strip():
            requests_by_email.setdefault(email.strip(), []).append(
                (label, outcome, result)
            )

    emails: dict[str, str] = {}
    ordered_emails = dict.fromkeys([*grouped, *roles_by_email, *requests_by_email])
    for email in ordered_emails:
        proposals = grouped.get(email, [])
        roles = roles_by_email.get(email, [])
        requests = requests_by_email.get(email, [])
        account_name = next(
            (
                proposal.account_name.strip()
                for proposal in proposals
                if proposal.account_name.strip()
            ),
            next(
                (
                    response.account_name.strip()
                    for response in roles
                    if response.account_name.strip()
                ),
                "your account",
            ),
        )
        lines = [
            f"Thank you for updating your information with AISC. The changes are "
            f"summarized below. An updated Participant Portal login will be sent by a "
            f"separate email, if needed. Unless otherwise noted, previous contacts will "
            f"remain in the {account_name} contact list."
        ]
        seen: set[tuple[str, str, str, str]] = set()
        for proposal in proposals:
            identity = (
                proposal.target_object,
                proposal.target_record_id,
                proposal.field_name,
                _display(proposal.proposed_value),
            )
            if identity in seen:
                continue
            seen.add(identity)
            lines.extend(
                [
                    "",
                    f"{proposal.label}: {_display(proposal.proposed_value) or '(blank)'}",
                    f"Replaces {_display(proposal.original_value) or '(blank)'}",
                ]
            )
        seen_roles: set[tuple[str, str, str, bool]] = set()
        for response in roles:
            identity = (
                response.label,
                response.contact_details,
                response.previous_details,
                response.changed,
            )
            if identity in seen_roles:
                continue
            seen_roles.add(identity)
            suffix = "" if response.changed else " - no change"
            lines.extend(["", f"{response.label}: {response.contact_details}{suffix}"])
            if response.previous_details:
                previous_email = _summary_email(response.previous_details)
                current_email = _summary_email(response.contact_details)
                if (
                    previous_email
                    and previous_email == current_email
                    and is_generic_mailbox(previous_email)
                ):
                    if response.contact_details.startswith(response.account_name):
                        lines.append(
                            f"{response.previous_details} was removed from shared "
                            f"address {previous_email}; the mailbox remains as "
                            f"{response.contact_details}."
                        )
                    else:
                        lines.append(
                            f"At shared address {previous_email}, "
                            f"{response.contact_details} replaces "
                            f"{response.previous_details}."
                        )
                else:
                    lines.append(f"Replaces {response.previous_details}")
        for label, outcome, result in requests:
            lines.extend(["", f"{label}: {result}"])
            if outcome == "handed off":
                lines.append("Pending follow-up")
        emails[email] = "\n".join(lines)
    return emails


def _proposal_context(row: dict[str, str]) -> str:
    parts = []
    if row.get("effective_date"):
        parts.append(f"Effective date: {row['effective_date']}")
    if row.get("key_answers"):
        parts.append(row["key_answers"])
    if row.get("comments"):
        parts.append(f"Comments: {row['comments']}")
    if row.get("personnel_notes"):
        parts.append(f"Other Personnel notes: {row['personnel_notes']}")
    return "\n".join(parts)


def _mailbox_purpose(email: str) -> str:
    """Turn a shared mailbox local part into a readable Contact last name."""
    local_part = email.partition("@")[0]
    words = re.sub(r"[._+-]+", " ", local_part).split()
    return " ".join(word.capitalize() for word in words)


def _summary_email(summary: str) -> str:
    """Extract the email shown in a Contact summary, when present."""
    match = re.search(r"<([^<>]+@[^<>]+)>", summary)
    return match.group(1).strip() if match else ""


def _latest_nonblank(records: list[dict[str, Any]], field_name: str) -> str:
    value = ""
    for record in records:
        candidate = _display(record.get(field_name))
        if candidate:
            value = candidate
    return value


def _submitted_role_values(
    submissions: list[dict[str, Any]],
    row: dict[str, str],
    role: RoleDefinition,
) -> dict[str, str]:
    """Prefer and normalize fresh submitted values for one Contact role."""
    values: dict[str, str] = {}
    for suffix, source_field in role.submitted_fields:
        fresh_value = _latest_nonblank(submissions, source_field)
        values[suffix] = (
            normalize_contact_value(suffix, fresh_value)
            if fresh_value
            else row.get(f"{role.prefix}_{suffix}", "").strip()
        )
    return values


def _json_string_list(value: str) -> list[str]:
    parsed = json.loads(value)
    if not isinstance(parsed, list) or not all(
        isinstance(item, str) and item.strip() for item in parsed
    ):
        raise ValueError("Expected a JSON list of nonblank strings.")
    return [item.strip() for item in parsed]


def _required_datetime(value: str) -> datetime:
    try:
        return _aware_datetime(
            datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        )
    except (AttributeError, ValueError) as error:
        raise ProcessingError(f"Invalid Salesforce date/time: {value!r}.") from error


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _reconcile_title_values(values: Collection[str]) -> str:
    """Normalize title case and collapse only obvious one-character typos."""
    titles: list[str] = []
    for value in values:
        normalized = normalize_contact_value("title", value)
        folded = normalized.casefold()
        match_index = next(
            (
                index
                for index, existing in enumerate(titles)
                if existing.casefold() == folded
                or (
                    min(len(existing), len(normalized)) >= 5
                    and SequenceMatcher(None, existing.casefold(), folded).ratio()
                    >= 0.9
                )
            ),
            None,
        )
        if match_index is None:
            titles.append(normalized)
        elif len(normalized) > len(titles[match_index]):
            titles[match_index] = normalized
    return " / ".join(titles)


def _display(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value).strip()


def _manager_audit_timeline(audits: list[dict[str, Any]], today: date) -> list[str]:
    """Choose future Audit context and the relevant most recent completed Audit."""
    parsed: list[tuple[dict[str, Any], date]] = []
    for audit in audits:
        raw_date = _display(audit.get("Cert_Audit_Date__c"))
        if not raw_date:
            continue
        try:
            audit_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).date()
        except ValueError:
            continue
        parsed.append((audit, audit_date))
    future = [
        (audit, date)
        for audit, date in parsed
        if date > today and _display(audit.get("Cert_Audit_Type__c")) != "SA-NYC"
    ]
    completed = [
        (audit, date)
        for audit, date in parsed
        if date < today
        and _display(audit.get("Cert_Audit_Type__c")) != "SA-NYC"
        and _display(audit.get("Cert_Audit_Status__c")).startswith("Completed")
    ]
    lines: list[str] = []
    for audit, audit_date in sorted(future, key=lambda item: item[1]):
        status = _display(audit.get("Cert_Audit_Status__c")) or "status unavailable"
        name = _display(audit.get("Name")) or _display(audit.get("Id")) or "Audit"
        label = "future Audit"
        if status.casefold() in {"canceled", "cancelled", "withdrawn"}:
            label = f"{status} future Audit (context only; not planned)"
        else:
            label = f"{label} ({status})"
        lines.append(f"{label}: {name}, {audit_date.isoformat()}")
    if completed:
        last_audit, last_date = max(completed, key=lambda item: item[1])
        if not future or (min(date for _, date in future) - last_date).days <= 35:
            name = (
                _display(last_audit.get("Name"))
                or _display(last_audit.get("Id"))
                or "Audit"
            )
            lines.append(
                f"Last completed non-New York Audit: {name}, {last_date.isoformat()}"
            )
    return lines


def _required_record_text(record: dict[str, Any], field_name: str, label: str) -> str:
    """Read one required text value from a Salesforce record."""
    value = _display(record.get(field_name))
    if not value:
        raise ProcessingError(f"{label} is missing.")
    return value


def _split_person_name(value: Any) -> tuple[str, str]:
    """Split a submitter name at the final space."""
    parts = _display(value).rsplit(maxsplit=1)
    if len(parts) == 2:
        return parts[0], parts[1]
    if parts:
        return "", parts[0]
    return "", ""


def _values_equal(current: Any, proposed: Any) -> bool:
    return _display(current) == _display(proposed)


def _is_duplicate_contact_error(error: SalesforceError) -> bool:
    """Recognize duplicate-rule responses without hiding unrelated failures."""
    if error.error_code == "DUPLICATES_DETECTED":
        return True
    duplicate_messages = {
        "use one of these records?",
        (
            "you're creating a duplicate record. we recommend you use an "
            "existing record instead."
        ),
    }
    salesforce_message = (error.salesforce_message or "").strip().casefold()
    if salesforce_message in duplicate_messages:
        return True
    readable = str(error).strip().casefold()
    return any(message in readable for message in duplicate_messages)


def _section_heading(title: str, separator: str = STAGE_SEPARATOR) -> str:
    return f"\n{separator}\n{title}\n{separator}"


_DEPARTURE_PHRASES = re.compile(
    r"\b(?:left|leaves|leave|leaving|departed|departure|resigned|resignation|"
    r"retired|retirement|terminated|termination|no longer (?:works|with|employed)|"
    r"last day)\b",
    re.IGNORECASE,
)
_CLEAR_DEPARTURE = re.compile(
    r"\b(?:has left|have left|left the (?:company|organization|business)|"
    r"is leaving|will (?:be )?leaving|will leave|is departing|will depart|"
    r"is no longer (?:with|employed by)|no longer works (?:for|at)|has departed|"
    r"departed from|has resigned|resigned from|has retired|retired from|"
    r"was terminated|employment (?:ended|terminated)|last day (?:was|is))\b",
    re.IGNORECASE,
)
_UNCERTAIN_DEPARTURE = re.compile(
    r"\b(?:may|might|could|possibly|potentially|if|unless|not|never|no plans? to|"
    r"not expected to|considering|planning to)\b",
    re.IGNORECASE,
)


def _contains_departure_language(value: str) -> bool:
    """Return whether free text refers to a possible departure."""
    return bool(_DEPARTURE_PHRASES.search(value))


def _departure_language_status(submissions: list[dict[str, Any]]) -> str:
    """Classify submitted departure wording as explicit, ambiguous, or absent."""
    passages = [
        _display(submission.get(field_name))
        for submission in submissions
        for field_name in ("Comments__c", "Other_Personnel_Notes__c")
        if _contains_departure_language(_display(submission.get(field_name)))
    ]
    if not passages:
        return "none"
    if any(_UNCERTAIN_DEPARTURE.search(passage) for passage in passages):
        return "ambiguous"
    if all(_CLEAR_DEPARTURE.search(passage) for passage in passages):
        return "explicit"
    return "ambiguous"


def _operator_handoff_reasons(
    submissions: list[dict[str, Any]],
) -> tuple[str, ...]:
    """Return source-specific reasons an operator must resolve identity risk."""
    reasons: set[str] = set()
    identities: list[tuple[str, str, str, str]] = []
    for submission in submissions:
        source_id = _display(submission.get("Id") or submission.get("Name"))
        name = normalize_contact_value("name", submission.get("Name__c"))
        email = normalize_contact_value("email", submission.get("Email__c"))
        _, last_name = _split_person_name(name)
        if not last_name:
            reasons.add(f"{source_id}: missing last name")
        if not email:
            reasons.add(f"{source_id}: missing email")
        normalized, email_key, _ = normalize_email(email)
        identities.append((source_id, name.casefold(), normalized, email_key))

    by_email: dict[str, list[tuple[str, str, str, str]]] = {}
    by_local: dict[str, list[tuple[str, str, str, str]]] = {}
    for identity in identities:
        source_id, name, email, email_key = identity
        if not email_key:
            continue
        by_email.setdefault(email_key, []).append(identity)
        by_local.setdefault(email_key.split("@", 1)[0], []).append(identity)
    for email_key, group in by_email.items():
        if len({name for _, name, _, _ in group if name}) > 1:
            for source_id, _, _, _ in group:
                reasons.add(f"{source_id}: conflicting submitted names for {email_key}")
    for local, group in by_local.items():
        domains = {email_key.split("@", 1)[1] for _, _, _, email_key in group}
        if len(domains) > 1:
            for source_id, _, _, _ in group:
                reasons.add(f"{source_id}: email domain changed for {local}")
    return tuple(sorted(reasons))


def _operator_only_account_field(field_name: str) -> bool:
    """Return whether an Account field always needs operator handling."""
    return field_name in {
        "Name",
        "Company_Owner__c",
        "BillingStreet",
        "BillingCity",
        "BillingState",
        "BillingPostalCode",
        "BillingCountry",
    }


def _batch_effective_dates(batch: CaseBatch) -> tuple[str, ...]:
    """Return distinct effective dates recorded on a Case batch."""
    return tuple(
        dict.fromkeys(
            row.get("effective_date", "").strip()
            for row in batch.rows
            if row.get("effective_date", "").strip()
        )
    )


def _future_effective_dates(batch: CaseBatch, today: date) -> tuple[str, ...]:
    """Return valid Case effective dates that occur after the review date."""
    future_dates: list[str] = []
    for value in _batch_effective_dates(batch):
        try:
            effective_date = date.fromisoformat(value[:10])
        except ValueError:
            continue
        if effective_date > today:
            future_dates.append(value)
    return tuple(future_dates)


def _future_effective_date(row: dict[str, str], today: date) -> str | None:
    """Return this row's valid effective date when it is later than today."""
    value = row.get("effective_date", "").strip()
    if not value:
        return None
    try:
        effective_date = date.fromisoformat(value[:10])
    except ValueError:
        return None
    return value if effective_date > today else None


def _is_combined_move_review(row: dict[str, str]) -> bool:
    """Return whether a facility move also changes a name or account role."""
    address_changed = any(
        row.get(field_name, "").strip()
        for field_name in (
            "revised_facility_street",
            "revised_facility_city",
            "revised_facility_state",
            "revised_facility_zip",
            "revised_facility_country",
        )
    )
    if not address_changed:
        return False
    if row.get("revised_company_name", "").strip():
        return True
    return any(
        row.get(f"{role.prefix}_{suffix}", "").strip()
        for role in ACCOUNT_ROLE_DEFINITIONS
        if role.prefix in {"certification", "principal"}
        for suffix, _ in role.submitted_fields
    )


def _account_choice_label(account: dict[str, Any]) -> str:
    """Return the identifying Account text shown in a selection control."""
    name = _display(account.get("Name")) or "(name unavailable)"
    certification_id = _display(account.get("Certification_ID__c")) or "(blank)"
    return f"{name} (Certification ID {certification_id})"


def _certification_id_lookup_candidates(certification_id: str) -> tuple[str, ...]:
    """Return exact and known equivalent Certification IDs for Account lookup."""
    match = re.fullmatch(
        r"(\d{1,4})-(\d{1,2})-(\d{1,2})-(\d{1,6})([A-Za-z])", certification_id
    )
    if match is None:
        return (certification_id,)

    year, month, day, sequence, suffix = match.groups()
    normalized = f"{year.zfill(4)}-{month.zfill(2)}-{day.zfill(2)}-{sequence.zfill(6)}"
    candidates = [certification_id, f"{normalized}{suffix.upper()}"]
    if suffix.upper() == "O":
        candidates.extend(
            f"{normalized}{replacement}" for replacement in ("F", "E", "P")
        )
    return tuple(dict.fromkeys(candidates))


def _contact_name_email(contact: dict[str, Any] | None) -> str:
    if not contact:
        return "(blank)"
    name = " ".join(
        value
        for value in (
            _display(contact.get("FirstName")),
            _display(contact.get("LastName")),
        )
        if value
    )
    email = _display(contact.get("Email"))
    if name and email:
        return f"{name} <{email}>"
    return name or email or "(blank)"


def _contact_summary(contact: dict[str, Any] | None) -> str:
    if not contact:
        return "(blank)"
    name = " ".join(
        value
        for value in (
            _display(contact.get("FirstName")),
            _display(contact.get("LastName")),
        )
        if value
    )
    details = [
        value
        for value in (
            name,
            _display(contact.get("Title")),
            _display(contact.get("Email")),
            _display(contact.get("Phone")),
        )
        if value
    ]
    return ", ".join(details) or "(blank)"


def _decision_question_data(question: ReviewQuestion) -> dict[str, Any]:
    """Return a JSON-safe snapshot of one renderer-neutral question."""
    kind = (
        "choice"
        if isinstance(question, ChoiceQuestion)
        else "free_text"
        if isinstance(question, FreeTextQuestion)
        else "acknowledgement"
    )
    return json.loads(
        json.dumps({"kind": kind, "question": asdict(question)}, default=_json_value)
    )


def _decision_answer_data(answer: ReviewAnswer) -> dict[str, Any]:
    """Return the stable part of one typed answer for durable storage."""
    if isinstance(answer, ChoiceAnswer):
        return {"kind": "choice", "key": answer.choice.key}
    if isinstance(answer, FreeTextAnswer):
        return {"kind": "free_text", "text": answer.text}
    if isinstance(answer, AcknowledgementAnswer):
        return {"kind": "acknowledgement"}
    raise UnsupportedReviewInteractionError(
        f"Unsupported answer type: {type(answer).__name__}."
    )


def _restore_decision_answer(
    question: ReviewQuestion, answer: dict[str, Any]
) -> ReviewAnswer:
    """Rebuild a validated typed answer from its durable representation."""
    if isinstance(question, ChoiceQuestion):
        choice = next(
            (item for item in question.choices if item.key == answer.get("key")), None
        )
        if answer.get("kind") != "choice" or choice is None:
            raise UnsupportedReviewInteractionError(
                "Saved answer is not available for the current question."
            )
        return ChoiceAnswer(choice)
    if isinstance(question, FreeTextQuestion) and answer.get("kind") == "free_text":
        return FreeTextAnswer(answer["text"])
    if (
        isinstance(question, AcknowledgementQuestion)
        and answer.get("kind") == "acknowledgement"
    ):
        return AcknowledgementAnswer()
    raise UnsupportedReviewInteractionError(
        "Saved answer type does not match the current question."
    )


def _json_value(value: Any) -> Any:
    """Convert enum values inside typed question snapshots to JSON scalars."""
    if isinstance(value, StrEnum):
        return value.value
    raise TypeError(f"Cannot serialize {type(value).__name__} in a review question.")
