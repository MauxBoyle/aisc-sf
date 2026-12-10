import csv
import json
from datetime import UTC, datetime

import pytest

from aisc_salesforce.stage_profile_updates import (
    ACCOUNT_FIELDS,
    CONTACT_FIELDS,
    CSV_COLUMNS,
    ProfileUpdateStagingService,
    write_staged_profile_updates,
)


def submission(**changes):
    record = {
        "Id": "submission-1",
        "Name": "PU-100",
        "CreatedDate": "2026-07-15T14:30:00.000+0000",
        "Status__c": "New",
        "Account__c": "account-1",
        "Account__r": {"Name": "Acme Steel"},
        "Email__c": "submitter@example.com",
        "Name__c": "Sam Submitter",
        "Phone__c": "312-555-0100",
    }
    record.update(changes)
    return record


def account(**changes):
    record = {
        "Id": "account-1",
        "Name": "Acme Steel",
        "Certification_ID__c": "C-100",
        "BillingStreet": "1 Main St",
        "BillingCity": "Chicago",
        "BillingState": "IL",
        "BillingPostalCode": "60601",
        "BillingCountry": "USA",
        "ParentId": "parent-1",
        "Cert_Certification_Contact__c": "contact-cert",
        "Cert_Principal_Contact__c": "contact-principal",
        "Cert_Accounting_Contact__c": "contact-accounting",
        "Cert_Marketing_Contact__c": "contact-quality",
        "Cert_Safety_Contact__c": "contact-ny",
    }
    record.update(changes)
    return record


class FakeClient:
    def __init__(
        self,
        submissions,
        accounts=None,
        siblings=None,
        direct_children=None,
        contacts=None,
        cases=None,
    ):
        self.submissions = submissions
        self.accounts = accounts or []
        self.siblings = siblings or []
        self.direct_children = direct_children or []
        self.contacts = contacts or []
        self.cases = (
            cases
            if cases is not None
            else [
                {
                    "Id": "case-1",
                    "CaseNumber": "00010001",
                    "Subject": (
                        "Profile Update Received - "
                        + " / ".join(
                            dict.fromkeys(
                                record.get("Name", "")
                                for record in submissions
                                if record.get("Name")
                            )
                        )
                    ),
                    "Status": "Pending",
                    "CreatedDate": "2026-07-15T15:00:00.000+0000",
                    "AccountId": "account-1",
                }
            ]
        )
        self.queries = []

    def query_records(self, object_name, fields, *, where=None, order_by=None):
        self.queries.append((object_name, fields, where, order_by))
        if object_name == "Company_Profile_Change__c":
            return list(self.submissions)
        if object_name == "Account":
            if where == "ParentId IN ('account-1')":
                return list(self.direct_children)
            if where and where.startswith("Id IN"):
                return list(self.accounts)
            return list(self.siblings)
        if object_name == "Contact":
            return list(self.contacts)
        if object_name == "Case":
            return list(self.cases)
        raise AssertionError(object_name)


def stage(
    submissions,
    *,
    accounts=None,
    siblings=None,
    direct_children=None,
    contacts=None,
    cases=None,
):
    client = FakeClient(
        submissions, accounts, siblings, direct_children, contacts, cases
    )
    result = ProfileUpdateStagingService(client).stage()
    return result, client


def test_merges_same_account_and_email_with_later_nonblank_values():
    first = submission(
        Id="submission-1",
        Name="PU-100",
        Revised_Company_Name__c="Acme Company",
        Comments__c="First comment",
    )
    second = submission(
        Id="submission-2",
        Name="PU-101",
        CreatedDate="2026-07-16T14:30:00.000+0000",
        Email__c=" SUBMITTER@EXAMPLE.COM ",
        Revised_Company_Name__c="Acme Company LLC",
        Comments__c="",
    )

    result, client = stage([second, first], accounts=[account()])

    assert len(result.rows) == 1
    row = result.rows[0]
    assert json.loads(row["source_submission_ids"]) == [
        "submission-1",
        "submission-2",
    ]
    assert json.loads(row["source_submission_names"]) == ["PU-100", "PU-101"]
    assert row["earliest_submission_date"] == first["CreatedDate"]
    assert row["latest_submission_date"] == second["CreatedDate"]
    assert row["revised_company_name"] == "Acme Company LLC"
    assert row["comments"] == "First comment"
    assert client.queries[0][3] == "CreatedDate ASC, Id ASC"
    assert client.queries[1][1] == ACCOUNT_FIELDS
    contact_query = next(query for query in client.queries if query[0] == "Contact")
    assert contact_query[1] == CONTACT_FIELDS


def test_session_refresh_queries_only_captured_submission_ids():
    captured = submission()
    later = submission(Id="submission-later", Name="PU-999")
    client = FakeClient([captured, later], accounts=[account()])

    result = ProfileUpdateStagingService(client).stage({"submission-1"})

    assert json.loads(result.rows[0]["source_submission_ids"]) == ["submission-1"]
    submission_query = client.queries[0]
    assert submission_query[2] == "Id IN ('submission-1')"


def test_staging_publishes_deduplicated_contact_resolution_contract():
    record = submission(
        Email__c=" Alex.Smith@Example.com ",
        Name__c="Submitter Name",
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
        Cert_Email__c="alexsmith@example.com",
        Cert_Title__c="CWI",
        Principal_Email__c="ALEX.SMITH@example.com",
        Principal_Title__c="QC Manager",
    )

    result, _ = stage([record], accounts=[account(ParentId="")])

    resolutions = json.loads(result.rows[0]["contact_resolutions"])
    assert len(resolutions) == 1
    resolution = resolutions[0]
    assert resolution["normalized_email"] == "alex.smith@example.com"
    assert resolution["comparison_key"] == "alexsmith@example.com"
    assert resolution["classification"] == "create_new"
    assert {source["kind"] for source in resolution["sources"]} == {
        "submitter",
        "role",
    }
    assert {source["role"] for source in resolution["sources"]} >= {
        "certification",
        "principal",
    }
    assert resolution["submitted"]["first_name"] == "Alex"
    assert resolution["submitted"]["last_name"] == "Smith"
    assert [
        (entry["source"]["role"], entry["submitted"].get("title"))
        for entry in resolution["field_proposals"]
        if entry["source"]["kind"] == "role"
    ] == [("certification", "CWI"), ("principal", "QC Manager")]
    assert result.rows[0]["contact_identity_scope"] == "account-1"


def test_staging_normalizes_submitter_and_every_submitted_role_consistently():
    record = submission(
        Name__c="  jane mcdonald  ",
        Email__c=" JANE.Submitter@Example.COM ",
        Phone__c="+1 (312) 555-0100 ext. 123",
        Cert_First_Name__c="aLEX",
        Cert_Last_Name__c="mcdonald",
        Cert_Title__c="chief qa officer",
        Cert_Email__c=" CERT@Example.COM ",
        Cert_Phone__c="312-555-0101",
        Principal_First_Name__c="pat",
        Principal_Last_Name__c="o'connor",
        Principal_Title__c="ceo",
        Principal_Email__c=" PRINCIPAL@Example.COM ",
        Principal_Phone__c="1 312 555 0102",
        AP_First_Name__c="casey",
        AP_Last_Name__c="mackenzie",
        AP_Title__c="vp of it",
        AP_Email__c=" AP@Example.COM ",
        AP_Phone__c="3125550103 x004",
        Quality_First_Name__c="taylor",
        Quality_Last_Name__c="lee",
        QC_Title__c="qms api manager",
        Quality_Email__c=" QUALITY@Example.COM ",
        Quality_Phone__c="(312) 555-0104 #55",
        NY_First_Name__c="morgan",
        NY_Last_Name__c="reed",
        NY_Email__c=" NY@Example.COM ",
        NY_Phone__c="+44 20 7946 0958",
    )

    result, _ = stage([record], accounts=[account(ParentId="")])

    row = result.rows[0]
    assert (
        row["submitter_name"],
        row["submitter_email"],
        row["submitter_phone"],
    ) == (
        "Jane McDonald",
        "jane.submitter@example.com",
        "312.555.0100 x123",
    )
    expected_roles = {
        "certification": {
            "first_name": "Alex",
            "last_name": "McDonald",
            "title": "Chief QA Officer",
            "email": "cert@example.com",
            "phone": "312.555.0101",
        },
        "principal": {
            "first_name": "Pat",
            "last_name": "O'Connor",
            "title": "CEO",
            "email": "principal@example.com",
            "phone": "312.555.0102",
        },
        "accounting": {
            "first_name": "Casey",
            "last_name": "MacKenzie",
            "title": "VP Of IT",
            "email": "ap@example.com",
            "phone": "312.555.0103 x004",
        },
        "quality": {
            "first_name": "Taylor",
            "last_name": "Lee",
            "title": "QMS API Manager",
            "email": "quality@example.com",
            "phone": "312.555.0104 x55",
        },
        "new_york": {
            "first_name": "Morgan",
            "last_name": "Reed",
            "email": "ny@example.com",
            "phone": "+44 20 7946 0958",
        },
    }
    resolutions = {
        item["normalized_email"]: item["submitted"]
        for item in json.loads(row["contact_resolutions"])
    }
    assert resolutions["jane.submitter@example.com"] == {
        "first_name": "Jane",
        "last_name": "McDonald",
        "email": "jane.submitter@example.com",
        "phone": "312.555.0100 x123",
    }
    for prefix, expected in expected_roles.items():
        for suffix, value in expected.items():
            assert row[f"{prefix}_{suffix}"] == value
        assert resolutions[expected["email"]] == expected


def test_staging_records_email_assessments_as_non_blocking_warnings():
    record = submission(
        Name__c="Jane Submitter",
        Email__c="jane.submiter@example.com",
        Cert_First_Name__c="Accounts",
        Cert_Last_Name__c="Payable",
        Cert_Email__c="ap@example.com",
    )

    result, _ = stage([record], accounts=[account(ParentId="")])

    assessments = json.loads(result.rows[0]["email_assessments"])
    assert [item["source"] for item in assessments] == ["submitter", "certification"]
    assert assessments[0]["name_match_status"] == "near_match"
    assert assessments[1]["account_kind"] == "role"
    assert "Email review (submitter): possible_name_typo." in result.rows[0]["warnings"]
    assert "Email review (certification): role_address." in result.rows[0]["warnings"]


def test_staging_queries_the_parent_account_as_part_of_the_family():
    _, client = stage([submission()], accounts=[account()])

    account_queries = [query for query in client.queries if query[0] == "Account"]
    assert any(query[2] == "Id IN ('parent-1')" for query in account_queries)
    assert any(query[2] == "ParentId IN ('parent-1')" for query in account_queries)


def test_staging_records_only_direct_active_children_as_affected_accounts():
    children = [
        account(
            Id="child-certified",
            Name="Certified Child",
            ParentId="account-1",
            Cert_Certification_Status__c="Certified",
        ),
        account(
            Id="child-initials",
            Name="Initials Child",
            ParentId="account-1",
            Cert_Certification_Status__c="Initials",
        ),
        account(
            Id="child-dropped",
            Name="Dropped Child",
            ParentId="account-1",
            Cert_Certification_Status__c="Dropped",
        ),
        account(
            Id="grandchild",
            Name="Grandchild",
            ParentId="child-certified",
            Cert_Certification_Status__c="Certified",
        ),
    ]

    result, client = stage(
        [submission()],
        accounts=[account(ParentId="")],
        direct_children=children,
    )

    row = result.rows[0]
    assert row["is_parent_account"] == "true"
    assert json.loads(row["affected_accounts"]) == [
        {
            "id": "child-certified",
            "name": "Certified Child",
            "certification_status": "Certified",
        },
        {
            "id": "child-initials",
            "name": "Initials Child",
            "certification_status": "Initials",
        },
    ]
    assert any(
        query[2] == "ParentId IN ('account-1')"
        for query in client.queries
        if query[0] == "Account"
    )


@pytest.mark.parametrize(
    ("children", "expected_affected_ids", "expected_account_csv_ids"),
    [
        ([], ["account-1"], ["account-1"]),
        (
            [
                account(
                    Id="child-certified",
                    ParentId="account-1",
                    Cert_Certification_Status__c="Certified",
                )
            ],
            ["child-certified"],
            ["account-1", "child-certified"],
        ),
        (
            [
                account(
                    Id="child-certified",
                    ParentId="account-1",
                    Cert_Certification_Status__c="Certified",
                ),
                account(
                    Id="child-dropped",
                    ParentId="account-1",
                    Cert_Certification_Status__c="Dropped",
                ),
            ],
            ["child-certified"],
            ["account-1", "child-certified"],
        ),
        (
            [
                account(
                    Id="child-dropped",
                    ParentId="account-1",
                    Cert_Certification_Status__c="Dropped",
                )
            ],
            [],
            [],
        ),
    ],
    ids=["no-children", "qualifying-child", "mixed-children", "no-qualifying-children"],
)
def test_companion_account_selection_matches_main_staging(
    children, expected_affected_ids, expected_account_csv_ids
):
    record = submission(
        Revised_Company_Name__c="Updated Steel",
        Cert_First_Name__c="Avery",
        Cert_Last_Name__c="Person",
        Cert_Email__c="avery@example.com",
    )
    contacts = [
        {
            "Id": "parent-contact",
            "AccountId": "account-1",
            "FirstName": "Pat",
            "LastName": "Parent",
            "Email": "pat@example.com",
        },
        *[
            {
                "Id": f"{child['Id']}-contact",
                "AccountId": child["Id"],
                "FirstName": "Child",
                "LastName": "Contact",
                "Email": f"{child['Id']}@example.com",
            }
            for child in children
        ],
    ]
    result, _ = stage(
        [record],
        accounts=[account()],
        direct_children=children,
        contacts=contacts,
    )

    row = result.rows[0]
    companions = result.companion_rows
    assert [
        item["id"] for item in json.loads(row["affected_accounts"])
    ] == expected_affected_ids
    assert {item["account_id"] for item in companions["accounts.csv"]} == set(
        expected_account_csv_ids
    )
    assert {item["account_id"] for item in companions["existing_contacts.csv"]} == set(
        expected_affected_ids
    )
    assert {item["account_id"] for item in companions["role_assignments.csv"]} == set(
        expected_affected_ids
    )
    assert companions["proposed_people.csv"]
    assert companions["proposed_people.csv"][0]["staging_row_id"] == "submission-1"
    if not expected_affected_ids:
        assert row["has_warnings"] == "true"
        assert "none has a qualifying certification status" in row["warnings"]
        assert any(
            warning["warning_type"] == "staging"
            and "none has a qualifying certification status" in warning["message"]
            for warning in companions["identity_warnings.csv"]
        )


def test_merges_all_nonblank_notes_in_submission_order():
    records = [
        submission(
            Id="submission-3",
            CreatedDate="2026-07-17T14:30:00.000+0000",
            Comments__c="Repeated comment",
            Other_Personnel_Notes__c="Third note",
        ),
        submission(
            Id="submission-1",
            Comments__c="Repeated comment",
            Other_Personnel_Notes__c="First note",
        ),
        submission(
            Id="submission-2",
            CreatedDate="2026-07-16T14:30:00.000+0000",
            Comments__c="   ",
            Other_Personnel_Notes__c=None,
        ),
    ]

    result, _ = stage(records, accounts=[account()])

    row = result.rows[0]
    assert row["comments"] == "Repeated comment\nRepeated comment"
    assert row["personnel_notes"] == "First note\nThird note"


@pytest.mark.parametrize(
    "record",
    [
        submission(Type__c=None),
        submission(Type__c="key data"),
        submission(Type__c=" Key Data "),
        submission(Revised_Company_Name__c="Acme Steel LLC"),
    ],
)
def test_key_update_metadata_requires_exact_key_data_type(record):
    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["has_key_updates"] == "false"
    assert row["earliest_key_update_date"] == ""


def test_key_update_metadata_accepts_exact_key_data_type_without_content():
    result, _ = stage(
        [submission(Type__c="Key Data")],
        accounts=[account()],
    )

    row = result.rows[0]
    assert row["has_key_updates"] == "true"
    assert row["has_no_update_content"] == "true"


def test_keeps_different_emails_separate_and_blank_emails_independent():
    records = [
        submission(Id="one", Email__c="first@example.com"),
        submission(Id="two", Email__c="second@example.com"),
        submission(Id="three", Email__c=""),
        submission(Id="four", Email__c="  "),
    ]

    result, _ = stage(records, accounts=[account()])

    assert len(result.rows) == 4
    blank_rows = [row for row in result.rows if not row["submitter_email"]]
    assert len(blank_rows) == 2
    assert all(row["has_warnings"] == "true" for row in blank_rows)
    assert all("blank submitter email" in row["warnings"].lower() for row in blank_rows)


def test_submitter_emails_that_only_differ_by_dots_share_one_group():
    records = [
        submission(Id="one", Email__c="alex.smith@example.com"),
        submission(
            Id="two",
            CreatedDate="2026-07-16T14:30:00.000+0000",
            Email__c="ALEXSMITH@example.com",
        ),
    ]

    result, _ = stage(records, accounts=[account(ParentId="")])

    assert len(result.rows) == 1
    assert json.loads(result.rows[0]["source_submission_ids"]) == ["one", "two"]


def test_different_accounts_stay_separate_and_merged_row_can_have_key_and_role_data():
    records = [
        submission(
            Id="key",
            Revised_Company_Owner__c="Taylor Owner",
        ),
        submission(
            Id="role",
            CreatedDate="2026-07-16T14:30:00.000+0000",
            Cert_Email__c="new-cert@example.com",
        ),
        submission(
            Id="other-account",
            Account__c="account-2",
            Account__r={"Name": "Other Steel"},
        ),
    ]

    result, _ = stage(
        records,
        accounts=[account(), account(Id="account-2", Name="Other Steel")],
    )

    assert len(result.rows) == 2
    merged = next(row for row in result.rows if row["account_id"] == "account-1")
    assert merged["revised_company_owner"] == "Taylor Owner"
    assert merged["certification_email"] == "new-cert@example.com"


def test_partial_address_uses_account_billing_address():
    record = submission(
        Revised_Facility_Street__c="99 New Ave",
        Revised_Facility_City__c="",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["revised_facility_street"] == "99 New Ave"
    assert row["revised_facility_city"] == "Chicago"
    assert row["revised_facility_state"] == "IL"
    assert row["revised_facility_zip"] == "60601"
    assert row["revised_facility_country"] == "USA"


def test_complete_address_does_not_use_account_billing_values():
    record = submission(
        Revised_Facility_Street__c="2 New St",
        Revised_Facility_City__c="Gary",
        Revised_Facility_State__c="IN",
        Revised_Facility_Zip__c="46402",
        Revised_Facility_Country__c="USA",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert [
        row["revised_facility_street"],
        row["revised_facility_city"],
        row["revised_facility_state"],
        row["revised_facility_zip"],
        row["revised_facility_country"],
    ] == ["2 New St", "Gary", "IN", "46402", "USA"]


def test_key_answers_are_labeled_and_blank_roles_stay_empty():
    record = submission(
        Type__c=" key DATA ",
        Did_the_Cert_contact_change__c="Yes",
        Will_software_change__c="No",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert "Certification contact changed: Yes" in row["key_answers"]
    assert "Software will change: No" in row["key_answers"]
    assert len(row["key_answers"].splitlines()) == 8
    for column in CSV_COLUMNS:
        if column.startswith("certification_") and column != "certification_id":
            assert row[column] == ""


def test_name_resolution_stops_at_first_candidate_tier():
    record = submission(
        Cert_First_Name__c="Jordan",
        Cert_Last_Name__c="Lee",
        Principal_First_Name__c=" jordan ",
        Principal_Last_Name__c="LEE",
        Principal_Email__c="jordan@example.com",
    )
    contacts = [
        {
            "Id": "account-jordan",
            "AccountId": "account-1",
            "FirstName": "Jordan",
            "LastName": "Lee",
            "Title": "Manager",
            "Email": "old@example.com",
            "Phone": "123",
        }
    ]

    result, _ = stage([record], accounts=[account()], contacts=contacts)

    row = result.rows[0]
    assert row["certification_resolution_action"] == "use_submitted_contact"
    assert row["certification_resolution_source"] == "submitted_role"
    assert row["certification_source_submission_id"] == "submission-1"
    assert row["certification_source_role"] == "principal"
    assert row["certification_salesforce_contact_id"] == ""


def test_same_submitted_contact_in_multiple_roles_is_not_ambiguous():
    record = submission(
        Cert_First_Name__c="Jordan",
        Cert_Last_Name__c="Lee",
        Principal_First_Name__c="Jordan",
        Principal_Last_Name__c="Lee",
        Principal_Title__c="President",
        Principal_Email__c="jordan@example.com",
        Principal_Phone__c="312-555-0142",
        AP_First_Name__c="Jordan",
        AP_Last_Name__c="Lee",
        AP_Email__c="jordan@example.com",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["certification_resolution_action"] == "use_submitted_contact"
    assert row["certification_title"] == "President"
    assert row["certification_phone"] == "312.555.0142"
    assert row["certification_warning"] == ""
    assert row["has_warnings"] == "false"


def test_same_submitted_name_with_different_emails_is_ambiguous():
    record = submission(
        Cert_First_Name__c="Jordan",
        Cert_Last_Name__c="Lee",
        Principal_First_Name__c="Jordan",
        Principal_Last_Name__c="Lee",
        Principal_Email__c="first.jordan@example.com",
        AP_First_Name__c="Jordan",
        AP_Last_Name__c="Lee",
        AP_Email__c="second.jordan@example.com",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["certification_resolution_action"] == ""
    assert "ambiguous" in row["certification_warning"].lower()
    assert row["has_warnings"] == "true"


def test_name_resolution_uses_account_then_sibling_contacts_and_warns_on_ambiguity():
    account_contact = {
        "Id": "account-match",
        "AccountId": "account-1",
        "FirstName": "Taylor",
        "LastName": "Kim",
        "Email": "taylor@example.com",
    }
    sibling_contact = {
        "Id": "sibling-match",
        "AccountId": "sibling-1",
        "FirstName": "Morgan",
        "LastName": "Reed",
        "Email": "morgan@example.com",
    }
    record = submission(
        Cert_First_Name__c="Taylor",
        Principal_First_Name__c="Morgan",
        Principal_Last_Name__c="Reed",
    )
    sibling = account(Id="sibling-1", Name="Acme West")

    result, _ = stage(
        [record],
        accounts=[account()],
        siblings=[sibling],
        contacts=[account_contact, sibling_contact],
    )

    row = result.rows[0]
    assert row["certification_salesforce_contact_id"] == "account-match"
    assert row["certification_resolution_source"] == "account_contact"
    assert row["principal_salesforce_contact_id"] == "sibling-match"
    assert row["principal_resolution_source"] == "sibling_contact"

    result, _ = stage(
        [submission(Cert_First_Name__c="Taylor")],
        accounts=[account()],
        contacts=[account_contact, {**account_contact, "Id": "duplicate"}],
    )
    assert "ambiguous" in result.rows[0]["certification_warning"].lower()


def test_existing_contact_fills_optional_title_and_phone_without_warning():
    matching = {
        "Id": "existing-contact",
        "AccountId": "account-1",
        "FirstName": "Alex",
        "LastName": "Smith",
        "Title": "Certification Manager",
        "Email": "alex@example.com",
        "Phone": "312-555-0105",
    }
    record = submission(
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
        Cert_Email__c="alex@example.com",
    )

    result, _ = stage([record], accounts=[account()], contacts=[matching])

    row = result.rows[0]
    assert row["certification_salesforce_contact_id"] == "existing-contact"
    assert row["certification_title"] == "Certification Manager"
    assert row["certification_phone"] == "312-555-0105"
    assert row["has_contact_derived_values"] == "true"
    assert row["certification_warning"] == ""
    assert row["has_warnings"] == "false"


def test_another_submitted_role_filling_optional_contact_details_is_reported():
    record = submission(
        Cert_First_Name__c="Jordan",
        Cert_Last_Name__c="Lee",
        Principal_First_Name__c="Jordan",
        Principal_Last_Name__c="Lee",
        Principal_Title__c="President",
        Principal_Phone__c="312-555-0142",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["certification_title"] == "President"
    assert row["certification_phone"] == "312.555.0142"
    assert row["has_contact_derived_values"] == "true"


def test_directly_submitted_optional_contact_details_are_not_reported_as_derived():
    record = submission(
        Cert_First_Name__c="Jordan",
        Cert_Last_Name__c="Lee",
        Cert_Title__c="President",
        Cert_Phone__c="312-555-0142",
    )

    result, _ = stage([record], accounts=[account()])

    assert result.rows[0]["has_contact_derived_values"] == "false"


def test_blank_fallback_contact_details_are_not_reported_as_derived():
    matching = {
        "Id": "existing-contact",
        "AccountId": "account-1",
        "FirstName": "Alex",
        "LastName": "Smith",
        "Title": "",
        "Email": "alex@example.com",
        "Phone": None,
    }
    record = submission(
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
    )

    result, _ = stage([record], accounts=[account()], contacts=[matching])

    assert result.rows[0]["has_contact_derived_values"] == "false"


def test_email_only_can_match_another_submitted_role():
    record = submission(
        Cert_Email__c="shared@example.com",
        Principal_Email__c=" SHARED@example.com ",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["certification_resolution_action"] == "use_submitted_contact"
    assert row["certification_resolution_source"] == "submitted_role"
    assert row["certification_source_role"] == "principal"
    assert row["certification_warning"] == ""


def test_email_and_partial_field_resolution_use_existing_role_contact():
    matching = {
        "Id": "existing-email",
        "AccountId": "account-1",
        "FirstName": "Alex",
        "LastName": "Smith",
        "Email": "known@example.com",
    }
    record = submission(
        Cert_Email__c="KNOWN@example.com",
        AP_Email__c="new@example.com",
        QC_Title__c="Quality Director",
        NY_Phone__c="312-555-0188",
    )

    result, _ = stage([record], accounts=[account()], contacts=[matching])

    row = result.rows[0]
    assert row["certification_resolution_action"] == "update_contact"
    assert row["certification_salesforce_contact_id"] == "existing-email"
    assert row["accounting_resolution_action"] == "change_email"
    assert row["accounting_salesforce_contact_id"] == "contact-accounting"
    assert row["quality_resolution_action"] == "update_contact"
    assert row["quality_salesforce_contact_id"] == "contact-quality"
    assert row["new_york_resolution_action"] == "update_contact"
    assert row["new_york_salesforce_contact_id"] == "contact-ny"


def test_role_lookup_contact_fills_missing_optional_details():
    quality_contact = {
        "Id": "contact-quality",
        "AccountId": "account-1",
        "FirstName": "Quinn",
        "LastName": "Davis",
        "Title": "Old title",
        "Email": "quinn@example.com",
        "Phone": "312-555-0199",
    }
    record = submission(QC_Title__c="Quality Director")

    result, _ = stage(
        [record],
        accounts=[account()],
        contacts=[quality_contact],
    )

    row = result.rows[0]
    assert row["quality_title"] == "Quality Director"
    assert row["quality_phone"] == "312-555-0199"
    assert row["has_contact_derived_values"] == "true"
    assert row["quality_warning"] == ""


@pytest.mark.parametrize(
    "content",
    [
        {"Revised_Company_Name__c": "Acme Steel LLC"},
        {"Will_software_change__c": "No"},
        {"Cert_Email__c": "cert@example.com"},
        {"Comments__c": "Please review"},
        {"Other_Personnel_Notes__c": "Personnel note"},
    ],
)
def test_submitted_update_content_is_not_marked_empty(content):
    result, _ = stage([submission(**content)], accounts=[account()])

    assert result.rows[0]["has_no_update_content"] == "false"


def test_account_submitter_and_fallback_metadata_do_not_count_as_update_content():
    result, _ = stage([submission()], accounts=[account()])

    row = result.rows[0]
    assert row["account_name"] == "Acme Steel"
    assert row["submitter_email"] == "submitter@example.com"
    assert row["has_no_update_content"] == "true"


def test_address_fallback_does_not_hide_that_submitted_content_exists():
    result, _ = stage(
        [submission(Revised_Facility_Street__c="99 New Ave")],
        accounts=[account()],
    )

    row = result.rows[0]
    assert row["revised_facility_city"] == "Chicago"
    assert row["has_no_update_content"] == "false"


def test_unmatched_named_contact_records_create_intent_and_warning():
    record = submission(
        Cert_First_Name__c="New",
        Cert_Last_Name__c="Person",
        Cert_Email__c="new.person@example.com",
    )

    result, _ = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["certification_resolution_action"] == "create_contact"
    assert "new contact will need to be created" in row["certification_warning"].lower()
    assert row["has_warnings"] == "true"


def test_unmatched_first_name_only_records_new_contact_warning():
    result, _ = stage(
        [submission(Cert_First_Name__c="Unlisted")],
        accounts=[account()],
    )

    row = result.rows[0]
    assert row["certification_resolution_action"] == "create_contact"
    assert "new contact will need to be created" in row["certification_warning"].lower()


def test_missing_account_and_last_name_only_are_staged_with_warnings():
    record = submission(
        Account__c="missing-account",
        Cert_Last_Name__c="Nguyen",
    )

    result, _ = stage([record])

    row = result.rows[0]
    assert row["account_id"] == "missing-account"
    assert row["account_name"] == "Acme Steel"
    assert row["has_warnings"] == "true"
    assert row["certification_resolution_action"] == "create_contact"
    assert "could not be retrieved" in row["warnings"]
    assert "last-name-only" in row["certification_warning"].lower()


def test_unresolved_name_and_missing_role_lookup_have_explicit_warnings():
    record = submission(
        Cert_First_Name__c="Bob",
        Cert_Last_Name__c="Jones",
        AP_Title__c="Controller",
    )
    contact = {
        "Id": "robert",
        "AccountId": "account-1",
        "FirstName": "Robert",
        "LastName": "Jones",
        "Email": "robert@example.com",
    }

    result, _ = stage(
        [record],
        accounts=[account(Cert_Accounting_Contact__c="")],
        contacts=[contact],
    )

    row = result.rows[0]
    assert row["certification_resolution_action"] == "create_contact"
    assert "new contact will need to be created" in row["certification_warning"]
    assert row["accounting_resolution_action"] == "update_contact"
    assert "no existing Accounting role contact" in row["accounting_warning"]


def test_writer_publishes_csv_atomically_and_repeated_runs_are_independent(tmp_path):
    rows = [{column: "" for column in CSV_COLUMNS}]
    now = datetime(2026, 7, 17, 12, 30, tzinfo=UTC)

    first = write_staged_profile_updates(rows, tmp_path, now=now)
    second = write_staged_profile_updates(rows, tmp_path, now=now)

    assert first != second
    assert first.name == "2026-07-17T12-30-00Z"
    assert second.name == "2026-07-17T12-30-00Z-01"
    assert not list(tmp_path.glob(".*.tmp"))
    assert (first / "profile_updates.csv").read_bytes() == (
        second / "profile_updates.csv"
    ).read_bytes()
    with (first / "profile_updates.csv").open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        assert reader.fieldnames == CSV_COLUMNS
        assert "has_contact_derived_values" in reader.fieldnames
        assert "has_no_update_content" in reader.fieldnames
        assert list(reader) == rows


def test_writer_removes_temporary_output_after_failure(monkeypatch, tmp_path):
    from aisc_salesforce import stage_profile_updates

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(stage_profile_updates, "_write_profile_updates_csv", fail)

    with pytest.raises(OSError, match="disk full"):
        write_staged_profile_updates([], tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_companion_outputs_group_people_keep_roles_and_csv_schema(tmp_path):
    record = submission(
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
        Cert_Email__c="alex.smith@example.com",
        Principal_First_Name__c="Alex",
        Principal_Last_Name__c="Smith",
        Principal_Email__c="alexsmith@example.com",
    )
    result, client = stage([record], accounts=[account(ParentId="")])

    person = next(
        item
        for item in result.companion_rows["proposed_people.csv"]
        if json.loads(item["source_roles"])
    )
    assert json.loads(person["source_roles"]) == ["certification", "principal"]
    assignments = result.companion_rows["role_assignments.csv"]
    assert [
        item["role"]
        for item in assignments
        if item["assignment_status"] == "proposed_change"
    ] == [
        "certification",
        "principal",
    ]
    assert all(
        item["proposed_person_id"] == person["person_id"]
        for item in assignments
        if item["role"] in {"certification", "principal"}
    )
    assert len([query for query in client.queries if query[0] == "Contact"]) == 1

    folder = write_staged_profile_updates(
        result.rows, tmp_path, companion_rows=result.companion_rows
    )
    with (folder / "profile_updates.csv").open(newline="", encoding="utf-8") as source:
        assert csv.DictReader(source).fieldnames == CSV_COLUMNS
    for filename, columns in (
        ("accounts.csv", "field_api_name"),
        ("existing_contacts.csv", "contact_id"),
        ("proposed_people.csv", "person_id"),
        ("role_assignments.csv", "proposed_person_id"),
        ("identity_warnings.csv", "warning_type"),
    ):
        with (folder / filename).open(newline="", encoding="utf-8") as source:
            assert columns in csv.DictReader(source).fieldnames


def test_companion_csv_headers_match_every_generated_row(tmp_path):
    result, _ = stage(
        [submission()],
        accounts=[account()],
        contacts=[
            {
                "Id": "contact-existing",
                "AccountId": "account-1",
                "FirstName": "Alex",
                "LastName": "Smith",
                "Title": "CWI",
                "Email": "alex@example.com",
                "Phone": "312-555-0100",
            }
        ],
    )

    assert len(CSV_COLUMNS) == 93
    folder = write_staged_profile_updates(
        result.rows, tmp_path, companion_rows=result.companion_rows
    )
    for filename, rows in result.companion_rows.items():
        with (folder / filename).open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            headers = reader.fieldnames
            assert headers is not None
            assert len(headers) == len(set(headers)), filename
            assert all(set(row) == set(headers) for row in rows), filename
            assert list(reader) == rows


def test_companion_role_change_can_reuse_contact_without_personal_field_changes():
    existing = {
        "Id": "contact-new-role",
        "AccountId": "account-1",
        "FirstName": "Alex",
        "LastName": "Smith",
        "Email": "alex@example.com",
        "Phone": "312.555.0100",
    }
    record = submission(
        Cert_Email__c="alex@example.com",
    )
    result, _ = stage(
        [record],
        accounts=[account(Cert_Certification_Contact__c="")],
        contacts=[existing],
    )

    person = next(
        item
        for item in result.companion_rows["proposed_people.csv"]
        if "certification" in json.loads(item["source_roles"])
    )
    assignment = next(
        row
        for row in result.companion_rows["role_assignments.csv"]
        if row["role"] == "certification"
    )
    assert person["selected_contact_id"] == "contact-new-role"
    assert person["first_name_source"] == "existing"
    assert assignment["proposed_contact_id"] == "contact-new-role"
    assert assignment["assignment_status"] == "proposed_change"


def test_companion_outputs_preserve_existing_roles_and_flag_new_contact():
    record = submission(
        Cert_First_Name__c="New",
        Cert_Last_Name__c="Person",
        Cert_Email__c="new.person@example.com",
    )
    result, _ = stage(
        [record],
        accounts=[account(Cert_Principal_Contact__c="keep-principal")],
    )
    assignments = result.companion_rows["role_assignments.csv"]
    principal = next(row for row in assignments if row["role"] == "principal")
    certification = next(row for row in assignments if row["role"] == "certification")
    assert principal["current_contact_id"] == "keep-principal"
    assert principal["assignment_status"] == "not_submitted"
    assert certification["proposed_contact_id"] == ""
    assert certification["proposed_person_id"]
    assert certification["assignment_status"] == "proposed_change"


def test_companion_outputs_flag_conflicting_person_fields_and_ambiguous_identity():
    conflicting = submission(
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
        Cert_Email__c="alex@example.com",
        Principal_First_Name__c="Alexander",
        Principal_Last_Name__c="Smith",
        Principal_Email__c="alex@example.com",
    )
    duplicate_contacts = [
        {
            "Id": contact_id,
            "AccountId": "account-1",
            "FirstName": first_name,
            "LastName": "Smith",
            "Email": "alex@example.com",
        }
        for contact_id, first_name in (("contact-a", "Alex"), ("contact-b", "Alex"))
    ]
    result, _ = stage(
        [conflicting], accounts=[account(ParentId="")], contacts=duplicate_contacts
    )

    person = next(
        item
        for item in result.companion_rows["proposed_people.csv"]
        if "certification" in json.loads(item["source_roles"])
    )
    assert person["first_name_source"] == "conflicting_submissions"
    assert person["proposed_first_name"] == ""
    warnings = result.companion_rows["identity_warnings.csv"]
    assert any(
        row["warning_type"] == "conflicting_submitted_values" for row in warnings
    )
    assert any(
        row["resolution_classification"] == "ambiguous"
        and json.loads(row["candidate_contact_ids"]) == ["contact-a", "contact-b"]
        for row in warnings
    )
    certification = next(
        row
        for row in result.companion_rows["role_assignments.csv"]
        if row["role"] == "certification"
    )
    assert certification["assignment_status"] == "unresolved"


def test_companion_assignment_is_unchanged_when_existing_role_contact_is_submitted():
    record = submission(
        Cert_First_Name__c="Alex",
        Cert_Last_Name__c="Smith",
        Cert_Email__c="alex@example.com",
    )
    contact = {
        "Id": "contact-cert",
        "AccountId": "account-1",
        "FirstName": "Alex",
        "LastName": "Smith",
        "Email": "alex@example.com",
    }
    result, _ = stage([record], accounts=[account(ParentId="")], contacts=[contact])

    assignment = next(
        row
        for row in result.companion_rows["role_assignments.csv"]
        if row["role"] == "certification"
    )
    assert assignment["current_contact_id"] == "contact-cert"
    assert assignment["proposed_contact_id"] == "contact-cert"
    assert assignment["assignment_status"] == "unchanged"


def test_companion_outputs_flag_parent_routing_and_address_fallbacks():
    record = submission(
        Revised_Facility_Street__c="9 New Street",
        Revised_Facility_City__c="",
        Revised_Facility_State__c="",
        Cert_First_Name__c="New",
        Cert_Last_Name__c="Contact",
        Cert_Email__c="new.contact@example.com",
    )
    children = [
        account(
            Id="child-a",
            ParentId="account-1",
            BillingStreet="1 Child St",
            Cert_Certification_Status__c="Certified",
        ),
        account(
            Id="child-b",
            ParentId="account-1",
            BillingStreet="2 Child St",
            Cert_Certification_Status__c="Certified",
        ),
    ]
    result, _ = stage([record], accounts=[account()], direct_children=children)

    addresses = result.companion_rows["accounts.csv"]
    city_rows = [row for row in addresses if row["field_api_name"] == "BillingCity"]
    assert city_rows
    parent_city = next(row for row in city_rows if row["account_id"] == "account-1")
    assert parent_city["value_source"] == "existing_fallback"
    assert parent_city["proposed_value"] == "Chicago"
    role_rows = result.companion_rows["role_assignments.csv"]
    assert {row["account_id"] for row in role_rows} == {"child-a", "child-b"}
    assert all(
        row["assignment_status"] == "requires_operator_review"
        and row["operator_review_required"] == "true"
        for row in role_rows
        if row["role"] == "certification"
    )


def test_companion_identity_warnings_retain_unresolved_account_and_case_ids():
    record = submission(
        Account__c="missing-account",
        Cert_First_Name__c="Avery",
        Cert_Last_Name__c="Person",
        Cert_Email__c="avery.person@example.com",
    )
    result, _ = stage([record], accounts=None, cases=[])

    assert json.loads(result.rows[0]["source_submission_ids"]) == ["submission-1"]

    warnings = result.companion_rows["identity_warnings.csv"]
    assert warnings
    assert all(row["staging_row_id"] == "submission-1" for row in warnings)
    assert all(row["account_id"] == "missing-account" for row in warnings)
    assert all(row["case_id"] == "" for row in warnings)
    assert any("could not be retrieved" in row["message"] for row in warnings)


def test_staging_records_case_and_key_update_metadata():
    record = submission(
        Type__c="Key Data",
        Revised_Company_Name__c="Acme Steel LLC",
    )

    result, client = stage([record], accounts=[account()])

    row = result.rows[0]
    assert row["case_id"] == "case-1"
    assert row["case_number"] == "00010001"
    assert row["case_match_status"] == "matched"
    assert row["has_key_updates"] == "true"
    assert row["earliest_key_update_date"] == record["CreatedDate"]
    case_query = next(query for query in client.queries if query[0] == "Case")
    assert "AccountId IN ('account-1')" in case_query[2]


def test_staging_retains_older_related_cases_as_prior_activity_references():
    matching_case = {
        "Id": "case-1",
        "CaseNumber": "00010001",
        "Subject": "Profile Update Received - PU-100",
        "Status": "Pending",
        "CreatedDate": "2026-07-15T15:00:00.000+0000",
        "AccountId": "account-1",
    }
    older_case = {
        **matching_case,
        "Id": "case-old",
        "CaseNumber": "00009999",
        "Subject": "AISC Profile Update for Acme Steel - PU-099 26-06-01",
        "Status": "Closed",
        "CreatedDate": "2026-06-01T15:00:00.000+0000",
    }

    result, _ = stage(
        [submission()],
        accounts=[account()],
        cases=[matching_case, older_case],
    )

    references = json.loads(result.rows[0]["prior_activity_references"])
    assert {reference["record_id"] for reference in references} == {
        "case-1",
        "case-old",
    }
    old_reference = next(
        reference for reference in references if reference["record_id"] == "case-old"
    )
    assert old_reference["status"] == "Closed"


def test_staging_matches_aisc_pairs_without_treating_dates_as_update_names():
    records = [
        submission(Name="PU-099"),
        submission(
            Id="submission-2",
            Name="PU-100",
            CreatedDate="2026-07-16T14:30:00.000+0000",
        ),
    ]
    aisc_case = {
        "Id": "case-1",
        "CaseNumber": "0001",
        "Subject": (
            "AISC Profile Update for Acme Steel - PU-099 26-07-01 / PU-100 26-07-15"
        ),
        "Status": "Pending",
        "CreatedDate": "2026-07-16T15:00:00.000+0000",
        "AccountId": "account-1",
    }

    result, _ = stage(records, accounts=[account()], cases=[aisc_case])

    assert result.rows[0]["case_match_status"] == "matched"
    assert result.rows[0]["case_id"] == "case-1"


def test_staging_profile_update_matching_is_exact_not_partial():
    aisc_case = {
        "Id": "case-1",
        "CaseNumber": "0001",
        "Subject": "AISC Profile Update for Acme Steel - PU-100 26-07-15",
        "Status": "Pending",
        "CreatedDate": "2026-07-15T15:00:00.000+0000",
        "AccountId": "account-1",
    }

    result, _ = stage(
        [submission(Name="PU-10")],
        accounts=[account()],
        cases=[aisc_case],
    )

    assert result.rows[0]["case_match_status"] == "missing"


def test_missing_or_ambiguous_case_match_is_a_blocking_warning():
    record = submission()

    missing, _ = stage([record], accounts=[account()], cases=[])
    assert missing.rows[0]["case_match_status"] == "missing"
    assert missing.rows[0]["case_id"] == ""
    assert "blocking" in missing.rows[0]["warnings"].lower()

    matching_case = {
        "Id": "case-1",
        "CaseNumber": "0001",
        "Subject": "Profile Update Received - PU-100",
        "Status": "Pending",
        "CreatedDate": "2026-07-15T15:00:00.000+0000",
        "AccountId": "account-1",
    }
    ambiguous, _ = stage(
        [record],
        accounts=[account()],
        cases=[matching_case, {**matching_case, "Id": "case-2"}],
    )
    assert ambiguous.rows[0]["case_match_status"] == "ambiguous"
    assert ambiguous.rows[0]["case_id"] == ""
    assert "blocking" in ambiguous.rows[0]["warnings"].lower()
