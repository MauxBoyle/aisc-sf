# Profile Update staging outputs

Each staging snapshot directory contains the spreadsheet-compatible
`profile_updates.csv` plus five review-oriented companion files. The main CSV
retains its established 93 columns. Companion files are generated from the same
read-only Salesforce records used to build that CSV; they do not make extra
Salesforce queries or writes.

`staging_row_id` is the ordered source submission IDs joined with `+`, such as
`a0P000000000001+a0P000000000002`. It links a companion row to one row in
`profile_updates.csv`. When several submissions are merged, the key identifies
the merged group rather than any single submission. It changes if group
membership/order changes and is not a permanent Salesforce identifier. The
separate `source_submission_ids` column retains the IDs as a JSON array.

All five files also include `case_id`, `case_number`, `account_id`,
`certification_id`, and `staging_row_id` where those associations are available.
Unavailable associations are blank. `identity_warnings.csv` retains unresolved
submission warnings even when Account or Case data could not be retrieved.

## Companion schemas

| File | Row meaning | Important columns |
| --- | --- | --- |
| `accounts.csv` | One current Account field for each Account selected by staging | `field_api_name`, `current_value`, `submitted_value`, `proposed_value`, `value_source` |
| `existing_contacts.csv` | One current Contact on an affected Account | `contact_id`, `first_name`, `last_name`, `title`, `email`, `phone`, `source_submission_ids` |
| `proposed_people.csv` | One resolved or proposed person, grouped across roles | `person_id`, `selected_contact_id`, `resolution_classification`, current/proposed first name, last name, title, email and phone, each proposed field with a source column, `source_roles` |
| `role_assignments.csv` | One supported role on one affected Account, including roles with no submission | `current_contact_id`, `proposed_contact_id`, `proposed_person_id`, `assignment_status`, `operator_review_required` |
| `identity_warnings.csv` | One staging, identity, or field-conflict warning | `warning_type`, `message`, `resolution_classification`, `selected_contact_id`, `candidate_contact_ids`, `source_roles` |

The exact companion columns, in order, are:

- `accounts.csv`: `staging_row_id`, `case_id`, `case_number`, `account_id`, `certification_id`, `field_api_name`, `current_value`, `submitted_value`, `proposed_value`, `value_source`, `source_submission_ids`.
- `existing_contacts.csv`: `staging_row_id`, `case_id`, `case_number`, `account_id`, `certification_id`, `contact_id`, `first_name`, `last_name`, `title`, `email`, `phone`, `source_submission_ids`.
- `proposed_people.csv`: `staging_row_id`, `case_id`, `case_number`, `account_id`, `certification_id`, `person_id`, `selected_contact_id`, `resolution_classification`, `current_first_name`, `proposed_first_name`, `first_name_source`, `current_last_name`, `proposed_last_name`, `last_name_source`, `current_title`, `proposed_title`, `title_source`, `current_email`, `proposed_email`, `email_source`, `current_phone`, `proposed_phone`, `phone_source`, `source_submission_ids`, `source_roles`.
- `role_assignments.csv`: `staging_row_id`, `case_id`, `case_number`, `account_id`, `certification_id`, `role`, `current_contact_id`, `proposed_contact_id`, `proposed_person_id`, `assignment_status`, `operator_review_required`, `source_submission_ids`.
- `identity_warnings.csv`: `staging_row_id`, `case_id`, `case_number`, `account_id`, `certification_id`, `person_id`, `warning_type`, `message`, `resolution_classification`, `selected_contact_id`, `candidate_contact_ids`, `source_submission_ids`, `source_roles`.

`value_source` in `accounts.csv` is `submitted`, `existing_fallback`, or
`not_submitted`. A partially submitted address can therefore show both
participant-provided components and current Account values used to fill blank
components. In `proposed_people.csv`, each field's source is `submitted`,
`existing`, `not_submitted`, or `conflicting_submissions`. Conflicting submitted
values are not collapsed into a false single proposal; they are listed as
identity warnings and the current Contact value, if any, remains visible.

Role assignment status values are `unchanged`, `proposed_change`, `unresolved`,
`not_submitted`, and `requires_operator_review`. A proposed person can have a
`person_id` without a Salesforce Contact ID when the current resolution suggests
a new Contact. When a parent submission has multiple qualifying child Accounts,
the role rows are marked `requires_operator_review`; staging does not guess
which child is the intended target.

## Synthetic sample

The sample below is illustrative and contains no Salesforce data. The other
companion files use the same keys to support spreadsheet lookups.

`accounts.csv`:

```csv
staging_row_id,case_id,case_number,account_id,certification_id,field_api_name,current_value,submitted_value,proposed_value,value_source,source_submission_ids
a0P000000000001,500000000000001,00010001,001000000000001,C-100,BillingCity,Chicago,,Chicago,existing_fallback,"[""a0P000000000001""]"
```

`existing_contacts.csv`:

```csv
staging_row_id,case_id,case_number,account_id,certification_id,contact_id,first_name,last_name,title,email,phone,source_submission_ids
a0P000000000001,500000000000001,00010001,001000000000001,C-100,003000000000001,Alex,Smith,CWI,alex@example.test,312.555.0100,"[""a0P000000000001""]"
```

`proposed_people.csv`:

```csv
staging_row_id,case_id,case_number,account_id,certification_id,person_id,selected_contact_id,resolution_classification,current_first_name,proposed_first_name,first_name_source,current_last_name,proposed_last_name,last_name_source,current_title,proposed_title,title_source,current_email,proposed_email,email_source,current_phone,proposed_phone,phone_source,source_submission_ids,source_roles
a0P000000000001,500000000000001,00010001,001000000000001,C-100,a0P000000000001:person:1,003000000000001,use_existing,Alex,Alex,existing,Smith,Smith,existing,CWI,Senior CWI,submitted,alex@example.test,alex@example.test,submitted,312.555.0100,312.555.0100,submitted,"[""a0P000000000001""]","[""certification"",""principal""]"
```

`role_assignments.csv`:

```csv
staging_row_id,case_id,case_number,account_id,certification_id,role,current_contact_id,proposed_contact_id,proposed_person_id,assignment_status,operator_review_required,source_submission_ids
a0P000000000001,500000000000001,00010001,001000000000001,C-100,certification,003000000000001,003000000000001,a0P000000000001:person:1,unchanged,false,"[""a0P000000000001""]"
```

`identity_warnings.csv`:

```csv
staging_row_id,case_id,case_number,account_id,certification_id,person_id,warning_type,message,resolution_classification,selected_contact_id,candidate_contact_ids,source_submission_ids,source_roles
a0P000000000001,500000000000001,00010001,001000000000001,C-100,a0P000000000001:person:1,identity_resolution,Contact identity needs operator review,ambiguous,,"[""003000000000001"",""003000000000002""]","[""a0P000000000001""]","[""certification""]"
```

## Spreadsheet joins

Import `profile_updates.csv` as an Excel table named `profile_updates` and a
companion file as a table named for that file, such as `existing_contacts`.
Every companion includes `source_submission_ids`, which has the same JSON-array
text as the corresponding main row. Use that value to bring a main CSV value
into a companion table; for example, add an `Account name` column to
`existing_contacts`:

```excel
=XLOOKUP([@source_submission_ids],profile_updates[source_submission_ids],profile_updates[account_name],"")
```

With older Excel, the equivalent lookup is:

```excel
=IFERROR(INDEX(profile_updates[account_name],MATCH([@source_submission_ids],profile_updates[source_submission_ids],0)),"")
```

For one-to-many review, filter a companion table by `staging_row_id`. For
example, if a selected main row's staging ID is in cell `A2`, this returns all
matching Account field rows in Excel 365:

```excel
=FILTER(accounts,accounts[staging_row_id]=A2,"No account rows")
```

A companion can contain several rows for one `staging_row_id` (for example,
multiple Contacts or Account fields). `XLOOKUP` and `INDEX`/`MATCH` return only
one matching main row; they do not list multiple companion matches. Use
`FILTER` to see all related companion rows.

These files are read-only staging artifacts. They are suitable for spreadsheet
review and structured consumption by future Python workflows; they do not
perform writeback or change the interactive review flow.

## Publish to Google Sheets

The `publish-profile-staging` command copies a complete snapshot to six
dedicated worksheets: `profile_updates.csv` to `StagedData`, `accounts.csv` to
`Accounts`, `existing_contacts.csv` to `ExistingContacts`,
`proposed_people.csv` to `ProposedPeople`, `role_assignments.csv` to
`RoleAssignments`, and `identity_warnings.csv` to `IdentityWarnings`. The
publisher checks that all six files can be read and that each CSV row matches
its header before it contacts Google. It includes each CSV header in the sheet
and reports data-row counts (excluding the header).

Configure the spreadsheet and exact staging snapshot directory in `.env`:

```dotenv
GOOGLE_SHEETS_SPREADSHEET_ID=your-spreadsheet-id
PROFILE_STAGING_DIR=staged_profile_updates/2026-12-09T12-00-00Z
```

The directory must be the timestamped snapshot folder containing the six CSVs,
not the parent `staged_profile_updates` directory. The matching CLI options
`--spreadsheet-id` and `--staging-dir` take precedence over the environment
values. The spreadsheet must already contain the six
mapped worksheets and a `Metadata` worksheet. Existing source cells are
replaced and trailing rows from an earlier, larger dataset are cleared. Other
worksheets and cells outside each CSV's columns are not included in the update.
Cells are sent as literal text, so leading zeros and strings beginning with
`=` remain text. One Google Sheets batch request applies all six datasets and
the metadata together; a rejected batch does not record a successful run.

The `Metadata` worksheet records `source_snapshot_utc` (from the timestamped
staging folder name), `last_successful_publication_utc`, the staging directory,
and the data-row count for each CSV. The same rows are overwritten on a later
successful publication. Keep that worksheet dedicated to publication metadata
in columns A and B.

Google OAuth files belong outside this repository, under
`~/.config/aisc-google/`:

- `credentials.json` is a Google OAuth client file with `client_id` and
  `client_secret` under an `installed` or `web` object (or at the top level).
- `token.json` contains a `refresh_token`. The publisher refreshes an expired
  access token without opening a browser and saves the refreshed token back to
  this file. Obtain the initial refresh token once through the approved Google
  OAuth consent process before unattended runs.

Run the publisher for a particular timestamped staging folder with:

```bash
uv run aisc_salesforce publish-profile-staging \
  --spreadsheet-id YOUR_SPREADSHEET_ID \
  --staging-dir staged_profile_updates/2026-12-09T12-00-00Z
```

To run the existing Case preparation, staging, and publication commands in an
unattended shell sequence, capture the exact directory printed by the successful
staging command. `profile-updates` returns `0` when records completed or were
deferred for manual follow-up, and returns `1` for setup, Salesforce retrieval,
or unclassified processing failures. `set -euo pipefail` lets the sequence
continue after recoverable exceptions and stops it on fatal command or
publication failures. The publisher receives the directory printed by this
run, so it cannot fall back to an older folder after a staging failure:

```bash
set -euo pipefail
uv run aisc_salesforce profile-updates
stage_output=$(uv run aisc_salesforce stage-profile-updates)
staging_dir=$(printf '%s\n' "$stage_output" | sed -n 's/^staging directory: //p')
test -n "$staging_dir"
uv run aisc_salesforce publish-profile-staging --staging-dir "$staging_dir"
```

The staging command reports this directory only after the complete snapshot is
written. The publisher also records that snapshot's timestamp alongside the
successful publication timestamp. The command prints a success line and one
count per dataset, or an actionable error and a non-zero exit status.
