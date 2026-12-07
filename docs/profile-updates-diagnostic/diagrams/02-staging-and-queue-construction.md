# Diagram 2. Staging and queue construction

**Expands Diagram 1 overview boxes C–D:** query and shape submissions, then publish the staging session and initial review queue.

```mermaid
flowchart TD
    C[Query new Profile Change submissions] --> MERGE[Merge related Profile Change and Key / role context]
    MERGE --> ROW[Build staged row values]
    ROW --> NAME[revised_company_name from Revised_Company_Name__c]
    ROW --> COMMENT[request_items from Comments__c and Other_Personnel_Notes__c]
    ROW --> CSV[Write profile_updates.csv]
    ROW --> BQ[build_review_queue]
    BQ --> SETUP[Setup changes]
    BQ --> ACCOUNT[Account proposals, including Account.Name]
    BQ --> REQUEST[Separate request_item proposals]
    BQ --> CONTACT[Contact field proposals]
    BQ --> ROLE[Role-link proposals]
    SETUP --> GROUP[Group staged rows into Case batches]
    ACCOUNT --> GROUP
    REQUEST --> GROUP
    CONTACT --> GROUP
    ROLE --> GROUP
    GROUP --> STATUS[Assign initial statuses and blockers]
    STATUS --> QUEUE[Write review_queue.json]
    CSV --> SESSION[Publish timestamped session directory]
    QUEUE --> SESSION
```

`Account.Name` begins with `current_value=None` in the staged queue item; the reviewer refreshes the actual Salesforce value during Account review. Each submitted comment is represented separately from Account field proposals.
