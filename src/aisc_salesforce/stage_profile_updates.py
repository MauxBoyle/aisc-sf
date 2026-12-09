"""Build read-only CSV staging snapshots for New profile update submissions."""

from __future__ import annotations

import csv
import json
import os
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .account_roles import (
    ACCOUNT_ROLE_DEFINITIONS,
    QUALIFYING_CERTIFICATION_STATUSES,
    RoleDefinition,
)
from .contact_normalization import normalize_contact_value
from .contact_resolution import (
    ContactResolution,
    ContactSource,
    family_account_ids,
    merge_resolution,
    resolve_contact,
)
from .contact_resolution import (
    normalize_email as normalize_resolution_email,
)
from .email_audit import assess_email
from .profile_update_subjects import subject_has_profile_update
from .profile_updates import escape_soql_string
from .queried_fields import (
    ACCOUNT_FIELDS,
    CONTACT_FIELDS,
    SUBMISSION_FIELDS,
)
from .queried_fields import (
    STAGING_CASE_FIELDS as PROFILE_CASE_FIELDS,
)
from .salesforce import SalesforceClient
from .salesforce_enums import ProfileChangeStatus, ProfileChangeType

KEY_ANSWER_FIELDS = [
    ("Did_the_Cert_contact_change__c", "Certification contact changed"),
    ("Did_the_executive_manager_change__c", "Executive manager changed"),
    ("Will_you_change_personnel__c", "Personnel will change"),
    ("Will_QMS_or_documentation_change__c", "QMS or documentation will change"),
    (
        "Existing_equipment_moved_to_new_facility__c",
        "Existing equipment moved to new facility",
    ),
    ("Will_new_equipment_be_purchased__c", "New equipment will be purchased"),
    ("Will_old_equipment_be_removed__c", "Old equipment will be removed"),
    ("Will_software_change__c", "Software will change"),
]

ADDRESS_FIELDS = [
    ("revised_facility_street", "Revised_Facility_Street__c", "BillingStreet"),
    ("revised_facility_city", "Revised_Facility_City__c", "BillingCity"),
    ("revised_facility_state", "Revised_Facility_State__c", "BillingState"),
    ("revised_facility_zip", "Revised_Facility_Zip__c", "BillingPostalCode"),
    ("revised_facility_country", "Revised_Facility_Country__c", "BillingCountry"),
]

KEY_UPDATE_FIELDS = [
    "Effective_Date__c",
    "Revised_Company_Name__c",
    "Revised_Company_Owner__c",
    *(api_name for _, api_name, _ in ADDRESS_FIELDS),
    *(api_name for api_name, _ in KEY_ANSWER_FIELDS),
]

SHARED_COLUMNS = [
    "source_submission_ids",
    "source_submission_names",
    "earliest_submission_date",
    "latest_submission_date",
    "account_id",
    "account_name",
    "contact_identity_scope",
    "is_parent_account",
    "affected_accounts",
    "submitted_account_fields",
    "case_id",
    "case_number",
    "case_status",
    "case_match_status",
    "prior_activity_references",
    "certification_id",
    "submitter_name",
    "submitter_email",
    "submitter_phone",
    "email_assessments",
    "contact_resolutions",
    "comments",
    "personnel_notes",
    "request_items",
    "has_contact_derived_values",
    "has_no_update_content",
    "has_warnings",
    "warnings",
]

KEY_COLUMNS = [
    "has_key_updates",
    "earliest_key_update_date",
    "effective_date",
    "revised_company_name",
    "revised_company_owner",
    "revised_facility_street",
    "revised_facility_city",
    "revised_facility_state",
    "revised_facility_zip",
    "revised_facility_country",
    "key_answers",
]

ROLE_RESOLUTION_SUFFIXES = [
    "resolution_action",
    "salesforce_contact_id",
    "resolution_source",
    "source_submission_id",
    "source_role",
    "warning",
]


def _role_columns(role: RoleDefinition) -> list[str]:
    submitted = [f"{role.prefix}_{suffix}" for suffix, _ in role.submitted_fields]
    resolution = [f"{role.prefix}_{suffix}" for suffix in ROLE_RESOLUTION_SUFFIXES]
    return submitted + resolution


CSV_COLUMNS = [
    *SHARED_COLUMNS,
    *KEY_COLUMNS,
    *(column for role in ACCOUNT_ROLE_DEFINITIONS for column in _role_columns(role)),
]

COMPANION_COLUMNS = {
    "accounts.csv": (
        "staging_row_id",
        "case_id",
        "case_number",
        "account_id",
        "certification_id",
        "field_api_name",
        "current_value",
        "submitted_value",
        "proposed_value",
        "value_source",
        "source_submission_ids",
    ),
    "existing_contacts.csv": (
        "staging_row_id",
        "case_id",
        "case_number",
        "account_id",
        "certification_id",
        "contact_id",
        "first_name",
        "last_name",
        "title",
        "email",
        "phone",
        "source_submission_ids",
    ),
    "proposed_people.csv": (
        "staging_row_id",
        "case_id",
        "case_number",
        "account_id",
        "certification_id",
        "person_id",
        "selected_contact_id",
        "resolution_classification",
        "current_first_name",
        "proposed_first_name",
        "first_name_source",
        "current_last_name",
        "proposed_last_name",
        "last_name_source",
        "current_title",
        "proposed_title",
        "title_source",
        "current_email",
        "proposed_email",
        "email_source",
        "current_phone",
        "proposed_phone",
        "phone_source",
        "source_submission_ids",
        "source_roles",
    ),
    "role_assignments.csv": (
        "staging_row_id",
        "case_id",
        "case_number",
        "account_id",
        "certification_id",
        "role",
        "current_contact_id",
        "proposed_contact_id",
        "proposed_person_id",
        "assignment_status",
        "operator_review_required",
        "source_submission_ids",
    ),
    "identity_warnings.csv": (
        "staging_row_id",
        "case_id",
        "case_number",
        "account_id",
        "certification_id",
        "person_id",
        "warning_type",
        "message",
        "resolution_classification",
        "selected_contact_id",
        "candidate_contact_ids",
        "source_submission_ids",
        "source_roles",
    ),
}


def _staging_row_id(row: dict[str, str]) -> str:
    """Return a stable key for a staged submission group.

    The ordered Salesforce submission IDs identify the group. If submissions
    are merged, this key represents the whole merged group and changes when
    membership or ordering changes; it is not a Salesforce ID or permanent key.
    """
    return "+".join(json.loads(row.get("source_submission_ids", "[]")))


def _build_companion_rows(
    row: dict[str, str],
    records: list[dict[str, Any]],
    accounts_by_id: dict[str, dict[str, Any]],
    all_accounts_by_id: dict[str, dict[str, Any]],
    contacts: list[dict[str, Any]],
    direct_children_by_parent: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, str]]]:
    """Shape supplemental review rows from records already read for staging."""
    source_ids = row.get("source_submission_ids", "[]")
    base = {
        "staging_row_id": _staging_row_id(row),
        "case_id": row.get("case_id", ""),
        "case_number": row.get("case_number", ""),
        "account_id": row.get("account_id", ""),
        "certification_id": row.get("certification_id", ""),
        "source_submission_ids": source_ids,
    }
    output = {name: [] for name in COMPANION_COLUMNS}
    account_id = row.get("account_id", "")
    account = accounts_by_id.get(account_id, {})
    merged = _merge_records(records)
    explicit_fields = [
        ("Name", "Revised_Company_Name__c", "revised_company_name"),
        ("Company_Owner__c", "Revised_Company_Owner__c", "revised_company_owner"),
        ("BillingStreet", "Revised_Facility_Street__c", "revised_facility_street"),
        ("BillingCity", "Revised_Facility_City__c", "revised_facility_city"),
        ("BillingState", "Revised_Facility_State__c", "revised_facility_state"),
        ("BillingPostalCode", "Revised_Facility_Zip__c", "revised_facility_zip"),
        ("BillingCountry", "Revised_Facility_Country__c", "revised_facility_country"),
    ]
    affected_accounts = _affected_accounts(
        account,
        account_id,
        direct_children_by_parent.get(account_id, []),
    )
    # For a parent submission routed to qualifying children, retain the parent
    # as context for submitted Account fields and address fallbacks. If staging
    # selected no affected Accounts, do not manufacture a parent target.
    account_value_targets = ([account] if account and affected_accounts else []) + [
        item for item in affected_accounts if _clean_text(item.get("Id")) != account_id
    ]
    for affected in account_value_targets:
        affected_id = _clean_text(affected.get("Id"))
        is_submission_account = affected_id == account_id
        account_proposals = {
            current_field: (submitted_field, staged_field)
            for current_field, submitted_field, staged_field in explicit_fields
        }
        for current_field, current_value in affected.items():
            if current_field == "Id":
                continue
            submitted_field, staged_field = account_proposals.get(
                current_field, ("", "")
            )
            submitted = bool(
                is_submission_account
                and submitted_field
                and _has_value(merged.get(submitted_field))
            )
            is_address = submitted_field.startswith("Revised_Facility_")
            any_address_submitted = any(
                is_submission_account and _has_value(merged.get(field))
                for field in (
                    "Revised_Facility_Street__c",
                    "Revised_Facility_City__c",
                    "Revised_Facility_State__c",
                    "Revised_Facility_Zip__c",
                    "Revised_Facility_Country__c",
                )
            )
            supplied_for_review = submitted or (is_address and any_address_submitted)
            proposed_value = row.get(staged_field, "") if supplied_for_review else ""
            source = (
                "submitted"
                if submitted
                else "existing_fallback"
                if is_address and any_address_submitted and _has_value(current_value)
                else "not_submitted"
            )
            output["accounts.csv"].append(
                {
                    **base,
                    "account_id": affected_id,
                    "certification_id": _clean_text(
                        affected.get("Certification_ID__c")
                    ),
                    "field_api_name": current_field,
                    "current_value": _display_value(current_value),
                    "submitted_value": _display_value(merged.get(submitted_field))
                    if submitted
                    else "",
                    "proposed_value": proposed_value,
                    "value_source": source,
                }
            )
    affected_ids = {_clean_text(item.get("Id")) for item in affected_accounts}
    for contact in contacts:
        if _clean_text(contact.get("AccountId")) in affected_ids:
            output["existing_contacts.csv"].append(
                {
                    **base,
                    "account_id": _clean_text(contact.get("AccountId")),
                    "certification_id": _clean_text(
                        all_accounts_by_id.get(
                            _clean_text(contact.get("AccountId")), {}
                        ).get("Certification_ID__c")
                    ),
                    "contact_id": _clean_text(contact.get("Id")),
                    "first_name": _display_value(contact.get("FirstName")),
                    "last_name": _display_value(contact.get("LastName")),
                    "title": _display_value(contact.get("Title")),
                    "email": _display_value(contact.get("Email")),
                    "phone": _display_value(contact.get("Phone")),
                }
            )

    resolutions = json.loads(row.get("contact_resolutions", "[]") or "[]")
    role_person: dict[str, tuple[str, str, str]] = {}
    for index, resolution in enumerate(resolutions, start=1):
        proposals = resolution.get("field_proposals", [])
        sources = resolution.get("sources", [])
        roles = list(
            dict.fromkeys(
                source.get("role", "") for source in sources if source.get("role")
            )
        )
        selected = resolution.get("selected_contact") or {}
        selected_id = _clean_text(selected.get("Id"))
        person_id = f"{_staging_row_id(row)}:person:{index}"
        for role in roles:
            role_person[role] = (
                person_id,
                selected_id,
                _clean_text(resolution.get("classification")),
            )
        submitted_by_field: dict[str, list[tuple[str, str]]] = {}
        for proposal in proposals:
            source_role = _clean_text(proposal.get("source", {}).get("role"))
            for key, value in proposal.get("submitted", {}).items():
                if _has_value(value):
                    submitted_by_field.setdefault(key, []).append(
                        (source_role, _display_value(value))
                    )
        person = {
            **base,
            "person_id": person_id,
            "selected_contact_id": selected_id,
            "resolution_classification": _clean_text(resolution.get("classification")),
            "source_submission_ids": json.dumps(
                list(
                    dict.fromkeys(
                        s.get("submission_id", "")
                        for s in sources
                        if s.get("submission_id")
                    )
                ),
                ensure_ascii=False,
            ),
            "source_roles": json.dumps(roles, ensure_ascii=False),
        }
        for field in ("first_name", "last_name", "title", "email", "phone"):
            api_field = {
                "first_name": "FirstName",
                "last_name": "LastName",
                "title": "Title",
                "email": "Email",
                "phone": "Phone",
            }[field]
            current_value = _display_value(selected.get(api_field))
            field_values = list(
                dict.fromkeys(value for _, value in submitted_by_field.get(field, []))
            )
            conflicting = len(field_values) > 1
            submitted_value = field_values[0] if len(field_values) == 1 else ""
            proposed_value = submitted_value or current_value
            person[f"current_{field}"] = current_value
            person[f"proposed_{field}"] = proposed_value
            person[f"{field}_source"] = (
                "submitted"
                if submitted_value
                else (
                    "conflicting_submissions"
                    if conflicting
                    else ("existing" if current_value else "not_submitted")
                )
            )
            if conflicting:
                details = "; ".join(
                    f"{role or 'submission'}: {value}"
                    for role, value in submitted_by_field[field]
                )
                output["identity_warnings.csv"].append(
                    {
                        **base,
                        "person_id": person_id,
                        "warning_type": "conflicting_submitted_values",
                        "message": f"Conflicting {field} values: {details}",
                        "resolution_classification": person[
                            "resolution_classification"
                        ],
                        "selected_contact_id": selected_id,
                        "candidate_contact_ids": json.dumps(
                            [
                                _clean_text(c.get("Id"))
                                for c in resolution.get("candidates", [])
                                if c.get("Id")
                            ],
                            ensure_ascii=False,
                        ),
                        "source_submission_ids": person["source_submission_ids"],
                        "source_roles": person["source_roles"],
                    }
                )
        output["proposed_people.csv"].append(person)
        warnings = list(resolution.get("warnings", []))
        if person["resolution_classification"] == "ambiguous":
            warnings.append(
                "Contact identity is ambiguous and requires operator review."
            )
        for warning in dict.fromkeys(warnings):
            output["identity_warnings.csv"].append(
                {
                    **base,
                    "person_id": person_id,
                    "warning_type": "identity_resolution",
                    "message": str(warning),
                    "resolution_classification": person["resolution_classification"],
                    "selected_contact_id": selected_id,
                    "candidate_contact_ids": json.dumps(
                        [
                            _clean_text(c.get("Id"))
                            for c in resolution.get("candidates", [])
                            if c.get("Id")
                        ],
                        ensure_ascii=False,
                    ),
                    "source_submission_ids": person["source_submission_ids"],
                    "source_roles": person["source_roles"],
                }
            )

    # Every role on every affected Account is represented, including preserved
    # roles without a corresponding submitted person.
    targets = affected_accounts
    parent_routing_uncertain = (
        bool(direct_children_by_parent.get(account_id)) and len(targets) > 1
    )
    for target in targets:
        target_id = _clean_text(target.get("Id"))
        for definition in ACCOUNT_ROLE_DEFINITIONS:
            prefix = definition.prefix
            proposed = any(
                _has_value(_merge_records(records).get(field))
                for _, field in definition.submitted_fields
            )
            lookup = _clean_text(target.get(definition.account_lookup))
            person_id, proposed_contact, classification = role_person.get(
                prefix, ("", "", "")
            )
            status = (
                "requires_operator_review"
                if proposed and parent_routing_uncertain
                else "unresolved"
                if proposed and classification in {"ambiguous", "likely_typo"}
                else (
                    "proposed_change"
                    if proposed and proposed_contact != lookup
                    else "unchanged"
                    if proposed
                    else "not_submitted"
                )
            )
            output["role_assignments.csv"].append(
                {
                    **base,
                    "account_id": target_id,
                    "certification_id": _clean_text(target.get("Certification_ID__c")),
                    "role": prefix,
                    "current_contact_id": lookup,
                    "proposed_contact_id": proposed_contact if proposed else "",
                    "proposed_person_id": person_id if proposed else "",
                    "assignment_status": status,
                    "operator_review_required": "true"
                    if status == "requires_operator_review"
                    else "false",
                }
            )

    for warning in filter(None, row.get("warnings", "").splitlines()):
        output["identity_warnings.csv"].append(
            {
                **base,
                "warning_type": "staging",
                "message": warning,
                "resolution_classification": "",
                "selected_contact_id": "",
                "candidate_contact_ids": "",
                "person_id": "",
                "source_roles": "",
            }
        )
    return output


def _affected_accounts(
    account: dict[str, Any],
    account_id: str,
    direct_children: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return Accounts selected by the shared main and companion staging rules."""
    qualifying_children = [
        child
        for child in direct_children
        if _clean_text(child.get("Cert_Certification_Status__c"))
        in QUALIFYING_CERTIFICATION_STATUSES
    ]
    if direct_children:
        return sorted(
            qualifying_children, key=lambda value: _clean_text(value.get("Id"))
        )
    return [account] if account else []


@dataclass
class StagingResult:
    """Rows and warning totals produced by one read-only staging pass."""

    rows: list[dict[str, str]]
    warning_count: int
    companion_rows: dict[str, list[dict[str, str]]] | None = None


@dataclass
class MergedRole:
    """A role's latest nonblank submitted values and their source."""

    definition: RoleDefinition
    values: dict[str, str]
    source_submission_id: str = ""


class ProfileUpdateStagingService:
    """Query and merge New profile updates without writing to Salesforce."""

    def __init__(self, client: SalesforceClient):
        self.client = client

    def stage(self, submission_ids: Collection[str] | None = None) -> StagingResult:
        """Return CSV-ready rows for New submissions, optionally ID-scoped."""
        selected_ids = (
            sorted({value.strip() for value in submission_ids if value.strip()})
            if submission_ids is not None
            else None
        )
        if selected_ids == []:
            return StagingResult([], 0)
        where = (
            f"Status__c = '{ProfileChangeStatus.NEW}'"
            if selected_ids is None
            else _where_in("Id", selected_ids)
        )
        submissions = self.client.query_records(
            "Company_Profile_Change__c",
            SUBMISSION_FIELDS,
            where=where,
            order_by="CreatedDate ASC, Id ASC",
        )
        if selected_ids is not None:
            allowed = set(selected_ids)
            submissions = [
                record
                for record in submissions
                if _clean_text(record.get("Id")) in allowed
            ]
        submissions = sorted(submissions, key=_submission_sort_key)

        requested_account_ids = _unique_text_values(
            record.get("Account__c") for record in submissions
        )
        accounts = self._query_accounts("Id", requested_account_ids)
        accounts_by_id = {
            account_id: record
            for record in accounts
            if (account_id := _clean_text(record.get("Id")))
        }

        direct_children = self._query_accounts("ParentId", requested_account_ids)
        direct_children_by_parent: dict[str, list[dict[str, Any]]] = {}
        for child in direct_children:
            parent_id = _clean_text(child.get("ParentId"))
            if parent_id in requested_account_ids:
                direct_children_by_parent.setdefault(parent_id, []).append(child)

        parent_ids = _unique_text_values(
            account.get("ParentId") for account in accounts
        )
        parents = self._query_accounts("Id", parent_ids)
        siblings = self._query_accounts("ParentId", parent_ids)
        all_accounts_by_id = dict(accounts_by_id)
        for family_account in [*parents, *siblings, *direct_children]:
            family_account_id = _clean_text(family_account.get("Id"))
            if family_account_id:
                all_accounts_by_id.setdefault(family_account_id, family_account)

        contacts = self._query_contacts(list(all_accounts_by_id.values()))
        cases = self._query_cases(requested_account_ids)
        grouped = _group_submissions(submissions)
        rows: list[dict[str, str]] = []
        companion_rows = {name: [] for name in COMPANION_COLUMNS}
        for records in grouped:
            row = self._build_row(
                records,
                accounts_by_id,
                all_accounts_by_id,
                direct_children_by_parent,
                contacts,
                cases,
            )
            rows.append(row)
            artifacts = _build_companion_rows(
                row,
                records,
                accounts_by_id,
                all_accounts_by_id,
                contacts,
                direct_children_by_parent,
            )
            for name, artifact_rows in artifacts.items():
                companion_rows[name].extend(artifact_rows)
        rows.sort(
            key=lambda row: (
                row["earliest_submission_date"],
                row["account_id"],
                row["source_submission_ids"],
            )
        )
        warning_count = sum(
            len(row["warnings"].splitlines()) for row in rows if row["warnings"]
        )
        return StagingResult(rows, warning_count, companion_rows)

    def _query_accounts(
        self, field_name: str, values: list[str]
    ) -> list[dict[str, Any]]:
        if not values:
            return []
        return self.client.query_records(
            "Account",
            ACCOUNT_FIELDS,
            where=_where_in(field_name, values),
            order_by="Id ASC",
        )

    def _query_contacts(self, accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        account_ids = _unique_text_values(account.get("Id") for account in accounts)
        lookup_ids = _unique_text_values(
            account.get(role.account_lookup)
            for account in accounts
            for role in ACCOUNT_ROLE_DEFINITIONS
        )
        clauses = []
        if account_ids:
            clauses.append(_where_in("AccountId", account_ids))
        if lookup_ids:
            clauses.append(_where_in("Id", lookup_ids))
        if not clauses:
            return []
        where = clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})"
        return self.client.query_records(
            "Contact",
            CONTACT_FIELDS,
            where=where,
            order_by="AccountId ASC, Id ASC",
        )

    def _query_cases(self, account_ids: list[str]) -> list[dict[str, Any]]:
        if not account_ids:
            return []
        return self.client.query_records(
            "Case",
            PROFILE_CASE_FIELDS,
            where=(
                f"{_where_in('AccountId', account_ids)} "
                "AND Subject LIKE '%Profile Update%'"
            ),
            order_by="CreatedDate DESC, Id DESC",
        )

    def _build_row(
        self,
        records: list[dict[str, Any]],
        accounts_by_id: dict[str, dict[str, Any]],
        all_accounts_by_id: dict[str, dict[str, Any]],
        direct_children_by_parent: dict[str, list[dict[str, Any]]],
        contacts: list[dict[str, Any]],
        cases: list[dict[str, Any]],
    ) -> dict[str, str]:
        row = {column: "" for column in CSV_COLUMNS}
        merged = _merge_records(records)
        warnings: list[str] = []

        account_id = _clean_text(merged.get("Account__c"))
        account = accounts_by_id.get(account_id)
        direct_children = sorted(
            direct_children_by_parent.get(account_id, []),
            key=lambda child: _clean_text(child.get("Id")),
        )
        affected_accounts = _affected_accounts(
            account or {}, account_id, direct_children
        )
        key_records = [record for record in records if _is_key_update(record)]
        row.update(
            {
                "source_submission_ids": json.dumps(
                    [_clean_text(record.get("Id")) for record in records],
                    ensure_ascii=False,
                ),
                "source_submission_names": json.dumps(
                    [_clean_text(record.get("Name")) for record in records],
                    ensure_ascii=False,
                ),
                "earliest_submission_date": _clean_text(records[0].get("CreatedDate")),
                "latest_submission_date": _clean_text(records[-1].get("CreatedDate")),
                "account_id": account_id,
                "account_name": _account_name(account, merged),
                # Siblings share their parent's provisional Contact scope.
                # This scopes email-based grouping without treating a matching
                # email as identity across unrelated Accounts.
                "contact_identity_scope": (
                    _clean_text(account.get("ParentId") if account else "")
                    or account_id
                ),
                "is_parent_account": "true" if direct_children else "false",
                "affected_accounts": json.dumps(
                    [
                        {
                            "id": _clean_text(affected.get("Id")),
                            "name": _clean_text(affected.get("Name")),
                            "certification_status": _clean_text(
                                affected.get("Cert_Certification_Status__c")
                            ),
                        }
                        for affected in affected_accounts
                        if _clean_text(affected.get("Id"))
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "submitted_account_fields": json.dumps(
                    [
                        account_field
                        for source_field, account_field in (
                            ("Revised_Company_Name__c", "Name"),
                            ("Revised_Company_Owner__c", "Company_Owner__c"),
                            *(
                                (source_field, account_field)
                                for _, source_field, account_field in ADDRESS_FIELDS
                            ),
                        )
                        if _has_value(merged.get(source_field))
                    ],
                    ensure_ascii=False,
                ),
                "has_key_updates": "true" if key_records else "false",
                "earliest_key_update_date": (
                    _clean_text(key_records[0].get("CreatedDate"))
                    if key_records
                    else ""
                ),
                "certification_id": _first_nonblank(
                    account.get("Certification_ID__c") if account else None,
                    merged.get("Certification_ID__c"),
                ),
                "submitter_name": normalize_contact_value(
                    "name", merged.get("Name__c")
                ),
                "submitter_email": normalize_contact_value(
                    "email", merged.get("Email__c")
                ),
                "submitter_phone": normalize_contact_value(
                    "phone", merged.get("Phone__c")
                ),
                "comments": _collect_submitted_values(records, "Comments__c"),
                "personnel_notes": _collect_submitted_values(
                    records, "Other_Personnel_Notes__c"
                ),
                "request_items": json.dumps(
                    [
                        {
                            "source_submission_id": _clean_text(record.get("Id")),
                            "field": field_name,
                            "value": _display_value(record.get(field_name)),
                        }
                        for record in records
                        for field_name in ("Comments__c", "Other_Personnel_Notes__c")
                        if _has_value(record.get(field_name))
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "has_contact_derived_values": "false",
                "has_no_update_content": (
                    "false" if _has_submitted_update_content(records) else "true"
                ),
                "effective_date": _display_value(merged.get("Effective_Date__c")),
                "revised_company_name": _display_value(
                    merged.get("Revised_Company_Name__c")
                ),
                "revised_company_owner": _display_value(
                    merged.get("Revised_Company_Owner__c")
                ),
            }
        )
        self._populate_case(row, records, cases, warnings)

        if not row["submitter_email"]:
            warnings.append("Submission group has a blank submitter email.")
        if not account_id:
            warnings.append("Submission does not contain an Account ID.")
        elif account is None:
            warnings.append(f"Account {account_id} could not be retrieved.")
        else:
            if not _clean_text(account.get("Name")):
                warnings.append(f"Account {account_id} has no Account Name.")
            if not row["certification_id"]:
                warnings.append(f"Account {account_id} has no Certification ID.")
        if direct_children and not affected_accounts:
            warnings.append(
                f"Account {account_id} has direct children, but none has a qualifying certification status; no Account was selected for review."
            )

        for record in records:
            if not _clean_text(record.get("CreatedDate")):
                source_id = _clean_text(record.get("Id")) or "(unknown)"
                warnings.append(f"Submission {source_id} has no CreatedDate.")

        self._populate_address(row, merged, account, warnings)
        self._populate_key_answers(row, merged)

        merged_roles = _merge_roles(records)
        has_contact_derived_values = False
        for merged_role in merged_roles:
            role_has_derived_values = self._populate_role(
                row,
                merged_role,
                merged_roles,
                account,
                all_accounts_by_id,
                contacts,
                warnings,
            )
            has_contact_derived_values = (
                has_contact_derived_values or role_has_derived_values
            )

        row["contact_resolutions"] = _build_contact_resolutions(
            row,
            merged_roles,
            account,
            list(all_accounts_by_id.values()),
            contacts,
            records,
            warnings,
        )
        row["email_assessments"] = _build_email_assessments(row, merged_roles, warnings)
        row["has_contact_derived_values"] = (
            "true" if has_contact_derived_values else "false"
        )
        row["has_warnings"] = "true" if warnings else "false"
        row["warnings"] = "\n".join(warnings)
        return row

    @staticmethod
    def _populate_case(
        row: dict[str, str],
        records: list[dict[str, Any]],
        cases: list[dict[str, Any]],
        warnings: list[str],
    ) -> None:
        account_id = row["account_id"]
        source_names = [
            name for record in records if (name := _clean_text(record.get("Name")))
        ]
        account_cases = [
            case for case in cases if _clean_text(case.get("AccountId")) == account_id
        ]
        row["prior_activity_references"] = json.dumps(
            [
                {
                    "object_name": "Case",
                    "record_id": _clean_text(case.get("Id")),
                    "label": _clean_text(case.get("CaseNumber"))
                    or _clean_text(case.get("Subject")),
                    "status": _clean_text(case.get("Status")),
                    "relationship": "prior_activity",
                }
                for case in account_cases
                if _clean_text(case.get("Id"))
            ],
            ensure_ascii=False,
            sort_keys=True,
        )
        matches = [
            case
            for case in account_cases
            if source_names
            and all(
                subject_has_profile_update(case.get("Subject"), name)
                for name in source_names
            )
        ]
        if len(matches) == 1:
            case = matches[0]
            row.update(
                {
                    "case_id": _clean_text(case.get("Id")),
                    "case_number": _clean_text(case.get("CaseNumber")),
                    "case_status": _clean_text(case.get("Status")),
                    "case_match_status": "matched",
                }
            )
            return

        partial_matches = [
            case
            for case in account_cases
            if any(
                subject_has_profile_update(case.get("Subject"), name)
                for name in source_names
            )
        ]
        status = "ambiguous" if matches or partial_matches else "missing"
        row["case_match_status"] = status
        if status == "ambiguous":
            warning = (
                "Blocking Case match: source submissions match more than one "
                "Case or do not share one Case."
            )
        else:
            warning = (
                "Blocking Case match: no Case contains the source submission names."
            )
        warnings.append(warning)

    @staticmethod
    def _populate_address(
        row: dict[str, str],
        merged: dict[str, Any],
        account: dict[str, Any] | None,
        warnings: list[str],
    ) -> None:
        supplied = any(
            _has_value(merged.get(api_name)) for _, api_name, _ in ADDRESS_FIELDS
        )
        if not supplied:
            return
        for csv_name, api_name, billing_name in ADDRESS_FIELDS:
            value = _display_value(merged.get(api_name))
            if not value and account is not None:
                value = _display_value(account.get(billing_name))
            row[csv_name] = value
            if not value:
                readable = csv_name.removeprefix("revised_facility_").replace("_", " ")
                warnings.append(
                    f"Revised address {readable} is blank and could not be "
                    "filled from the Account billing address."
                )

    @staticmethod
    def _populate_key_answers(row: dict[str, str], merged: dict[str, Any]) -> None:
        is_key_data = _normalized(merged.get("Type__c")) == _normalized(
            ProfileChangeType.KEY_DATA
        )
        if not is_key_data and not any(
            _has_value(merged.get(api_name)) for api_name in KEY_UPDATE_FIELDS
        ):
            return
        row["key_answers"] = "\n".join(
            f"{label}: {_display_value(merged.get(api_name))}"
            for api_name, label in KEY_ANSWER_FIELDS
        )

    @staticmethod
    def _populate_role(
        row: dict[str, str],
        role: MergedRole,
        all_roles: list[MergedRole],
        account: dict[str, Any] | None,
        all_accounts_by_id: dict[str, dict[str, Any]],
        contacts: list[dict[str, Any]],
        warnings: list[str],
    ) -> bool:
        prefix = role.definition.prefix
        if not role.values:
            return False
        for suffix, _ in role.definition.submitted_fields:
            row[f"{prefix}_{suffix}"] = role.values.get(suffix, "")

        resolution, warning = _resolve_role(
            role,
            all_roles,
            account,
            all_accounts_by_id,
            contacts,
        )
        for suffix in ROLE_RESOLUTION_SUFFIXES:
            if suffix == "warning":
                continue
            row[f"{prefix}_{suffix}"] = resolution.get(suffix, "")
        has_derived_values = _fill_missing_optional_role_fields(
            row,
            role,
            all_roles,
            contacts,
            resolution,
        )
        row[f"{prefix}_warning"] = warning
        if warning:
            warnings.append(f"{role.definition.label} role: {warning}")
        return has_derived_values


def _build_contact_resolutions(
    row: dict[str, str],
    roles: list[MergedRole],
    account: dict[str, Any] | None,
    family_accounts: list[dict[str, Any]],
    contacts: list[dict[str, Any]],
    records: list[dict[str, Any]],
    row_warnings: list[str],
) -> str:
    """Build the authoritative email-keyed Contact-resolution staging value."""
    account_ids = family_account_ids(account, family_accounts)
    source_ids = json.loads(row["source_submission_ids"])
    entries: list[tuple[str, ContactSource, dict[str, str], dict[str, str]]] = []

    submitter_first, submitter_last = _split_person_name(row["submitter_name"])
    if row["submitter_email"]:
        submitter_values = {
            "first_name": submitter_first,
            "last_name": submitter_last,
            "email": row["submitter_email"],
            "phone": row["submitter_phone"],
        }
        entries.append(
            (
                row["submitter_email"],
                ContactSource(
                    "submitter",
                    submission_id=_clean_text(source_ids[-1] if source_ids else ""),
                ),
                submitter_values,
                submitter_values,
            )
        )

    for role in roles:
        email = role.values.get("email", "")
        if not email:
            continue
        submitted = dict(role.values)
        field_values = dict(submitted)
        title_source_field = dict(role.definition.submitted_fields).get("title")
        source_record = next(
            (
                record
                for record in records
                if _clean_text(record.get("Id")) == role.source_submission_id
            ),
            {},
        )
        raw_title = _clean_text(source_record.get(title_source_field or ""))
        if raw_title:
            field_values["title"] = raw_title
        entries.append(
            (
                email,
                ContactSource(
                    "role",
                    role=role.definition.prefix,
                    submission_id=role.source_submission_id,
                ),
                submitted,
                field_values,
            )
        )

    resolutions: dict[str, ContactResolution] = {}
    invalid_index = 0
    for email, source, submitted, field_values in entries:
        normalized, comparison_key, _ = normalize_resolution_email(email)
        resolution = resolve_contact(
            normalized,
            contacts,
            account_ids,
            sources=[source],
            submitted=submitted,
        )
        resolution.field_proposals.append(
            {
                "source": source.as_dict(),
                "submitted": dict(field_values),
            }
        )
        row_warnings.extend(
            warning for warning in resolution.warnings if warning not in row_warnings
        )
        key = comparison_key
        if not key:
            invalid_index += 1
            key = f"invalid:{invalid_index}:{normalized}"
        if key in resolutions:
            merge_resolution(resolutions[key], resolution)
            if source.kind == "role":
                resolutions[key].submitted.update(
                    {
                        field_name: value
                        for field_name, value in submitted.items()
                        if value
                    }
                )
        else:
            resolutions[key] = resolution

    return json.dumps(
        [resolution.as_dict() for resolution in resolutions.values()],
        ensure_ascii=False,
        sort_keys=True,
    )


def _build_email_assessments(
    row: dict[str, str], roles: list[MergedRole], warnings: list[str]
) -> str:
    """Record non-blocking email review signals for submitted people and roles."""
    items: list[dict[str, Any]] = []
    first_name, last_name = _split_person_name(row["submitter_name"])
    submitted = [("submitter", first_name, "", last_name, row["submitter_email"])]
    submitted.extend(
        (
            role.definition.prefix,
            role.values.get("first_name", ""),
            "",
            role.values.get("last_name", ""),
            role.values.get("email", ""),
        )
        for role in roles
        if role.values.get("email", "")
    )
    for source, first, middle, last, email in submitted:
        assessment = assess_email(first, middle, last, "", email)
        item = {
            "source": source,
            "first_name": first,
            "middle_name": middle,
            "last_name": last,
            "email": email,
            **assessment.as_dict(),
        }
        items.append(item)
        if assessment.review_reasons:
            warnings.append(
                f"Email review ({source}): {', '.join(assessment.review_reasons)}."
            )
    return json.dumps(items, ensure_ascii=False, sort_keys=True)


def _group_submissions(
    submissions: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for index, record in enumerate(submissions):
        account_id = _clean_text(record.get("Account__c"))
        normalized_email, comparison_key, _ = normalize_resolution_email(
            record.get("Email__c")
        )
        email = comparison_key or normalized_email
        record_id = _clean_text(record.get("Id")) or str(index)
        account_key = account_id or f"blank-account:{record_id}"
        email_key = email or f"blank-email:{record_id}"
        groups.setdefault((account_key, email_key), []).append(record)
    return list(groups.values())


def _merge_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for record in records:
        for key, value in record.items():
            if _has_value(value):
                merged[key] = value
    return merged


def _collect_submitted_values(records: list[dict[str, Any]], field_name: str) -> str:
    """Join every nonblank submitted value in deterministic submission order."""
    return "\n".join(
        _display_value(record.get(field_name))
        for record in records
        if _has_value(record.get(field_name))
    )


def _has_submitted_update_content(records: list[dict[str, Any]]) -> bool:
    """Return whether raw submissions contain any reviewable update content."""
    update_fields = [
        *KEY_UPDATE_FIELDS,
        *(
            api_name
            for role in ACCOUNT_ROLE_DEFINITIONS
            for _, api_name in role.submitted_fields
        ),
        "Comments__c",
        "Other_Personnel_Notes__c",
    ]
    return any(
        _has_value(record.get(field_name))
        for record in records
        for field_name in update_fields
    )


def _merge_roles(records: list[dict[str, Any]]) -> list[MergedRole]:
    roles: list[MergedRole] = []
    for definition in ACCOUNT_ROLE_DEFINITIONS:
        values: dict[str, str] = {}
        source_submission_id = ""
        for record in records:
            supplied_here = False
            for suffix, api_name in definition.submitted_fields:
                if _has_value(record.get(api_name)):
                    values[suffix] = normalize_contact_value(
                        suffix, record.get(api_name)
                    )
                    supplied_here = True
            if supplied_here:
                source_submission_id = _clean_text(record.get("Id"))
        roles.append(MergedRole(definition, values, source_submission_id))
    return roles


def _resolve_role(
    role: MergedRole,
    all_roles: list[MergedRole],
    account: dict[str, Any] | None,
    all_accounts_by_id: dict[str, dict[str, Any]],
    contacts: list[dict[str, Any]],
) -> tuple[dict[str, str], str]:
    values = role.values
    first_name = values.get("first_name", "")
    last_name = values.get("last_name", "")
    email = values.get("email", "")
    title = values.get("title", "")
    phone = values.get("phone", "")

    submitted_candidates = [
        candidate
        for candidate in all_roles
        if candidate.definition.prefix != role.definition.prefix and candidate.values
    ]
    account_id = _clean_text(account.get("Id")) if account else ""
    parent_id = _clean_text(account.get("ParentId")) if account else ""
    sibling_ids = {
        candidate_id
        for candidate_id, candidate in all_accounts_by_id.items()
        if candidate_id != account_id
        and parent_id
        and _clean_text(candidate.get("ParentId")) == parent_id
    }
    account_contacts = [
        contact
        for contact in contacts
        if _clean_text(contact.get("AccountId")) == account_id
    ]
    sibling_contacts = [
        contact
        for contact in contacts
        if _clean_text(contact.get("AccountId")) in sibling_ids
    ]

    if first_name:
        tiers = [
            (
                "submitted_role",
                _matching_submitted_names(submitted_candidates, first_name, last_name),
            ),
            (
                "account_contact",
                _matching_contact_names(account_contacts, first_name, last_name),
            ),
            (
                "sibling_contact",
                _matching_contact_names(sibling_contacts, first_name, last_name),
            ),
        ]
        resolution, warning = _first_tier_resolution(tiers, no_match_is_warning=False)
        if resolution or warning:
            return resolution, warning
        return _new_contact_resolution(
            role,
            "No exact contact match was found; a new contact will need to be created.",
        )

    if last_name:
        return _new_contact_resolution(
            role,
            "Last-name-only input cannot be resolved safely; a new contact will "
            "need to be created after human review.",
        )

    if email:
        tiers = [
            (
                "submitted_role",
                _matching_submitted_emails(submitted_candidates, email),
            ),
            (
                "account_contact",
                [
                    contact
                    for contact in account_contacts
                    if _normalized(contact.get("Email")) == _normalized(email)
                ],
            ),
            (
                "sibling_contact",
                [
                    contact
                    for contact in sibling_contacts
                    if _normalized(contact.get("Email")) == _normalized(email)
                ],
            ),
        ]
        resolution, warning = _first_tier_resolution(tiers, no_match_is_warning=False)
        if resolution or warning:
            return resolution, warning
        return _existing_role_resolution(
            account,
            role.definition,
            action="change_email",
            missing_message="Email does not match a known contact",
        )

    if title or phone:
        return _existing_role_resolution(
            account,
            role.definition,
            action="update_contact",
            missing_message="Partial contact update",
        )

    return {}, "Submitted role fields could not be resolved."


def _matching_submitted_names(
    candidates: list[MergedRole], first_name: str, last_name: str
) -> list[MergedRole]:
    matches = [
        candidate
        for candidate in candidates
        if _normalized(candidate.values.get("first_name")) == _normalized(first_name)
        and (
            not last_name
            or _normalized(candidate.values.get("last_name")) == _normalized(last_name)
        )
    ]
    return _distinct_submitted_contacts(
        matches,
        identity_fields=("first_name", "last_name"),
        conflict_field="email",
    )


def _matching_submitted_emails(
    candidates: list[MergedRole], email: str
) -> list[MergedRole]:
    matches = [
        candidate
        for candidate in candidates
        if _normalized(candidate.values.get("email")) == _normalized(email)
    ]
    return _distinct_submitted_contacts(matches, identity_fields=("email",))


def _distinct_submitted_contacts(
    candidates: list[MergedRole],
    *,
    identity_fields: tuple[str, ...],
    conflict_field: str | None = None,
) -> list[MergedRole]:
    """Combine repeated role entries for the same submitted person."""
    grouped: dict[tuple[str, ...], list[MergedRole]] = {}
    for candidate in candidates:
        identity = tuple(
            _normalized(candidate.values.get(field_name))
            for field_name in identity_fields
        )
        grouped.setdefault(identity, []).append(candidate)

    distinct: list[MergedRole] = []
    for group in grouped.values():
        conflicts = (
            {
                value
                for candidate in group
                if (value := _normalized(candidate.values.get(conflict_field)))
            }
            if conflict_field
            else set()
        )
        if len(conflicts) > 1:
            distinct.extend(group)
        else:
            distinct.append(max(group, key=_role_detail_count))
    return distinct


def _role_detail_count(role: MergedRole) -> int:
    return sum(bool(_clean_text(value)) for value in role.values.values())


def _matching_contact_names(
    contacts: list[dict[str, Any]], first_name: str, last_name: str
) -> list[dict[str, Any]]:
    return [
        contact
        for contact in contacts
        if _normalized(contact.get("FirstName")) == _normalized(first_name)
        and (
            not last_name
            or _normalized(contact.get("LastName")) == _normalized(last_name)
        )
    ]


def _first_tier_resolution(
    tiers: list[tuple[str, list[Any]]], *, no_match_is_warning: bool = True
) -> tuple[dict[str, str], str]:
    for source, candidates in tiers:
        if not candidates:
            continue
        if len(candidates) > 1:
            return (
                {},
                f"Resolution is ambiguous: {len(candidates)} matches in "
                f"{source.replace('_', ' ')}.",
            )
        candidate = candidates[0]
        if isinstance(candidate, MergedRole):
            return (
                {
                    "resolution_action": "use_submitted_contact",
                    "resolution_source": source,
                    "source_submission_id": candidate.source_submission_id,
                    "source_role": candidate.definition.prefix,
                },
                "",
            )
        return (
            {
                "resolution_action": "update_contact",
                "salesforce_contact_id": _clean_text(candidate.get("Id")),
                "resolution_source": source,
            },
            "",
        )
    if no_match_is_warning:
        return {}, "No exact contact match was found."
    return {}, ""


def _existing_role_resolution(
    account: dict[str, Any] | None,
    definition: RoleDefinition,
    *,
    action: str,
    missing_message: str,
) -> tuple[dict[str, str], str]:
    contact_id = _clean_text(account.get(definition.account_lookup)) if account else ""
    resolution = {
        "resolution_action": action,
        "resolution_source": "account_role_lookup",
    }
    if not contact_id:
        return (
            resolution,
            f"{missing_message}, and the Account has no existing "
            f"{definition.label} role contact.",
        )
    resolution["salesforce_contact_id"] = contact_id
    return resolution, ""


def _new_contact_resolution(
    role: MergedRole, warning: str
) -> tuple[dict[str, str], str]:
    """Record that submitted role data describes a contact to be created."""
    return (
        {
            "resolution_action": "create_contact",
            "resolution_source": "submitted_data",
            "source_submission_id": role.source_submission_id,
            "source_role": role.definition.prefix,
        },
        warning,
    )


def _fill_missing_optional_role_fields(
    row: dict[str, str],
    role: MergedRole,
    all_roles: list[MergedRole],
    contacts: list[dict[str, Any]],
    resolution: dict[str, str],
) -> bool:
    """Fill missing title and phone from the resolved contact when available."""
    fallback: dict[str, Any] | None = None
    if resolution.get("resolution_source") == "submitted_role":
        source_role = resolution.get("source_role")
        matched_role = next(
            (
                candidate
                for candidate in all_roles
                if candidate.definition.prefix == source_role
            ),
            None,
        )
        if matched_role is not None:
            fallback = matched_role.values
    else:
        contact_id = resolution.get("salesforce_contact_id")
        fallback = next(
            (
                contact
                for contact in contacts
                if _clean_text(contact.get("Id")) == contact_id
            ),
            None,
        )

    if fallback is None:
        return False
    prefix = role.definition.prefix
    copied_value = False
    if role.definition.title_field is not None and not row[f"{prefix}_title"]:
        fallback_title = _first_nonblank(
            fallback.get("title"),
            fallback.get("Title"),
        )
        if fallback_title:
            row[f"{prefix}_title"] = fallback_title
            copied_value = True
    if not row[f"{prefix}_phone"]:
        fallback_phone = _first_nonblank(
            fallback.get("phone"),
            fallback.get("Phone"),
        )
        if fallback_phone:
            row[f"{prefix}_phone"] = fallback_phone
            copied_value = True
    return copied_value


def write_staged_profile_updates(
    rows: list[dict[str, str]],
    output_dir: Path,
    *,
    companion_rows: dict[str, list[dict[str, str]]] | None = None,
    now: datetime | None = None,
) -> Path:
    """Atomically publish one timestamped ``profile_updates.csv`` snapshot."""
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    folder_name = timestamp.strftime("%Y-%m-%dT%H-%M-%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    final_path = _available_snapshot_path(output_dir, folder_name)
    temporary_path = output_dir / f".{folder_name}-{uuid4().hex}.tmp"
    try:
        temporary_path.mkdir()
        _write_profile_updates_csv(
            temporary_path / "profile_updates.csv",
            rows,
        )
        _write_companion_csvs(temporary_path, companion_rows)
        os.replace(temporary_path, final_path)
    except Exception:
        shutil.rmtree(temporary_path, ignore_errors=True)
        raise
    return final_path


def _write_profile_updates_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def _write_companion_csvs(
    directory: Path, companion_rows: dict[str, list[dict[str, str]]] | None
) -> None:
    """Write the five supplementary CSVs with fixed, stable column order."""
    rows_by_file = companion_rows or {}
    for filename, columns in COMPANION_COLUMNS.items():
        destination = directory / filename
        temporary = directory / f".{filename}.{uuid4().hex}.tmp"
        try:
            with temporary.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows_by_file.get(filename, []))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()


def _available_snapshot_path(output_dir: Path, folder_name: str) -> Path:
    candidate = output_dir / folder_name
    number = 1
    while candidate.exists():
        candidate = output_dir / f"{folder_name}-{number:02d}"
        number += 1
    return candidate


def _submission_sort_key(record: dict[str, Any]) -> tuple[str, str]:
    return (
        _clean_text(record.get("CreatedDate")),
        _clean_text(record.get("Id")),
    )


def _is_key_update(record: dict[str, Any]) -> bool:
    return record.get("Type__c") == ProfileChangeType.KEY_DATA


def _where_in(field_name: str, values: list[str]) -> str:
    quoted = ", ".join(f"'{escape_soql_string(value)}'" for value in sorted(values))
    return f"{field_name} IN ({quoted})"


def _unique_text_values(values: Any) -> list[str]:
    return sorted({_clean_text(value) for value in values if _clean_text(value)})


def _account_name(account: dict[str, Any] | None, merged: dict[str, Any]) -> str:
    if account is not None and _clean_text(account.get("Name")):
        return _clean_text(account.get("Name"))
    relationship = merged.get("Account__r")
    if isinstance(relationship, dict):
        return _clean_text(relationship.get("Name"))
    return ""


def _first_nonblank(*values: Any) -> str:
    for value in values:
        if _has_value(value):
            return _display_value(value)
    return ""


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    return not isinstance(value, str) or bool(value.strip())


def _display_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value).strip()


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _split_person_name(value: Any) -> tuple[str, str]:
    """Split a submitter name at the final space."""
    parts = _clean_text(value).rsplit(maxsplit=1)
    if len(parts) == 2:
        return parts[0], parts[1]
    if parts:
        return "", parts[0]
    return "", ""


def _normalized(value: Any) -> str:
    return _clean_text(value).casefold()
