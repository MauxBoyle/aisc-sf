# Glossary

This glossary explains project-specific words used in the documentation and
commands. Salesforce field names appear in `code formatting` when they help
identify the exact data involved.

## A

**Account**

: A Salesforce record for an organization. This project uses Accounts as the
  main record for certification information and for links to Contacts.

**Account role**

: A named job or responsibility associated with an Account. The Profile Update
  workflow supports these roles: Certification, Principal, Accounting, Quality,
  and New York. Each role can point to a Contact through an Account lookup
  field.

**Active Account**

: For Profile Update processing, an Account whose certification status is
  `Certified` or `Initials`. A qualifying submitted Account is updated normally
  when it has no qualifying direct children. Qualifying direct children receive
  Account field changes and Account-role links only when the submitted Account
  is non-qualifying.

**Hierarchy conflict**

: A Profile Update routing shape where the submitted Account and at least one
  direct child are both Active Accounts. The entire Case batch is deferred for
  manual follow-up before any Salesforce write.

**Application Case**

: A Salesforce Case for a certification application. The
  `application-snapshot` command counts qualifying Application Cases by their
  application stage.

**Application snapshot**

: A read-only CSV report that counts qualifying Application Cases by stage,
  location category, and expedited status.

**Audit**

: In this project, a Salesforce certification-audit record related to an
  Account. Application snapshots use the newest valid Audit to determine some
  reported application stages. This is different from the local review audit
  file.

**Audit Review**

: A Salesforce `Cert_Audit_Review__c` record connected to an Account and an
  Audit. It records review information, including a CRG Outcome and CRG
  Comments. The schema dictionary exports it as source data only; it does not
  yet make appeal decisions.

## Certification codes

These abbreviations identify certifications. The Audit Review outcome export
recognizes them when comments explicitly describe a scope change.

**ABR**

: Bridge Fabricator Advanced certification.

**BEE**

: Bridge Endorsement certification.

**BU**

: Building Fabricator certification.

**CCC**

: Complex Coatings certification. It can appear as `CCC` or with level `1`,
  `2`, or `3` attached.

**CCE**

: Complex Coatings certification. It can appear as `CCE` or with level `1`,
  `2`, or `3` attached.

**CPT**

: Highway Component certification.

**CSE**

: Erector certification.

**HYD**

: Hydraulic Fabricator Standard certification.

**HYDA**

: Hydraulic Fabricator Advanced certification.

**IBR**

: Bridge Fabricator Intermediate certification.

**MEE**

: Metal Deck certification.

**SBR**

: Bridge Fabricator Simple certification.

**SEE**

: Seismic certification.

## C

**Case batch**

: One ordered group of staged Profile Update rows that are reviewed together
  for the same Account and Profile Update Case.

**Chatter**

: Salesforce's record conversation feed. A post can show coworkers the status
  of a Profile Update Case and who needs to act next.

**Certification status**

: The Account value that describes its certification state. `Certified` and
  `Initials` are the statuses considered active by the Profile Update workflow.
  `Initials` means the Account is still an Applicant: its Profile Updates remain
  eligible, but Portal access is deferred until certification.

**CRG Outcome**

: The controlled Salesforce `Cert_CRG_Outcome__c` picklist value on an Audit
  Review. It describes the Certification Review Group's recorded outcome, such
  as `CRG Withdrawal` or `On Hold`. It is different from the parent Audit's
  `CRG_Review_Status__c` field.

**Child Account**

: An Account whose `ParentId` refers to another Account. In this project,
  processing considers only direct children, not grandchildren.

**Comparison key**

: An email value used only for matching Contacts. It is made by trimming and
  lowercasing the email, then removing dots from the part before `@`. The
  original normalized email is kept for display and Salesforce writes.

**Company Profile Change**

: The Salesforce record created from a participant's Profile Update
  submission. It can close while the related Profile Update Case stays open
  for follow-up.

**Contact resolution**

: The cautious decision about what to do with submitted contact information:
  use an existing Contact, create a new Contact, flag a likely typo, or require
  a reviewer to resolve an ambiguity.

## F

**Field history**

: An immutable Salesforce record of one field change. A history row identifies
  the changed field, its old and new values, and when the change happened.
  `AccountHistory` rows belong to Accounts, while
  `Cert_Audit_Review__History` rows belong to Audit Reviews. Their `OldValue`
  and `NewValue` fields can contain different kinds of values, so Salesforce
  labels their type `anyType`.

**Family Accounts**

: The Accounts considered together when matching a submitted Contact: the
  target Account, its direct Parent Account, and its direct Sibling Accounts.
  A root Account (one with no `ParentId`) has a family consisting only of
  itself. Family membership helps the project prefer a relevant Contact match;
  it does not automatically change every Account in the family.

  For required participant Profile selection, a **multi-account Family** is an
  Account that has a parent, a child, or a sibling in the Account hierarchy. A
  standalone root Account is not a multi-account Family. A qualifying role on
  a multi-account Family Account requires the Participant RAS Profile.

## G

**Generic mailbox**

: An email address used as a continuing company contact point, such as `ap@`
  or `quality@`, rather than as one person's private address. A departing
  employee can be removed from its Contact name while the Contact and Portal
  User remain in place.

## I

**iMIS contact consolidation**

: A command that combines dated `CSContactBasic` CSV exports from iMIS into a
  current combined export while preserving important ID values as text.

## K

**Key Data**

: A Profile Update type whose Salesforce `Type__c` value is exactly `Key Data`.
  A staged group has a Key Update when at least one of its source submissions
  has that type. Merely filling in Key Data fields does not make a submission a
  Key Update.

## P

**Atomic publication**

: A Google Sheets update that applies all six staging datasets and their
  publication metadata together, so a rejected update does not leave a mixture
  of snapshots.

**Parent Account**

: The Account identified by a child Account's `ParentId`. When two or more
  Active Accounts have the same `ParentId`, the Account with that ID is their
  Parent Account; those Accounts are its child Accounts and are siblings of one
  another.

**Picklist**

: A Salesforce field with a controlled set of allowed values. This project
  keeps the picklist values it uses in Python enums and can audit stored values
  against that catalog.

**Profile Update**

: A submitted Salesforce record containing requested changes to Account or
  Contact information. New Profile Updates are staged before they are reviewed
  or applied.

**Profile Update Case**

: The Salesforce Case prepared to organize one or more related Profile Updates
  for review and follow-up.

**Publication metadata**

: The source snapshot timestamp, successful publication timestamp, staging
  directory, and dataset row counts written to the dedicated Google Sheets
  `Metadata` worksheet after a successful publication.

## R

**Verified reviewer identity**

: A human identity established by a trusted identity provider and recorded
  separately from the Salesforce API run-as user. CLI review currently records
  `unknown` because no verified identity provider is configured.

**Cloud Run**

: Google Cloud's managed service for running containerized applications. The
  selected hosting target for a future staff-only Profile Update service.

**Cloud Storage**

: Google Cloud's object storage service. The selected destination for durable
  Profile Update session files with staff and service-account access controls.

**Cloud SQL**

: Google Cloud's managed relational database service. PostgreSQL is selected
  for durable review decisions and Case claims shared by the service workers.

**Secret Manager**

: Google Cloud's managed secrets service. The selected store for Salesforce
  client credentials used by the deployed service.

**Identity-Aware Proxy (IAP)**

: Google Cloud's access layer for staff applications. The selected mechanism
  for requiring individual Google Workspace sign-in to a future Cloud Run UI.

**Durable review artifacts**

: The Profile Update queue, audit, response text, and decision database needed
  to resume or inspect a review. They must be stored with staff access controls
  and persistence across restarts before browser handoff.

**Review queue**

: The `review_queue.json` file created for an interactive Profile Update
  session. It records the ordered work, proposed changes, warnings, blockers,
  and progress so a session can safely resume.

**Run-as user**

: The Salesforce user whose identity and permissions an application's API
  connection uses. With the current client credentials login, Salesforce shows
  this user as the author of writes, even when another person operates the
  application.

## S

**Salesforce Note**

: A Salesforce `Note` object record attached to another Salesforce record,
  such as a Contact. The portability plan uses Notes for durable summaries of
  Profile Update work.

**Sibling Account**

: A direct child Account that has the same `ParentId` as another child Account.
  Siblings share a Parent Account. The project does not treat Accounts at
  deeper levels of a hierarchy as siblings for this workflow.

**Snapshot**

: A timestamped, read-only export of Salesforce data or a report derived from
  it. Snapshots are written locally and do not change Salesforce records.

**Stage / staging**

: The read-only preparation step that groups new Profile Updates, normalizes
  submitted contact details, and writes a CSV for later review. Staging does
  not create or update Salesforce records.

**Streamlit**

: A Python framework for building browser interfaces. It is being evaluated
  as the interface Garrett would use to review Profile Updates without running
  commands.

**Staged row**

: One row in the staged Profile Updates CSV. It may represent one submission or
  several compatible submissions grouped by Account and submitter email.

**Staging row ID**

: A trace key formed from the ordered submission IDs represented by a staged
  row. It identifies a merged group when multiple submissions share one staged
  row and can change when that group's membership changes.

## T

**Temporary notation**

: A short-term phrase added to a Salesforce Case or Account context while a
  future change is pending. For company-name changes, `f.k.a.` is removed after
  the first subsequent Audit Review changes from In Progress to Completed.
  For facility-address changes, `(pending address change)` is removed shortly
  after the scheduled auditor visit.
