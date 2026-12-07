import json
from datetime import UTC, datetime

from aisc_salesforce.process_profile_updates import (
    ActionResult,
    ActionStatus,
    ChangeProposal,
    _AuditWriter,
)
from aisc_salesforce.reviewer_identity import ReviewerIdentity


def test_cli_without_verified_identity_is_labeled_unknown():
    identity = ReviewerIdentity.unknown()

    assert identity.as_audit_fields() == {
        "reviewer_id": "unknown",
        "reviewer_provider": "unknown",
        "reviewer_verified": False,
    }


def test_verified_identity_contains_only_human_attribution_fields():
    identity = ReviewerIdentity.verified("garrett@example.org", "salesforce")

    assert identity.as_audit_fields() == {
        "reviewer_id": "garrett@example.org",
        "reviewer_provider": "salesforce",
        "reviewer_verified": True,
    }


def test_unverified_cli_audit_has_no_credentials(tmp_path):
    path = tmp_path / "review_audit.jsonl"
    proposal = ChangeProposal(
        source_submission_ids=("submission-1",),
        case_id="case-1",
        account_id="account-1",
        account_name="Example",
        submitter_email="submitter@example.org",
        target_object="Account",
        target_record_id="account-1",
        field_name="Name",
        label="Company name",
        original_value="Old",
        proposed_value="New",
    )
    result = ActionResult(proposal, None, ActionStatus.NOOP)
    with _AuditWriter(
        path,
        lambda: datetime(2026, 1, 1, tzinfo=UTC),
        ReviewerIdentity.unknown(),
    ) as audit:
        audit.append(result)

    entry = json.loads(path.read_text(encoding="utf-8"))
    assert entry["reviewer_id"] == "unknown"
    assert entry["reviewer_verified"] is False
    assert not {"access_token", "client_secret", "password"}.intersection(entry)


def test_invalid_identity_is_rejected():
    try:
        ReviewerIdentity.verified("", "salesforce")
    except ValueError:
        pass
    else:
        raise AssertionError("empty reviewer identity was accepted")
