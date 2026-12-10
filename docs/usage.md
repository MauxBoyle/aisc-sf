# Usage

## Find Yoshki smart logo users

Run this operator workflow from the repository root after configuring
`SF_CLIENT_ID` and `SF_CLIENT_SECRET` in `.env` (and optionally
`SF_LOGIN_URL` for a sandbox):

```bash
uv run python scripts/find_yoshki_smart_logo_users.py
```

The command uses Salesforce GET/query calls only. It selects Accounts whose
`Cert_Certification_Status__c` is `Certified`, `Dropped`, or `Initials`, then
checks each Account's Website for either retired snippet, `55879r` or `55170r`.
Matched Accounts appear once even if both snippets are present. The CSV includes
Account Name, Certification Status, Website, Certification Contact Email, and
Principal Contact Email, in that order. Missing contacts or emails are blank.

The output is `yoshki_users.csv` in the current repository directory. Site
failures, including missing websites, are printed while the remaining Accounts
continue to be scanned. The CSV may contain contact information, is ignored by
Git, and must not be committed.

## Installation

Clone the repository and install dependencies:

```bash
uv sync
```

## Configuration

Copy the environment template and fill in the Salesforce values:

```bash
cp .env.example .env
```

| Variable | Required | Description |
|---|---:|---|
| `SF_CLIENT_ID` | Yes | Salesforce Connected App client ID |
| `SF_CLIENT_SECRET` | Yes | Salesforce Connected App secret |
| `CERTIFICATION_QUEUE_ID` | For profile updates | Owner ID for Profile Update Cases |
| `PRIMARY_RESPONDER_ID` | For profile updates | Primary Responder ID for Profile Update Cases |
| `PARTICIPANT_PROFILE_ID` | For user-sync check | Participant Profile ID |
| `PARTICIPANT_PRINCIPAL_PROFILE_ID` | For user-sync check | Participant Principal Profile ID |
| `PARTICIPANT_AP_PROFILE_ID` | For user-sync check | Participant AP Profile ID |
| `PARTICIPANT_QC_PROFILE_ID` | For user-sync check | Participant QC Profile ID |
| `PARTICIPANT_RAS_PROFILE_ID` | For user-sync check | Participant RAS Profile ID |
| `SF_LOGIN_URL` | No | Salesforce org URL or complete OAuth token URL |

The CLI loads `.env` without replacing environment variables that are already
set.

## Local Salesforce audit trail

The shared Salesforce client records each REST operation in repository-local
JSON Lines files at `.audit/salesforce/salesforce-audit-YYYY-MM-DD.jsonl`.
Each line is one metadata-only event with a UTC `timestamp`, a process-wide
`run_id`, safe `caller`, `operation`, `http_method`, `object_type`, and
`success`. Events include `record_id`, `record_count`, `http_status`,
`error_type`, and `error_code` only when those details are known.

The writer never records request or response values, access tokens, SOQL,
field lists, URLs, payloads, or Salesforce error messages. It rotates files
at the UTC day boundary and keeps the newest 30 daily files. If the local audit
directory cannot be written, the Salesforce operation still continues.

To diagnose a Salesforce flow, open any recent audit file, copy its `run_id`,
then search all files for it:

```bash
rg '"run_id": "<run-id>"' .audit/salesforce/
```

Events for that ID are the read/write sequence from one command invocation;
use `operation`, `http_method`, `record_id`, and `success` to follow it.

## Participant-drop intake

Open the participant-drop menu from the terminal:

```bash
uv run aisc_salesforce participant-drop
```

The first menu offers **Start a new withdrawal** and **Complete an existing
withdrawal**, in that order. Complete currently displays `Complete an existing
withdrawal is not implemented yet.` and exits successfully. Start continues to
the scenario menu (Unpaid Invoice, Withdrawal Request, CRG drop, or another
participant drop). Salesforce configuration is loaded and the connection is
created only after Start is selected.

Reference values are optional. An invoice reference is matched exactly against
`Cert_Invoice__c.Name`, a Withdrawal Request reference against
`Withdrawal_Request__c.Name`, and a CRG reference against `Cert_Audit__c.Name`.
Those records supply their Account lookup. The workflow does not use
Salesforce's built-in `Invoice` object; it uses the custom `Cert_Invoice__c`
object and its `Cert_Account__c` Account lookup.

When a reference does not resolve an Account, the command tries a normalized
Certification ID and then normalized partial company-name matches. A single
match proceeds automatically; multiple matches always require an explicit
choice.

Each intake has a withdrawal reason before it is recorded. Unpaid Invoice
starts with `#NonPayment`; press Enter to keep that default or choose
`#Economy`, `#Closed`, `#ROI`, `#NewOwner`, or `#BusModel` instead. CRG drop
automatically uses `#CRG`, so no reason menu is shown. Withdrawal Request and
Other participant drop require one of the five selectable reasons.
Type `cancel`, `c`, `q`, or `quit` at any prompt, including the reason menu, to
stop. Cancellation makes no Salesforce write; cancellation from the initial
menu also avoids a Salesforce connection. A completed intake posts exactly
`Withdrawal in progress: <scenario>.` to the selected Account's Chatter feed
and appends `M/D/YY Withdrawal: <hashtag> <reference>` to its
`Cert_Notes__c` Certification Notes field. The reference portion is omitted
when blank, and the workflow preserves existing note text. The selected reason
is available in the Python intake result for later work; this command does not
create or update `Certification_Withdrawal__c` records.

For later withdrawal completion-task creation, Withdrawal Request and Unpaid
Invoice use the next business day after the latest available certificate
expiration date. CRG drop and Other participant drop use the next weekday after
the current date and ignore certificate expirations. A Withdrawal Request or
Unpaid Invoice with no available certificate expiration uses the same
next-weekday fallback. Business days exclude weekends only; holidays are not
considered.

After a withdrawal is recorded, the terminal displays the due date for the
next step before the manual follow-up reminders, for example: `Due 12/31/26:
complete withdrawal for Industrial Fabricators (IN-28037)`.

## Participant user-provisioning Profile check

Run the read-only configuration check before using participant provisioning:

```bash
uv run aisc_salesforce check-user-sync-config
```

The command reads the five Salesforce `Profile` records configured above and
checks that each configured ID matches the application contract and that its
Salesforce `Name` is the expected participant Profile name. It does not create,
update, or delete Salesforce records or local files. It returns exit code `0`
when every Profile matches. Missing configuration, an incorrect ID, a missing
Profile, a name mismatch, authentication failure, or a Salesforce read failure
returns exit code `1`.

License validation is intentionally out of scope for now because the expected
external-user license value has not yet been defined.

## User reconciliation planner

Use the planner to inspect what a participant User would need for one Contact:

```bash
uv run aisc_salesforce reconcile-user CONTACT_ID
uv run aisc_salesforce reconcile-user CONTACT_ID --json
```

This is a read-only command: it authenticates and performs focused Salesforce
queries, but never creates, updates, or deletes a record. The regular output
is a short review summary. `--json` prints a stable, automation-friendly plan
with desired values, role assignments, linked Users, proposed changes,
blockers, and the active User's expected values for safe review.

To apply a reviewed update, save that JSON and use both `--plan` and `--apply`:

```bash
uv run aisc_salesforce reconcile-user CONTACT_ID --json > reviewed-plan.json
uv run aisc_salesforce reconcile-user CONTACT_ID --plan reviewed-plan.json --apply
```

Apply fetches Salesforce again and refuses stale, blocked, create, no-op, or
wrong-target plans. It only updates changed `ProfileId`, `FirstName`,
`LastName`, `Email`, and `Username` values for one active User. Every allowed
field is reported as `applied` or `skipped` in `--json` output. Alias,
Community Nickname, localization, and inactive Users are never changed. When
Email or Username changes, the console report includes a
`login_identity_changed` event. The application does not suppress or duplicate
Salesforce's own User identity emails; see [Salesforce's editing User
guidance](https://help.salesforce.com/s/articleView?id=sf.users_edit_considerations.htm&language=en_US&release=236.19.0&type=5).

The Contact is the source of the desired `ContactId`, name, email, and mailing
address values. Its trimmed, lowercased Email is also the desired `Username`.
An empty or invalid email, incomplete Contact source data, no qualifying role,
invalid participant Profile configuration, a Profile name mismatch, a username
owned by another User (active or inactive), or more than one active linked User
is a blocker. The planner describes a create when no active User is linked and
field-by-field changes when exactly one is linked, but it never carries out
either proposal. Inactive linked Users are shown as conflict-only records and
are never update targets.

## Developer rule: use the Salesforce enum catalog

When adding or changing code that uses a Salesforce **picklist** value, use
the matching `StrEnum` from `aisc_salesforce.salesforce_enums` instead of
putting the value in quotes in the script. This applies to values used in
SOQL filters, Python comparisons, and payloads sent to Salesforce.

```python
from .salesforce_enums import CaseStatus

# Good: one named, reusable definition of the Salesforce value.
where = f"Status = '{CaseStatus.PENDING}'"
payload = {"Status": CaseStatus.CLOSED}

# Avoid: a second, easy-to-mistype copy of the Salesforce value.
where = "Status = 'Pending'"
```

If Salesforce has a picklist field that is not yet cataloged:

1. Add a clearly named member to the appropriate enum in
   `src/aisc_salesforce/salesforce_enums.py`.
2. Add the `(object_name, field_name)` entry to `SALESFORCE_ENUMS` so the
   audit can check it.
3. Use that enum member in the workflow and add or update a focused test.
4. Run `uv run pytest` and, when Salesforce credentials are available,
   `uv run aisc_salesforce audit-picklist-enums`.

This rule is for Salesforce picklist values, such as `"Pending"` or
`"Participant Portal"`. Field API names (such as `"Status"`) and ordinary
display text are not picklist values, so they do not belong in this catalog.

## Picklist enum audit command

Run the manual, read-only audit with the standard Salesforce credentials:

```bash
uv run aisc_salesforce audit-picklist-enums
```

No additional configuration is required. The command combines fields selected
by the schema dictionary with fields read by the application, Profile Update,
staging, processing, and Case-rename workflows. It uses Salesforce REST
Describe metadata to keep only fields whose type is `picklist` or
`multipicklist`. Relationship fields are checked on the object that owns them;
for example, `Account.Cert_Certification_Status__c` is audited as an Account
field.

For each matching field, the command reads ordinary records whose
`LastModifiedDate` is at or after the current UTC instant moved back two
calendar years. Salesforce field-history objects, such as `AccountHistory` and
custom `__History` objects, do not have `LastModifiedDate`, so their immutable
entries use `CreatedDate` instead. The month, day, and time are preserved. A
February 29 cutoff becomes February 28 when the target year is not a leap year.
Multi-select values are split on Salesforce's semicolon separator, and all
values are compared to Python enum values exactly, including capitalization.

Example findings:

```text
Picklist enum audit (audit window starts 2024-07-24T15:30:00Z):
Case:
  Status:
    - Unexpected Status
  Custom_Field__c [no enum catalog]:
    - Existing Value
Audit complete. Missing and uncataloged values are informational; no Salesforce data was changed.
```

A normal field heading means the listed values are missing from that field's
Python enum. `[no enum catalog]` means the project has no enum for the field, so
all nonempty values observed in the two-year window are listed. Null and empty
values are ignored. A clean audit prints a clear `no missing values found`
message.

Missing or uncataloged values are informational, so the command returns exit
code `0`. Authentication, Describe metadata, and Salesforce query failures
print `Picklist enum audit failed: ...` and return exit code `1`. The command
does not create a report file and never creates or updates Salesforce records.
REST Describe is used because this audit checks values actually stored in
recent records, rather than all record-type-specific choices an administrator
may currently offer. Salesforce describes the distinction in its
[Object Metadata reference](https://developer.salesforce.com/docs/platform/graphql/guide/query-objectinfo.html).

## Snapshot command

```bash
uv run aisc_salesforce snapshot
uv run aisc_salesforce snapshot --output-dir /secure/snapshot-location
```

## Monthly snapshot reminder command

`monthly-snapshot-reminder` provides the monthly checklist for 15 manually run
Salesforce, iMIS, and Tableau reports. It does not download reports, connect to
their source systems, upload to Google Drive, or create report files. Every
report starts as `Not Run` in this release.

Preview the plain-text email first. Preview mode does not read `.env` or send
email:

```bash
uv run aisc_salesforce monthly-snapshot-reminder
uv run aisc_salesforce monthly-snapshot-reminder --run-date 2026-09-30
```

The default date is today in the `America/Chicago` time zone. `--run-date`
accepts an ISO calendar date (`YYYY-MM-DD`) for a rerun and substitutes its
`YYMMDD` value into every expected filename. In particular,
`Applications_allStatus_YYMMDD` intentionally has no file extension.

To send, add a Gmail address and a Gmail App Password to the private `.env`
file:

```text
EMAIL_USERNAME=sender@example.org
EMAIL_APP_PASSWORD=your-gmail-app-password
```

Use a Gmail App Password, not the account's usual sign-in password. First test
delivery only to the sender, then send the live reminder:

```bash
uv run --env-file .env aisc_salesforce monthly-snapshot-reminder --send --test
uv run --env-file .env aisc_salesforce monthly-snapshot-reminder --send
```

`--test` requires `--send` and delivers only to `EMAIL_USERNAME`. A normal
send uses `config/monthly_snapshot_recipients.txt`. The file accepts one valid
email address per line; blank lines and lines beginning with `#` are ignored,
and duplicate addresses are sent only once. The sender receives a private BCC
copy on normal sends. Gmail is contacted with encrypted SMTP on port 465 and a
30-second timeout. A delivery failure reports only a generic message, which
keeps credentials and provider responses out of scheduler logs.

### Windows Task Scheduler

Create a task that runs monthly at the desired time. Set **Program/script** to
the path for `uv` (for example, `C:\\Users\\you\\.local\\bin\\uv.exe`), set
**Add arguments** to:

```text
run --env-file .env aisc_salesforce monthly-snapshot-reminder --send
```

Set **Start in** to this repository's folder. This matters because the command
reads `.env` and `config/monthly_snapshot_recipients.txt` relative to that
folder. Run the preview and `--test` command manually before enabling the live
task.

## Application snapshot command

Generate an on-demand, read-only cross-tab of qualifying Application Cases:

```bash
uv run aisc_salesforce application-snapshot
uv run aisc_salesforce application-snapshot \
  --output-dir /secure/application-reports
```

The command uses Salesforce's
[REST Query resource](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_query.htm)
and [SOQL relationship fields](https://developer.salesforce.com/docs/atlas.en-us.soql_sosl.meta/soql_sosl/sforce_api_calls_soql_relationships.htm)
to read Case and parent Account values. It separately reads the minimal Audit
fields and follows every Salesforce query page. It does not write to
Salesforce.

### Output

The default CSV path is:

```text
application_snapshots/YYYY-MM-DDTHH-MM-SSZ/application_snapshot.csv
```

A second run in the same UTC second receives a numeric folder suffix, starting
with `-01`. Publication is atomic: the complete CSV is written in a temporary
directory before the report folder appears. A failed run removes the temporary
data.

The CSV columns are:

```text
application_stage,domestic_regular,domestic_expedited,international_regular
```

These six rows always appear first and in order, even when every count is zero:

1. Initial Review
2. Eligibility Review
3. Doc Audit
4. Awaiting Audit Assignment
5. Awaiting Audit
6. Awaiting CRG Decision

Unexpected stages remain separate, are appended alphabetically, and produce
one non-fatal console warning listing their labels and counts.

### Filters and classifications

A Case is counted once when all of these rules pass:

- The parent Account's `Cert_Certification_Status__c` is exactly `Initials`.
- `Cert_Stage__c` is not `Cancel`; null remains eligible.
- `Cert_Is_this_a_scope_change__c` is not `Yes`; null remains eligible.
- The Case record type is Fabricator Application, Erector Application, or
  International Application.

For each qualifying Case, Canceled or Withdrawn Audits are invalid. An Audit
must also have been created on or after its Case's `CreatedDate`. Additional,
Appeal, SA-NYC, and Preassessment Audit types are also invalid. Null Audit
status and type values remain valid. The newest matching valid Audit is selected
by `Cert_Audit_Date__c`, falling back to the date portion of `CreatedDate`. A
tie is resolved by the full `CreatedDate`, then Salesforce Audit ID.

`BillingCountry == "United States"` means Domestic. Only the Boolean value
`true` makes a Domestic Case Expedited; other Domestic Cases are Regular.
Every other or missing country is International Regular.

Stage decisions use this order:

1. A Doc Audit Case with a related Audit date becomes `Awaiting Audit` when the
   date is today or in the future, or `Awaiting CRG Decision` when it is past.
2. A null or New Application Case stage becomes `Initial Review`.
3. Audit status Pending Acceptance becomes `Awaiting Audit Assignment`.
4. An ordinary Case stage has underscores replaced with spaces.
5. For Pending AuditAssignment, no related Audit, Reschedule in Progress, or a
   null audit date becomes `Awaiting Audit Assignment`.
6. A Pending AuditAssignment Audit date today or in the future becomes
   `Awaiting Audit`.
7. A past Pending AuditAssignment Audit date becomes `Awaiting CRG Decision`.

Today is evaluated as the current `America/Chicago` calendar date. A malformed
Salesforce date stops the report with a readable error rather than assigning
the wrong stage.

Successful runs print the output path and qualifying Case count. Authentication,
Salesforce, data-validation, and file errors print
`Application snapshot failed: ...` and return exit code `1`.

!!! warning

    Application snapshots may contain sensitive operational counts. The
    default directory is ignored by Git. Keep custom output locations
    access-controlled, and do not commit or share these reports through
    unapproved channels.

## Profile Update command

Run one daily processing pass:

```bash
uv run aisc_salesforce profile-updates
```

The command evaluates eligible audits and submissions whose `Status__c` is
`New`. It creates or reuses Account-scoped Profile Update Cases, matches a
submission Contact by email when the match is unambiguous, and posts missing
Chatter messages.

Example output:

```text
Profile updates complete:
created: 2
reused: 1
skipped: 4
failed: 0
```

Exit code `0` means the run completed without failures. Exit code `1` means
configuration, Salesforce communication, or one or more records failed.

## Consolidate iMIS contacts command

Put the downloaded CSV files in `imis_contactbasic/` and run:

```bash
uv run aisc_salesforce consolidate-imis-contacts \
  --directory imis_contactbasic
```

`--directory` defaults to `imis_contactbasic`, so it may be omitted. A custom
secure directory is also supported.

### Dated files and outputs

Dates come from filenames, not modification times. Fresh exports must be named
`Full_CSContactBasic_YYMMDD.csv`, where `YY` means `20YY`. Previous combined
tables must be named `Combined_CSContactBasic_YYYYMMDD.csv`.

An initial run writes only the combined table. Once a combined table exists,
the fresh export date must be later, and the command writes all three files:

```text
Combined_CSContactBasic_YYYYMMDD.csv
Changed_CSContactBasic_YYYYMMDD.csv
New_CSContactBasic_YYYYMMDD.csv
```

The changed and new files always receive headers, even when they contain no
rows. An existing target stops the run instead of being overwritten. A failed
write removes temporary files and any output started by that run.

### CSV and merge rules

Every selected input must contain exactly these columns, in any order:

```text
City, Company, Full Name, iMIS Id, Member Type, State Province,
Company ID, Company Member Type, Date Added, Email, Is Company, Is Member,
Join Date, Major Key, Member Status, Status, Category, Last Updated,
Full Address, Country, Website
```

CSV values are kept as text. Leading zeroes in `iMIS Id`, `Company ID`, and
`Major Key` are not removed. IDs and other fields use exact comparison;
capitalization, spaces, and blank values are meaningful differences.

The combined file keeps the previous row order. A matching fresh row replaces
the previous row in place, contacts found only in the previous table remain,
and new contacts are appended in fresh-export order. Changed and new reports
also follow fresh-export order and contain complete fresh rows.

Blank or whitespace-only IDs are skipped, and the warning shows the filename
and CSV row number. When a selected input repeats a nonblank ID, every row with
that ID is omitted from that input. A duplicated fresh ID leaves a valid row
from the previous combined table unchanged.

!!! warning

    iMIS input and output files contain personal data. The usual directory and
    filename patterns are ignored by Git, including in custom directories.
    Keep these files uncommitted and in an access-controlled location, and
    share them only through approved secure channels.

### Case subject grammar and duplicate handling

New received Cases and Expected Cases converted after a submission use:

```text
AISC Profile Update for {Account Name} - {Profile Update} {YY-MM-DD}
```

Example:

```text
AISC Profile Update for Acme Steel - PU-100 26-07-20
```

Every combined Case stores an ordered Profile Update/date pair for each
submission:

```text
AISC Profile Update for Acme Steel - PU-099 26-07-01 / PU-100 26-07-15
```

The date beside each identifier is that submission's received date. Matching
trims whitespace, ignores letter case, and compares the complete identifier.
For example, `pu-100` matches `PU-100`, but `PU-10` and `PU-1000` do not.

The daily automation and staging workflow recognize both the AISC grammar and
legacy subjects containing `Profile Update Received`. When an Account-scoped
AISC Case already contains the exact identifier, the daily automation
immediately reports the submission as skipped. It does not query or post
Chatter for that duplicate.

When recurring automation reuses a legacy received Case, it keeps the old
subject format. A missing Chatter summary can therefore still be added on a
retry without silently normalizing legacy Cases outside the correction window.

## Scheduling and retries

Use cron, Windows Task Scheduler, or another external scheduler to call the
command daily. For example:

```cron
0 2 * * * cd /path/to/aisc-sf && uv run aisc_salesforce profile-updates
```

Retries are safe: the service uses the Account, Case Subject, Profile Update
name, and exact Chatter text to recognize completed work. If a run stops after
one Chatter post, the next run posts only the missing message.

The project does not install or manage a scheduler itself.

## Rename Profile Update Cases command

Use the one-time command to correct recently created legacy Case subjects. The
safe default is preview mode:

```bash
uv run aisc_salesforce rename-profile-update-cases
```

Preview mode authenticates and queries Salesforce but does not update a Case.
It prints each proposal in this form:

```text
00012345: would update: 2026-07-15: Profile Update Received for Acme Steel - PU-100 -> AISC Profile Update for Acme Steel - PU-100 26-07-15
```

After reviewing the preview, `--apply` is the only option that enables writes:

```bash
uv run aisc_salesforce rename-profile-update-cases --apply
```

Apply mode sends a PATCH containing only `Subject`; omitted Case fields are not
changed. See Salesforce's
[record-update guidance](https://developer.salesforce.com/docs/marketing/marketing-cloud-growth/guide/mc-manage-objects-update-rest.html).

## Fill SA-NYC Audit contacts command

Preview missing contact lookups on qualifying SA-NYC Audits (the default):

```bash
uv run aisc_salesforce fill-sa-nyc-audit-contacts
```

The command selects `SA-NYC` Audits created on or after the exact UTC instant
thirteen calendar months before the command starts, and only when the related
Account has `NY_Program_Participant__c = true`. If the earlier month lacks the
same day number, its final day is used. It first describes both `Cert_Audit__c`
and `Account`; if one of the required fields is missing or is not a Salesforce
reference field, it stops before querying or writing.

These lookups are filled only when the Audit value is blank:

- Principal: `Principal_Contact__c` from Account `Cert_Principal_Contact__c`
- AP: `AP_Contact__c` from Account `Cert_Accounting_Contact__c`
- QC: `QC_Contact__c` from Account `Cert_Marketing_Contact__c`
- New York: `New_York_Contact__c` from Account `Cert_Safety_Contact__c`

After reviewing the preview, pass `--apply` to allow writes:

```bash
uv run aisc_salesforce fill-sa-nyc-audit-contacts --apply
```

Apply mode sends at most one PATCH per eligible Audit. Its payload contains
only blank Audit roles with available Account contact IDs; populated and
unavailable roles are left untouched. A failed PATCH does not stop later
Audits. Each role result is printed, followed by qualifying, updated (or would
update), unavailable, and failed totals. The command returns nonzero only when
a PATCH fails, and it never creates or deletes Salesforce records.

### Correction window and parsing rules

The query covers seven `America/Chicago` calendar dates: today plus the six
preceding dates. The lower boundary is local midnight six dates ago, and the
exclusive upper boundary is the local midnight after today. Both boundaries
are converted to UTC for the SOQL `CreatedDate` comparison because Salesforce
stores date/time values in GMT. See Salesforce's
[date/time guidance](https://developer.salesforce.com/docs/atlas.en-us.formula_date_time_tipsheet.meta/formula_date_time_tipsheet).

These dated legacy prefixes are supported:

- `YYYY-MM-DD: Profile Update Received ...`
- `YYYY-MM-DD - Profile Update Received ...`
- `YY-MM-DD - Profile Update Received ...`

The embedded received date is required. It is used instead of the Case
`CreatedDate`, and a subject with several identifiers gives that same embedded
date to every identifier:

```text
26-07-15 - Profile Update Received for Acme Steel - PU-100 / PU-101
```

becomes:

```text
AISC Profile Update for Acme Steel - PU-100 26-07-15 / PU-101 26-07-15
```

An unparseable date, a missing date, or a corrected subject over Salesforce's
255-character Subject limit is skipped with a reason. The command does not
guess from `CreatedDate`.

### Output, failures, and reruns

Every Case receives an individual `would update`, `updated`, `skipped`, or
`failed` line. The final totals are:

```text
Rename profile update Cases complete:
matched: 3
would update: 2
skipped: 1
failed: 0
```

Apply mode prints `updated` instead of `would update`. It continues processing
after an individual Salesforce update fails so the remaining safe corrections
can finish. The command exits with code `1` if any update failed and `0`
otherwise.

Reruns are safe. The Salesforce query targets legacy `Profile Update Received`
subjects, while a successfully corrected subject begins with `AISC Profile
Update`; it will not be changed again. Legacy Cases outside the seven-date
window remain unchanged.

## Contact email audit command

Create a read-only CSV for reviewing every Salesforce Contact, including
Contacts with a blank Email field:

```bash
uv run aisc_salesforce audit-contact-emails
uv run aisc_salesforce audit-contact-emails --output /secure/contact-email-audit.csv
```

The default output is `reports/contact_email_audit.csv`. The command queries
only `Id`, `FirstName`, `MiddleName`, `LastName`, `Suffix`, and `Email`; it does
not create, update, or delete Salesforce records. Rows are sorted by Contact
ID and include the original Contact values plus `email_local_part`,
`email_domain`, `local_part_pattern`, `name_match_status`, `account_kind`,
`domain_kind`, `review_reason`, `duplicate_email_count`, and
`duplicate_email_contact_ids`. Multiple review reasons are separated with `|`.

`src/aisc_salesforce/data/email_name_variants.csv` has the exact headers
`canonical_name,variant`. Add one nickname relationship per row; names are
compared case-insensitively after accents, whitespace, dots, hyphens,
underscores, and apostrophes are normalized. `src/aisc_salesforce/data/consumer_email_domains.txt`
has one domain per line. Add an address provider there when it should be
classified as a consumer domain; any otherwise valid domain not in that file is
classified as an organization domain.

Only these local parts are recognized as role addresses: `ap`, `ar`,
`accounting`, `accounts_payable`, `billing`, `info`, `invoices`, `qa`, and
`qc`. `postmaster` and a local part beginning `verify-` are system addresses.
Those lists are deliberately narrow so ordinary personal addresses are not
silently relabeled.

The findings are review signals, not proof that a person owns an email address
or that it can receive mail. In particular, cultural name ordering, legal-name
changes, and nicknames absent from the configuration require a human decision.
Profile-update staging also writes these signals in its `email_assessments` JSON
column and adds warnings, but it does not change contact matching, approvals,
or automated Salesforce writes.

## Stage Profile Updates command

Create a read-only CSV of every New profile-change submission:

```bash
uv run aisc_salesforce stage-profile-updates
uv run aisc_salesforce stage-profile-updates \
  --output-dir /secure/staged-profile-updates
```

The default file location is:

```text
staged_profile_updates/YYYY-MM-DDTHH-MM-SSZ/profile_updates.csv
```

If two runs finish during the same UTC second, the later directory receives a
numeric suffix such as `-01`. Every run is independent and repeatable. The
command only queries Salesforce; it never creates or updates a record.

Example output:

```text
Staged profile updates complete: staged_profile_updates/2026-07-17T12-30-00Z/profile_updates.csv
staged rows: 7
warnings: 2
```

The warning count is the number of newline-separated warnings across all rows.
Exit code `0` means Salesforce was queried and the complete CSV was published.
Exit code `1` means configuration, Salesforce communication, or file writing
failed. A failed write leaves no partially published snapshot.

### Merge rules

Rows are grouped by Account ID plus a submitter-email comparison key. Email
values are trimmed and lowercased, and dots are removed from the local-part for
comparison on every domain. For example, `a.smith@example.com` and
`asmith@example.com` share a key. Submissions with different Account IDs or
comparison keys stay separate. Each submission with a blank email also stays
separate and receives a warning. A nonblank value that fails the basic email
structure check is preserved and warned about instead of being silently fixed.

Within a group, submissions are ordered by `CreatedDate` and `Id`. Later
nonblank values replace earlier values, while blank later values do not erase
earlier information. Comments and Other Personnel Notes are the exception:
every nonblank value is preserved, including repeated identical text, and
values are joined with `\n` in submission order. Source submission IDs and
names are retained as JSON arrays.

When at least one revised address component is present, the output contains all
five components. Missing submitted components are filled from the Account
billing address where possible.

### Shared Account-role mappings

`src/aisc_salesforce/account_roles.py` owns the submitted Salesforce fields and
Account lookup mappings shared by staging, interactive processing, and the
review queue. The Quality/QC role deliberately uses the
`Cert_Marketing_Contact__c` Account lookup field. The field's marketing name is
part of the existing Salesforce schema and does not mean the role should use a
different lookup.

### Submitted contact normalization

Staging canonicalizes only values submitted for the submitter and the five
Contact roles. It does this before role resolution, CSV projection, and
`contact_resolutions` JSON construction:

- Every email is trimmed and lowercased, including an invalid address that must
  remain available for human review.
- Submitter names, role first and last names, and role titles are trimmed and
  changed to Proper Case. Punctuation is preserved.
- Case-insensitive whole-token exceptions preserve these spellings: `CEO`,
  `CFO`, `COO`, `CTO`, `VP`, `HR`, `QA`, `QC`, `QMS`, `AISC`, `IT`, `ISO`, `AWS`,
  `API`, `AI`, `PhD`, `MBA`, `iOS`, `macOS`, `McDonald`, `MacKenzie`, and
  `O'Connor`.
- A recognizable ten-digit North American phone, optionally prefixed by `1` or
  `+1`, becomes `###.###.####`.
- An extension introduced by `x`, `ext`, `ext.`, `extension`, or `#` becomes
  ` x#`. Every extension digit is kept, including leading zeroes.
- Blank phones stay blank. International, malformed, partial, and otherwise
  unrecognized phones keep their submitted text after outer whitespace is
  trimmed.

Examples:

| Submitted | Staged |
|---|---|
| `ALEX.SMITH@Example.COM` | `alex.smith@example.com` |
| `jane mcdonald` | `Jane McDonald` |
| `chief qa officer` | `Chief QA Officer` |
| `+1 (312) 555-0100 ext. 123` | `312.555.0100 x123` |
| `+44 20 7946 0958` | `+44 20 7946 0958` |

Existing Salesforce Contact values are not normalized. Values copied from an
existing Contact to provide review context retain their Salesforce spelling
and formatting, and non-contact submission fields are unchanged. The staging
command is still query-only. During interactive processing, fresh submission
records are loaded as before and these same rules are applied to their contact
values before comparisons or proposals.

To add another capitalization exception, edit
`CONTACT_CASE_EXCEPTIONS` in
`src/aisc_salesforce/contact_normalization.py`. Add the desired canonical
spelling to that tuple and add a parameterized test case if the existing
all-exceptions test does not already cover the scenario. Do not add another
branch to the Proper Case algorithm: the lookup is automatically
case-insensitive and whole-token-only. Then run the focused normalization
tests and the full verification commands.

### CSV contract

Each row contains these groups of columns:

| Group | Columns |
|---|---|
| Source and dates | `source_submission_ids`, `source_submission_names`, `earliest_submission_date`, `latest_submission_date` |
| Account and submitter | `account_id`, `account_name`, `certification_id`, `submitter_name`, `submitter_email`, `submitter_phone` |
| Case context | `case_id`, `case_number`, `case_status`, `case_match_status`, `prior_activity_references` JSON list |
| Contact resolution | `contact_resolutions` JSON list |
| Notes and review | `comments`, `personnel_notes`, `has_contact_derived_values`, `has_no_update_content`, `has_warnings`, `warnings` |
| Key Data | `effective_date`, revised company name/owner, five revised address columns, and `key_answers` |
| Contact roles | Columns prefixed with `certification_`, `principal_`, `accounting_`, `quality_`, and `new_york_` |

`key_answers` contains eight labeled lines when a group has Key Data. Each role
contains its submitted name, title, email, and phone fields, followed by:

- `resolution_action`
- `salesforce_contact_id`
- `resolution_source`
- `source_submission_id`
- `source_role`
- `warning`

New York has no submitted title field. Completely blank roles have completely
blank role columns. The prefixed resolution columns are readable projections
kept for compatibility; `contact_resolutions` is the authoritative contract.

### Required participant Profile rules

`aisc_salesforce.required_profile_rules` is a pure Python rule engine for
selecting a participant Profile from Account-role assignments. It accepts an
`AccountRole`, Salesforce Account ID, and certification status for each
assignment, then returns a Profile decision and its ordered, deduplicated
causes. It performs no Salesforce reads or writes. A later orchestration layer
is responsible for obtaining assignments and using the result. `Certified` and
`Initials` assignments are eligible for Profile selection; `Initials` means the
Account is still an Applicant, so this eligibility does not by itself grant
Portal access. That layer can also pass
the IDs of Accounts in multi-account Families (Accounts with a parent, child,
or sibling). A qualifying assignment on one of those IDs has first priority and
selects Participant RAS. A standalone root Account does not qualify for this
override. When no qualifying assignment is in the supplied ID set, the usual
single-role, New York, and multiple-role rules apply unchanged.

Each JSON entry represents one distinct comparison key shared by any submitter
and role occurrences. It contains:

- `classification`: `use_existing`, `create_new`, `likely_typo`, or
  `ambiguous`
- `normalized_email` and `comparison_key`
- `sources`, identifying submitter and role occurrences
- `candidates` and `selected_contact`
- `reason`, `confidence`, and `warnings`
- `submitted`, containing the best available Contact details

Resolution actions are `update_contact` for an exact match or a title/phone
update, `change_email` for a new email applied to the Account's current role
contact, `use_submitted_contact` when another submitted role is the first exact
match, and `create_contact` when an unmatched submitted name describes a new
Contact. `use_submitted_contact` is a deferred, processor-reconciled role
action: a blank staged Contact ID remains reviewable while the shared submitted
Contact is resolved. Other missing Contact IDs and `create_contact` actions
come with a warning for human review. Resolution sources show whether the match
came from another submitted role, submitted data for a new Contact, an Account
Contact, a sibling Account Contact, or the Account's current role lookup.

These prefixed actions explain the read-only staging recommendation; they do
not override fresh identity resolution during processing. In particular,
`change_email` does not cause a valid submitted email to be written onto the
current role Contact automatically. The processing command resolves that email
as its own Contact identity first.

The target Account's **family accounts** are the target itself, its parent, and
its **sibling accounts** with the same parent. A root Account without a parent
has a family containing only itself. Contacts from this family are preferred.
One exact normalized or dot-insensitive family match can resolve directly.
Ties, matches mixed with external Accounts, generic/shared mailbox names,
differing domains, and weaker name-only evidence require operator review.

Name-derived local-parts use normalized first and last names and initials. A
trailing square-bracket suffix on a Salesforce Contact name is removed only
for comparison; the original Salesforce text stays in displays and audit
events. The only likely-typo rule is one insertion, deletion, substitution, or
adjacent transposition. Even that classification requires confirmation; the
resolver does not guess nicknames or use a broad fuzzy-score threshold.
Repeated occurrences with the same comparison key resolve once. When a Contact
is resolved, missing title and phone values are filled where possible.
`has_contact_derived_values` is `true` only when a nonblank title or phone was
actually copied from another submitted role or a Salesforce Contact.

`has_no_update_content` is `true` when the grouped raw submissions contain no
Key Data fields, role fields, Comments, or Other Personnel Notes. Account,
Case, certification, and submitter metadata do not count. `Type__c` also does
not count, so an exact `"Key Data"` submission with no update fields can have
both `has_key_updates=true` and `has_no_update_content=true`. Values filled from
an Account, another role, or a Salesforce Contact cannot turn the empty-content
flag off.

!!! warning

    The interactive processor validates the complete current CSV contract,
    including `contact_resolutions`, `has_contact_derived_values`, and
    `has_no_update_content`. It also inspects `has_warnings` and `warnings`
    before acting on a row. Generate a fresh CSV for each processing run rather
    than migrating an older staged file.

Case preparation adds `case_id`, `case_number`, `case_status`, and
`case_match_status`. A row is processable only when its match status is
`matched`. Missing and ambiguous Case matches are blocking warnings and are
never guessed. Case subjects are parsed with the same exact identifier rules as
daily automation, so the `YY-MM-DD` values in AISC subjects are not mistaken
for part of a Profile Update identifier.

Key Update metadata is explicit:

- `has_key_updates` is `true` only when at least one source has the exact
  Salesforce `Type__c` value `"Key Data"`. Case differences, surrounding
  spaces, `None`, and populated Key Data fields alone do not set it.
- `earliest_key_update_date` is the oldest such source `CreatedDate`.

Populated Key Data fields remain visible in their normal CSV columns and in
`key_answers` even when they do not set `has_key_updates`.

## Process Profile Updates command

### Interactive answer conventions

At each choice prompt, the command lists the accepted key and its meaning;
shortcuts appear beside the choice. Enter a listed key, label, or shortcut.
Answers are case-insensitive, and yes/no questions also accept `y` and `n`.
When a default is shown, press Enter to choose it. Invalid answers display a
message and repeat the same question; they do not advance the review.

Prompts that collect a value say `Enter text`, and pauses that only need an
acknowledgment say `Press Enter to continue`. For future company-name changes,
the command asks whether `f.k.a.` was added to the Salesforce Case. If yes, the
session records the existing `used` outcome and reminds the operator to remove
it after the first subsequent Audit Review changes from In Progress to
Completed.

### Blank submissions

For a Key Data submission marked as having no update content, review shows
Account History entries within six hours of the submission timestamp, including
the creator. It highlights whether Susan Thomas made a change in that window.
A matching change selects an acknowledgment for that submission; no match
selects a clarification request for it.
Clarification text comes from the submission comments or personnel notes, and
recipient addresses are listed once per distinct submitter. Send the prepared
email yourself and confirm whether it was sent. A declined or missing email
confirmation leaves the source Profile Update open and the Case Pending. The
selected response path and email confirmation are recorded in
`review_audit.jsonl`.

### Shared mailbox and departure checks

Before a recognized shared mailbox Contact's name is changed, processing looks
for every Account role that references the Contact. A failed lookup or a role
outside the current company's family leaves the Contact unchanged and records
an operator handoff. Review those relationships before retrying the Case.

When a shared mailbox has no submitted replacement name, its Contact is named
with the company as First Name and the mailbox purpose as Last Name (for
example, `Acme Steel` / `Quality`). Different names submitted for the same
email are handed off for clarification. A routine role replacement changes
only the submitted Account role. If the outgoing Contact still holds other
Account roles, review displays their names and confirms those links will stay
unchanged. The Contact's company association also stays intact. The replacement
itself still requires the normal separate role-link approval.

Clear departure statements in Comments or Other Personnel notes trigger a
separate review of the Contact's Account roles and company associations.
Conditional, uncertain, negated, or otherwise unclear departure wording asks
the reviewer to confirm whether a departure should be reviewed. A departure
statement never authorizes relationship changes: each proposed relationship
change requires its own review decision. The review-only handoff keeps the Case
Pending and records the relationships found, what remains to review, and the
next step in `review_audit.jsonl`. Existing role-assignment decisions continue
through the ordinary approval prompt.

Any held or partially completed item shows an immediate warning with the
remaining work, why it stopped, and the next action. The final handoff summary
and audit trail retain the same pending status and reason. Confirmed departures
create a Salesforce Note on the former Contact after an approved role link. The
note uses source Profile Update IDs as its retry key, so a retry does not create
the same note again. Participant response text says who replaces whom at a
shared address.

### Reviewer write and Flow check

Before retrying a failed batch, use the
[Profile Update write and Flow map](profile-update-write-flow-map.md) to check
which Salesforce writes already succeeded. Review `review_queue.json` and
`review_audit.jsonl` in that staging session, then refresh the Account, role
Contacts, Case, and source Profile Updates in Salesforce. A retry does not undo
earlier writes; already-current Account and role fields are skipped. If the
source Profile Update is still New, retry the same session after resolving the
recorded failure.

If the source is Closed but the Case is still Pending, inspect the Case and
response/provisioning results manually before closing it. The ordinary staging
query selects New submissions, so it will not automatically recover a Case
close failure after source closure. Do not reopen or reprocess a source solely
to force that Case transition.

The map lists the active Account-triggered Audit Flows and an anonymized
production example. The example's Audit contact fields have no available
field-history entries, so Flow execution is still an
[open verification step](profile-update-write-flow-map.md#anonymized-production-example-and-limits).
Ask a Salesforce administrator for read-only field history or a Flow/debug
trace before assigning Python responsibility for any Audit field. Confirm
whether historical Audits are intended to follow Account contact changes.

## Hosting, identity, secrets, and durable artifacts (issue #126)

**Selected target:** Google Cloud Run for the staff service, Identity-Aware
Proxy (IAP) with individual Google Workspace accounts for staff access, Secret
Manager for Salesforce credentials, Cloud Storage for session files, and Cloud
SQL for PostgreSQL for transactional decisions and case claims. Cloud Run can
require IAP directly, which protects all service URL paths; Cloud Run service
accounts can read only the required secrets and storage objects. Use a private
bucket with uniform bucket-level IAM access. See [Cloud Run IAP setup](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run),
[Cloud Run secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets),
and [Cloud Storage access control](https://docs.cloud.google.com/storage/docs/access-control).
Cloud SQL provides managed backups and can be configured for regional high
availability; choose backup retention and recovery objectives before launch
([backup overview](https://docs.cloud.google.com/sql/docs/postgres/backup-recovery/backups),
[high availability](https://docs.cloud.google.com/sql/docs/postgres/high-availability)).

The current review code stores resumable decisions and case claims in SQLite
and writes queue, audit, and response artifacts as local files. Those formats
are convenient locally but cannot be treated as durable Cloud Run storage. The
deployment design is Cloud Storage for queue, audit, and response files and
Cloud SQL for transactional decisions and case claims. Do not mount Cloud
Storage as a SQLite database. Keep local paths as the CLI default until the
storage adapters and PostgreSQL migration are implemented and tested. No
browser pages or deployment are included in this issue. See [Cloud Run to Cloud
SQL](https://docs.cloud.google.com/sql/docs/postgres/connect-instance-cloud-run)
for the supported service connection pattern.

**Access responsibilities:** Garrett gets routine review access for Cases and
related Profile Updates. The operator retains staging, administrative
configuration, storage and identity administration, recovery, and Garrett's
handoff work. Grant both people individual work accounts, and keep operator
cloud administration separate from day-to-day review. Configure IAP access for
Garrett and the operator individually or through approved staff groups; give
the Cloud Run service identity secret access only to the Salesforce secret it
needs. IAP is the selected staff login for a future browser service; it does not
by itself authenticate the current CLI.

**Salesforce attribution:** the CLI currently uses OAuth client credentials,
so Salesforce displays the configured Salesforce integration user as the native
author. This is not proof of the human reviewer. Review audit events now record
`reviewer_id`, `reviewer_provider`, and `reviewer_verified`; unverified CLI runs
write `unknown`, and those fields contain no access token, client secret, or
password. `ReviewerIdentity.verified(...)` is an internal handoff for a trusted
authentication adapter; no adapter is configured, so operators must not call
it with self-reported values. The current CLI remains unverified.

Before live use, the Salesforce administrator and operator must test in a
sandbox whether individual Salesforce sign-in can authorize required writes
and display Garrett as Salesforce's native author. If it cannot, approve a
dedicated integration user and record the authenticated human separately in
the audit and appropriate Salesforce Note/Chatter content. Also test Garrett's
routine scope and operator handoff/admin scope, artifact access boundaries,
persistence across a Cloud Run restart, and recovery from the selected backup.
Do not place Salesforce credentials in session files, review queues, audit
files, response files, or database artifact content.

**Open before live use:** implement the Cloud SQL and Cloud Storage adapters;
select a trusted CLI identity source; verify Salesforce native author and write
authorization in the sandbox; grant IAP and storage access to Garrett and the
operator; and document recovery/retention owners and procedures. The selected
services are a target design, not a deployed or sandbox-verified configuration.

Run staging, Case preparation, and interactive review as one convenience
command:

```bash
uv run aisc_salesforce process-profile-updates
uv run aisc_salesforce process-profile-updates \
  --output-dir /secure/staged-profile-updates
```

The same phases can be run separately:

```bash
uv run aisc_salesforce process-profile-updates stage \
  --output-dir /secure/staged-profile-updates
uv run aisc_salesforce process-profile-updates prepare \
  2026-08-04T15-30-00Z \
  --output-dir /secure/staged-profile-updates
uv run aisc_salesforce process-profile-updates review \
  2026-08-04T15-30-00Z \
  --output-dir /secure/staged-profile-updates
```

### Accessible terminal colors

On supported interactive terminals, only review semantics are colored:

| Meaning | Terminal color | Non-color label or context |
|---|---|---|
| Submitted values | Bright green | `Proposed value`, submission context, and existing field labels |
| Script-supplemented values or notes | Bright yellow | `Note` |
| Warnings and validation feedback | Bright red | `Warnings` and the complete feedback text |
| Response-email body | Bright blue | `Response email for ...` heading |

Headings, current Salesforce values, progress messages, and record counts are
neutral. The labels remain the primary meaning, so the workflow is readable
without color.

Use `--no-color` on the combined command or before/after any nested operation:

```bash
uv run aisc_salesforce process-profile-updates --no-color stage
uv run aisc_salesforce process-profile-updates prepare SESSION_ID --no-color
uv run aisc_salesforce process-profile-updates --no-color review SESSION_ID
```

Setting the standard `NO_COLOR` environment variable has the same effect.
Redirection, unsupported terminals, and custom `output_fn` callbacks fall back
to plain text automatically. The adapter uses Rich's
[Console](https://rich.readthedocs.io/en/stable/console.html) and
[theme styles](https://rich.readthedocs.io/en/stable/style.html) without parsing
markup, so brackets and other characters in submitted values stay literal.
Terminal styling is never written to `profile_updates.csv`,
`review_audit.jsonl`, `review_queue.json`, or `response_emails.txt`.

`stage` reads New submissions and publishes both `profile_updates.csv` and
`review_queue.json` through one temporary directory and one final rename. The
printed UTC timestamp folder name is the session ID. The final rename claims an
ID, so same-second collisions retry with `-01`, `-02`, and later suffixes
without replacing an existing published session. Publication finishes before
any Salesforce write, allowing a reviewer or TUI to inspect a stable queue.

File contents are flushed with `flush()` and `os.fsync()` on every supported
platform before they are published. On POSIX, the temporary and output
directories are also synced to make the rename metadata durable. Windows skips
that unsupported directory-handle operation while keeping the file flushes and
atomic rename. This assumes the temporary and output directories share a
filesystem: POSIX refuses to replace a non-empty destination directory, and
Windows refuses an existing destination.

`prepare SESSION_ID` loads and validates that saved session, then creates or
reuses Cases only for captured submissions that already have Accounts. It does
not repair blank Accounts. `review SESSION_ID` loads the saved CSV and queue,
repairs blank Accounts only among captured submissions, prepares newly possible
Cases, and refreshes the same session before interactive review. The Case step
includes a repaired submission only after a scoped Salesforce refresh confirms
that it now has an Account. A submission that arrives after `stage` is never
silently added.

The session ID must be the exact direct-child folder name printed by `stage`.
Absolute paths, separators, `..`, missing sessions, symlinked sessions or
artifacts, malformed CSVs, unsupported queue schemas, and mismatched CSV/queue
submission IDs fail before writes.

For blank Submission Accounts, review looks up Accounts using the submitted
Certification ID. One matching Account is linked automatically. Multiple
matches present typed choices with the Account Name and Certification ID; enter
the displayed number, or enter `P` for a different Certification ID. When the
submitted ID is missing or has no match, review requests a Certification ID to
find the Salesforce Account. Setup outcomes and source-submission references
survive the following refresh. A required setup failure marks the affected queue
item `failed` and stops before change review.

Sessions are safely resumable. Completed and blocked work stays durable;
interrupted, failed, `in_progress`, and `stopped_early` work resets to pending
only on explicit `prepare` or `review`. Completed Case batches are skipped,
unfinished batches begin with fresh Salesforce reads, audit entries append to
`review_audit.jsonl`, and an identical response-email block is not appended
twice. Reviewing a fully completed session succeeds as a no-op.

Review decisions are also recorded in `review_decisions.sqlite3` in the
session folder. The database stores each typed question before the reviewer
sees it and validates the answer against the question's allowed shape. In a
paused review, the saved answer is returned when the same question is reached
after a restart. Repeating the same answer submission is safe; a new submission
with a different idempotency key can update an answer when the reviewer changes
their decision. A process claims a Case while it is reviewing it, so a
second process cannot write to that Case at the same time. Claims are released
when processing exits the batch.

Other review interfaces can pause by constructing
`InteractiveProfileUpdateProcessor` with `pause_after_question=True`. The
processor raises `ReviewDecisionPending` after saving the question. Submit the
answer through `ReviewDecisionStore` using the same session folder, then rerun
review for that session; the processor refreshes Salesforce and replays submitted
answers in the same question order. The normal command line continues to ask
questions interactively through the same processor and database service.

SQLite coordinates processes that use the same database file. Keep the session
folder on storage that remains available after restart; a deployed multi-host
service will need a database location shared by its workers.

Progress messages appear around authentication, read-only preflight, queue and
CSV publication, Submission Account resolution, Case preparation, staging
refresh, and review startup.
Progress output belongs to the CLI workflow, while reviewer interactions cross
a separate typed `ReviewUI` boundary. The Account selection, including its
first-choice default, is represented by the same `ChoiceQuestion` used by other
review actions. The CLI adapter sends both kinds of output to the configured
terminal output function. Visual separators mark stages, Cases, staged rows,
individual Contact reviews, and response-email sections.

Before each staged-row continue prompt, review the read-only Profile Update
overview. It lists submitted role and Account values, staged context values,
and the current Account role Contacts. Supplemented context is labeled as such
and does not become a proposed write. Comments, Other Personnel Notes, and Key
Data answers are shown for context; detailed review decisions still control
which Salesforce fields are changed.

The overview also checks every freshly fetched source submission for an
incomplete submitter name or email, different names sharing a normalized email,
and an email-domain change for the same normalized local part. Each warning
names the source Profile Update and reason, so an earlier identity is visible
even when the combined CSV row contains only a later value. These are review
signals and do not by themselves block unrelated review decisions. Before a
newly created submitter Contact is linked to the Case, the reviewer must
explicitly verify the identity. Choosing no leaves the Case open and unlinked
for follow-up.

At the start of the Case review, the context lists submitters deduplicated by
trimmed, case-insensitive email address. Distinct names associated with the
same address are all shown. Include all listed parties when preparing the
participant email. During Case preparation, the submitter on the newest source
submission supplies the Case Contact; ties use the highest Salesforce ID. If
that submitter cannot be matched to one safe Contact, leave the Case Contact
unchanged and handle the identity as manual follow-up.

For another front end, implement `ReviewUI.display(event)` and
`ReviewUI.ask(question)`, then pass that object to
`InteractiveProfileUpdateProcessor`. Events include headings, notices, scalar
and mapping comparisons, Contact cards, validation feedback, and generated
response emails. A `ReviewQueueSnapshot` event carries the complete immutable
manifest; the CLI adapter turns it into a concise batch/pending/next summary.
Questions are deliberately split into choice, free-text, and
acknowledgement shapes, with matching answer dataclasses. A choice question
lists only allowed `ReviewChoice` values; for example, an incomplete Contact
does not include automatic creation. The processor still owns email and Contact
ID validation, Salesforce refreshes and writes, audit entries, and safe-stop or
interruption handling.

### Stable review queue contract

The JSON contract starts with `schema_version: 2` and has this hierarchy:

```text
manifest
└── batches[]
    └── rows[]
        └── changes[]
```

Every batch, row, and change includes an `id`, readable `label`, `status`,
`warnings`, and `blockers`. Changes also include their phase, source submission
and row IDs, Salesforce object/record/field reference, current value, proposed
value, and optional completed `outcome`. Batch and row references retain the
source Profile Updates, target Account and Case, affected direct child Accounts,
and related prior Case activity.
Only submissions captured as New by `stage` become work. Later refreshes query
those exact IDs so completed items remain auditable and newer submissions do not
enter the session. Older related records are context references, not queue
items.

IDs are deterministic UUID5 values. Their canonical input uses the item type,
Salesforce object context, sorted source submission IDs, target record or stable
target context, and field. Display labels are deliberately excluded. The JSON
also omits a run timestamp because the timestamped parent folder already records
run time. Rebuilding from unchanged input therefore produces the same IDs and
bytes.

Ordering uses these tie-breakers:

1. Batches with a Key Update strictly older than seven days come first.
2. Batches then use earliest submission, Account ID, Case ID, and stable ID.
3. Rows use earliest submission, sorted source submission IDs, and stable ID.
4. Changes use setup, Contact, Account, then role-link phase, followed by target
   identity, field, and stable ID.

The allowed statuses are `pending`, `in_progress`, `blocked`, `completed`,
`failed`, and `stopped_early`. Warnings are informational. A blocker prevents a
change from being selected automatically. Parent row and batch statuses are
recomputed after every child transition. `default_next_item_id` is always the
first unblocked change whose status is `pending`; it advances after completion
or becomes `null` when no reviewable pending change remains. Empty queues also
use `null`.

When a saved session is resumed, a batch whose only blockers are
`ambiguous_contact` and the dependent `unresolved_role_contact` is still
reviewable through the interactive Contact choices. Selecting an existing
Contact, creating one, or ignoring the entry uses the normal audited queue
transitions. Any additional blocker makes the entire batch non-reviewable: the
CLI displays its heading and each distinct blocker explanation, counts it as
pending, and performs no Salesforce reads or writes for that batch.

The file is replaced atomically, not edited in place. A snapshot is persisted
before and after each queue transition or Salesforce mutation and immediately
before each reviewer question. On a failure, interruption, or deliberate safe
stop, the last valid JSON remains readable with the affected item marked
`failed` or `stopped_early`. Consumers should accept fields added in later
schema-compatible releases and reject unsupported `schema_version` values.

### What the reviewer sees

At the beginning of each Case batch, the command fetches current Profile Update
data and displays Comments, Other Personnel notes, Key Update answers,
effective dates, and warnings once. Account History is limited to each source
submission day in `America/Chicago`; a local calendar day shared by several
rows is queried only once. Each history field, previous value, new value, and
timestamp is displayed before proposals begin. The fetched submissions are
then reused throughout that Case review.

Account name, company owner, and each billing-address component are separate
proposals. Effective date and the Key Update answers remain context unless
they map to one of those real Account fields.

For a changed company name or facility address with a future effective date,
review asks the operator to create a Notion task linked to the Case and confirm
that the task exists. Choose `no` to stop this Case review with the source
Profile Update still New and the Case Pending; create the task, then resume the
same session. The application records the confirmation in
the Case batch's `review_queue.json` outcomes and does not create or inspect the
Notion task itself. A saved confirmation is not asked again when that session
resumes.

The review also asks whether the operator used `f.k.a.` for a future company
name or `(pending address change)` for a future facility address. The answer is
saved in the same queue outcomes. When used, the handoff summary and audit
record carry the cleanup trigger: remove `f.k.a.` after the first subsequent
Audit Review changes from In Progress to Completed; remove `(pending address
change)` shortly after the scheduled auditor visit, without checking Audit
completion status. These cleanup reminders do not by themselves keep the Case
open. Before finishing, the review asks the operator to confirm that the
participant's future-change plan was sent. A `no` keeps the Case Pending and
records a retryable plan outcome; a later resume asks again. Once the plan has
been sent and no other work remains pending, the Case can close while notation
cleanup stays outstanding.

Before every staged CSV row, a heading shows its Account, submitter, and source
Profile Update names. When the matching CSV flag is `true`, the heading also
shows one or both of these lines:

- `Note: contact details were supplemented from available contact information.`
- `Note: this combined profile update has no submitted update content.`

The next prompt is a checkpoint:

| Checkpoint answer | Result |
|---|---|
| Enter, `C`, or `Continue` | Review the row |
| `Q` or `Quit` | Stop successfully before reviewing the row |

Checkpoint answers are case-insensitive. Continue is the default only at this
checkpoint. For a real change, choose an explicit decision:

Before each Contact or role decision, the review shows the current and proposed
values plus the Portal User outcome when it can be determined. New Contacts are
marked deferred until creation and role assignment. Existing active Users are
reused; an eligible role on a Certified Account can create access; an Applicant
Account defers access until certification. Salesforce is refreshed again after
the decision and immediately before an automatic write.

| Shortcut | Complete phrase | Result |
|---|---|---|
| `A` | `apply automatically` | Update Salesforce with the proposed value |
| `M` | `make manually` | Defer the field, then refetch and verify it during manual follow-up |
| `N` | `will not be made` | Record the rejection without a Salesforce data change |

Decision shortcuts and complete phrases are case-insensitive. The JSON Lines
audit always stores the complete phrase.

An already-current value is an audited no-op. It does not prompt and does not
appear in response-email text.

All row checkpoints are shown before the first Salesforce write. Processing
then prints and completes these ordered phases:

1. `Contact Updates`
2. `Manual Contact Follow-up`
3. `Account Updates`
4. `Role Links`

### Contact Updates

The processor reloads every source Profile Update and collects each nonblank
Contact value explicitly submitted for the submitter and every role. The
flattened staging `submitted` dictionary, staging fallbacks, and existing
Salesforce field values are not proposals. Blank values neither erase a field
nor participate in a conflict.

When a proposal contains a valid submitted email, that email is the starting
identity and the Contact's role does not choose the record. The processor
queries fresh Salesforce Contacts, then applies the exact, ambiguous,
likely-typo, and new-Contact family-aware rules described above. It does not
automatically attach the proposal to the Contact currently holding the role.
For example, submitted details for `tim@wsfabrication.com` are compared with
Tim's Contact even if Ray is the current principal. A partial proposal with no
email can still use a staged Contact ID or the fresh current Account-role
lookup. Ambiguous candidates are shown together; the reviewer may select one,
create a Contact, or ignore that unresolved entry.

Proposals for an existing Salesforce Contact ID are grouped across rows,
roles, and submissions. A proposed Contact uses a temporary identity scoped by
Account family and email, and the operator confirms that identity before its
fields are reconciled. Different emails remain separate Contact work items
even when they were submitted for the same role. If identity review later
selects the same Salesforce Contact ID for two items, they are merged then.
Identical normalized values are stored once with all their sources. Title and Phone differences are
reviewable for an existing Contact ID or a proposed new Contact in the same
related Account family. Matching email alone does not merge proposals from
unrelated Accounts. Blank Titles do not
compete with submitted values. Case and obvious one-character Title typos are
normalized, while distinct Titles default to a slash-separated value. When the
Contact spans related Accounts, it is created under their shared parent. The
queue stores one shared field decision and reuses it in later batches. Each
batch still reviews its own Account changes and role assignments, because a
Contact field decision does not approve a role link. Differing names or emails
remain identity-sensitive, and unresolved or ambiguous Contact identities stay
blocked for identity review.

A final heading identifies each Contact by person and email, independent of
role. Its table shows `Field`, `Current Salesforce`, `Reconciled`, and
`Sources`. The processor then presents First Name, Last Name, Title, Email, and
Phone as independent decisions. An already-current submitted field is an
audited no-op and does not prompt. A changed field displays a readable scalar
comparison:

```text
Contact Title: Alex Smith <alex@example.com>
Current Salesforce value: Old Title
Proposed value: Owner
```

A reviewer can therefore approve, defer, or reject different fields on the same
Contact:

- `A` adds that field to one grouped automatic Contact payload.
- `M` omits that field from the automatic payload and defers it to manual
  follow-up.
- `N` omits that field from writes and records the rejection.

All field decisions are collected before the first Contact write. Approved fields are
then combined, so each resolved Contact has at most one automatic create or
update call in a run. Rejected and manual fields are absent from that payload.
A new Contact requires an approved Last Name for automatic creation. If Last
Name is manual, the reviewer uses the manual-creation path and the processor
verifies the other approved values; if safe creation is impossible, processing
fails without creating a partial Contact. If every new-Contact field is
rejected, no Contact or role link is created. When a new submitter Contact is
created, its ID is assigned to `Case.ContactId`; matching an existing submitter
alone does not change that Case lookup.

Conflicting identity values such as different names remain blocked for explicit
identity review. After identity is settled, the operator reviews the Contact's
reconciled field values before any Contact write.

After every automatic Contact has finished, a visibly separated `Manual Contact
Follow-up` heading reminds the reviewer that external Salesforce edits begin.
Manual fields are processed one at a time. After each acknowledgement, the
processor refetches that field. A matching value is verified immediately. When
Salesforce contains a different value, the processor displays both the
submitted proposal and fresh Salesforce value, then asks whether the Salesforce
value should be accepted. Enter defaults to `yes`; acceptance makes the fresh
Salesforce value authoritative. Declining records a failed verification, keeps
the Case and source submissions open, and leaves the batch retryable. An
interruption or Salesforce read failure has the same safe open-batch behavior.
Every completed Contact is refreshed again before role-link decisions and
response generation, so downstream names, titles, emails, and phones reflect
the actual final Salesforce record.

### Account Updates and Role Links

Company-name, facility-address, and ownership changes are handed to the
operator. The workflow records each reason in `review_audit.jsonl` and marks
the corresponding queue item blocked. Missing submitter last name or email,
different submitted names using one email, and an email-domain change are also
operator handoffs; the affected Contact and role work is held while independent
Contacts and roles continue. Portal User provisioning failures are recorded as
operator handoffs after safe work finishes. A Case with any handoff remains
Pending, even when its source Profile Updates can be closed after completed
work. Review the handoff reason and completed outcomes before resolving the
Case.

Every proposed facility-address field remains operator-only, including a
partial address or a value that looks implausible. The application does not
guess whether an address is valid. When a company-name or facility-address
change has an effective date, the handoff audit includes that date and tells
the operator not to apply the change early. A facility move submitted with a
company-name or Certification/Principal Contact change is explicitly flagged
for closer review. These safeguards keep automated review from writing the
name or address to Salesforce before the operator's decision and effective
date.

When a Case has operator handoffs, the review also displays a copyable manager
summary with recorded completed changes, pending decisions, submitted Key
Update answers, move address details, and the relevant Audit timeline. Canceled
or withdrawn future Audits are labeled as context, and `SA-NYC` Audits are
excluded. When an Audit query fails, the summary says the timeline is
unavailable and review continues. The project has no routing service or stored
distance for a move, so driving time is marked unavailable until a distance is
known; estimate one hour per 30 miles. The workflow leaves the Case under its
existing owner and keeps it Pending for operator follow-up.

The final role-link phase uses the preserved mapping
from each submission/role source to its resolved Contact ID, so it still works
when phase one changed the Contact email or created a Contact shared by several
roles. This phase may update Account role lookup fields only. It performs no
Contact create or update. Contact identity and field updates therefore finish
before role assignment can influence an Account lookup.

If a submitted role has no safely resolved Contact, or its Contact work was
handed off, the role lookup is left unchanged. The audit records a separate
handoff naming the role and Account lookup field, and the Case stays Pending.
Resolve the Contact issue described in the audit, then retry the same staging
session; already completed Contact work is rechecked against Salesforce before
the role decision is offered again.

At the start of every Case batch, the submitted Account and its direct children
are fetched again. Only that first child level is inspected, so grandchildren
are never selected. An Account is qualifying only when
`Cert_Certification_Status__c` is exactly `Certified` or `Initials`; `Dropped`,
`Suspended`, blank, and all other statuses are excluded. A qualifying submitted
Account with no qualifying direct children follows the ordinary target-Account
route. A non-qualifying submitted Account with qualifying children routes
Account fields and role links to those children. A non-qualifying submitted
Account with no qualifying direct children, including no direct children, is
deferred for manual follow-up.

Before the Case, Contacts, Accounts, role links, or source submissions can be
changed, active children are compared for the ordinary Account fields and
Account-role lookups actually submitted in this Case batch. Outer whitespace is
ignored, null and blank are equal, and other text remains case-sensitive.
Differences in unsubmitted fields and values on inactive children do not block
processing. If relevant values agree, Contact reconciliation runs once. A newly
created Contact keeps the Parent Account as `AccountId`, while the ordinary
Account proposal and role-link review runs once for each active child.

A qualifying submitted Account with qualifying direct children produces a
dedicated hierarchy-conflict notice listing the target and qualifying children.
It is never routed automatically. A relevant child-route value conflict
produces a typed summary with the field label, requested value, and every
qualifying child's current name, ID, and value. A non-qualifying Parent with no
qualifying direct children produces a typed notice listing the direct children's
statuses when present; this also applies when there are no direct children. The
reviewer acknowledges any of these messages; the processor writes a
`deferred manual follow-up` audit event and marks the Account and role work
blocked. Safe independent Contact changes can still finish. Source Profile
Updates may close after that work, while the Case remains Pending for the
operator. An interruption during the acknowledgement happens before Salesforce
writes. On a later run, staging and preflight refetch the hierarchy and values,
so manually reconciled work can be retried without carrying stale child
routing.

Account-role proposals use friendly Contact names and emails for current and
proposed values. Salesforce IDs remain available internally for record writes
and audit entries, but are not exposed in decision prompts.

### Duplicate-create recovery

Salesforce [duplicate rules](https://help.salesforce.com/s/articleView?id=sales.duplicate_rules_overview.htm&language=en_US&type=5)
can block an API create with `DUPLICATES_DETECTED`. The error code and
Salesforce message are retained.
Instead of ending the Case immediately, the reviewer chooses one of four
actions:

1. Create the Contact manually.
2. Update an existing Contact manually.
3. Use a Contact with another email.
4. Ignore this entry.

Before every recovery choice, the CLI repeats a recovery-context block with
the Contact name, exact proposed Contact fields, Case number, Account name,
and Salesforce error code and message. Review-queue lines are status updates;
they show progress and the next item, rather than another decision prompt.

Manual create and update choices are verified by querying the normalized
submitted email. The alternate-email choice queries the entered email.
Multiple matches show candidates and require an explicit selection. The
verified Contact can continue to later role assignment. Ignore affects only
the shared email key. Other Salesforce errors are still fatal and leave the
Case and source submissions retryable.

### Output and finalization

Each timestamped run folder contains:

| File | Purpose |
|---|---|
| `profile_updates.csv` | Exact published staging input used by the reviewer |
| `review_queue.json` | Atomic, versioned navigation and status snapshot |
| `review_audit.jsonl` | One immediately flushed JSON object per decision/result |
| `response_emails.txt` | Generated response text grouped by submitter email |

Automatically applied and manually verified Account-information changes appear
in response text using `ITEM: NEW INFORMATION` followed by
`Replaces OLD INFORMATION`. Each submitted Contact role is instead summarized
as one line containing its name, title, email, and phone. A role that required
no change ends with `- no change`. A following `Replaces OLD INFORMATION` line
is included only when prior role information was actually replaced. The prior
role Contact's name, title, email, and phone are copied into the versioned
review queue at the beginning of the Case batch, after routing and row
checkpoints but before the first Salesforce write. A retry therefore keeps the
original replacement details even if Salesforce already has the new values.
Parent-routed Accounts each keep their own role Contact snapshot.
The Account paragraph begins:

> Thank you for updating your information with AISC. The changes are summarized
> below. An updated Participant Portal login will be sent by a separate email,
> if needed. Unless otherwise noted, previous contacts will remain in the
> {ACCOUNT NAME} contact list.

The command generates and prints email text; it does not send email. The
reviewer sends it through the approved email system and confirms whether it was
sent.

The queue also stores participant email confirmations independently from
Portal User provisioning and record closure outcomes. After a resolved batch,
source Profile Updates are set to `Closed`. Answering
`yes` to every generated response-email confirmation means the email was sent,
so the Case is also set to `Closed`. If a response is not sent, the source
records are closed and the Case stays `Pending`.

Contact audit objects include classification, comparison key, candidates,
selected Contact, reason, confidence, and warnings. Phone conflict selections
are explicit events that record the candidate values and their sources. The
final Contact outcome is stored per Salesforce field, even though
approved fields share one automatic write. Each field result records its full
decision phrase, submitted `proposed_value`, and authoritative `final_value`.
For ordinary applied, rejected, and no-op results this remains backward
compatible with the proposal or original value; for an accepted manual
override, `final_value` preserves the fresh Salesforce value separately from
the submission. Contact queue entries transition independently while queue
schema version `2` and its stable field IDs remain unchanged. Operator identity
selections, duplicate recovery, ignored entries, Case Contact assignment, and
later Account-role assignments are separate, immediately flushed events.

On interruption, an unrelated Salesforce failure, a failed manual read, or a
differing manual value that the reviewer declines, the audit is flushed,
unfinalized source Profile Updates stay open, the Case is kept Pending, and the
command exits nonzero. Retry with `review SESSION_ID` to reload the saved
artifacts and refresh only the captured records. Values applied before the
interruption are fetched again and recorded as no-ops, so they are not applied
or emailed twice.

### External User provisioning

When every response email is confirmed sent, and before finalizing the Case and
source Profile Updates, the workflow provisions missing active external Users
for eligible Contacts. This profile-update workflow must set
`EXTERNAL_USER_LICENSE_NAME`; set `EXTERNAL_USER_ROLE_ID` only if the selected
license requires a role. Confirm these organization-specific values with the
Salesforce administrator.

The preflight checks that the Contact has a direct Account relationship and at
least one supported Account role on an Account whose
`Cert_Certification_Status__c` is exactly `Certified`. The direct Account does
not need to be Certified. It also checks calculated participant Profile
compatibility with the configured license, an active internal direct-Account
owner with a role, required User values, username uniqueness, and license
capacity when `UserLicense` can be read. A capacity-read permission failure is
recorded as a warning and Salesforce enforces capacity during creation. The
workflow rechecks active linked Users
immediately before creation, so a concurrently created User is reused.

An `Initials` Account is an Applicant Account. Its Profile Updates and supported
role assignments remain eligible for the normal review workflow, but Portal
access is deferred until certification. When a missing User has at least one
supported role on an `Initials` Account and no supported role on a `Certified`
Account, the processor explains the deferral and waits for Enter. Roles on
other statuses do not affect that classification. After the reviewer
acknowledges it, the processor records
`applicant_portal_access_deferred` as a successful `no-op`, closes the completed
source Profile Updates and Case normally, and continues to the next batch.
Blank, `Dropped`, `Suspended`, and other statuses do not qualify for this
Applicant outcome. Existing active linked Users are still reused.

Any provisioning blocker, access issue, or Salesforce create failure writes an
actionable `review_audit.jsonl` event and leaves the Case Pending and the source
Profile Updates open for retry. Existing active linked Users are never
duplicated. User deactivation and username changes are not part of this
workflow.

Missing or blank settings required by this profile-update workflow follow the
same audited, retryable path. Correct the deployment configuration and rerun
the review.

`Q` or `Quit` is different from an error or keyboard interruption. It writes a
`stopped early` audit event, keeps the current Case Pending, leaves that Case's
Profile Updates open, skips response generation for the unfinished row, and
returns exit code `0`. Completed earlier batches stay completed. Later batches
remain untouched. The final CLI summary says that review stopped at the
reviewer's request and reports completed and pending batch counts.

!!! warning

    All four artifacts can contain sensitive personal and Salesforce data.
    Git ignores their default location and generated filenames. Store custom
    output directories securely, limit access, and do not attach these files
    to public issues or commits.
