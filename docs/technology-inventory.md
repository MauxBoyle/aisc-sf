# Technology inventory

This page describes the main technologies, libraries, tools, and architectural
patterns currently visible in this repository. “Documented” means the
repository explicitly explains the decision; “inference” means the code shows
the choice but does not state why it was made.

## Runtime and dependencies

| Category and purpose | Current choice and evidence | Common alternatives and comparison | Why this choice may have been made |
|---|---|---|---|
| Language and runtime | Python 3.13 or later (`requires-python` in `pyproject.toml`) | Python 3.12 or earlier can run on more systems but lacks some newer features; other languages use different ecosystems | The minimum version is documented in configuration. The reason for choosing 3.13 is not stated. |
| Build and environment management | `uv_build` builds the package; `uv` manages dependencies and environments. See `pyproject.toml`, `uv.lock`, README commands, and CI. | `setuptools` and `hatchling` are alternative build backends. `pip`/`venv`, Poetry, and PDM offer other environment and dependency workflows. They overlap, with different lockfile and workflow support. | **Documented:** CI installs locked dependencies. The reason for selecting `uv` is not stated. |
| HTTP client | `requests`, used by `src/aisc_salesforce/salesforce.py` | `httpx` is a close substitute and also supports async requests. Built-in `urllib` is lower-level; Salesforce SDKs provide more Salesforce-specific helpers. | **Inference:** a straightforward synchronous client fits the command-line workflows. No explicit rationale is documented. |
| Terminal presentation | `rich`, used by `cli_review_ui.py` for console output | Click and Typer help build command interfaces; Textual builds richer terminal apps. They overlap only partly with Rich’s text and display features. | **Inference:** Rich makes interactive review output easier to read. |
| Logging | `loguru` is declared as a runtime dependency in `pyproject.toml`; its use was not evident in inspected source imports | Python’s built-in `logging` is a common substitute with a different configuration style | The dependency’s current purpose is unclear from the visible source; it may be used indirectly or be unused. |
| HTTPS certificate and timezone data | `certifi` and `tzdata` are runtime dependencies; Python `zoneinfo` is used in `application_snapshot.py` | Operating systems may provide certificate and timezone databases. `pytz` is a common older timezone library; `zoneinfo` is built into modern Python. | Rationale is not documented. **Inference:** bundling data may improve availability across deployment environments, including Windows. |

## Application structure and data

| Category and purpose | Current choice and evidence | Common alternatives and comparison | Why this choice may have been made |
|---|---|---|---|
| Application interface | Installable console command `aisc_salesforce` points to `aisc_salesforce.app:main` in `pyproject.toml`; workflows live under `src/aisc_salesforce/` | `argparse` is built in; Click and Typer provide higher-level parsing. Web frameworks such as Django and FastAPI target web services and add different capabilities. | **Documented:** README instructions center on terminal commands. No third-party CLI framework is declared. |
| Modular architecture | Separate modules cover Salesforce access, snapshots, profile updates, review queues, provisioning, and other workflows under `src/aisc_salesforce/` | A single script is simpler for tiny tasks but harder to maintain as they grow. Web or plugin architectures add structure for different needs. | **Inference:** dividing workflows by responsibility likely helps manage the application’s scope. |
| Data structures and typing | Standard-library `dataclasses`, enums including `StrEnum`, type hints, and `Protocol`; for example `review_ui.py` | Pydantic and attrs add validation or serialization features; they complement or replace some dataclass uses, with extra dependencies. | No explicit decision is recorded. **Inference:** standard-library features provide structure without another model dependency. |
| File-based data processing | Built-in `csv`, `json`, `pathlib`, and filesystem operations appear throughout the source; docs describe local snapshots, queues, and audit files | SQLite or server databases add querying, transactions, and concurrent access. Pandas adds tabular analysis tools. These are different capabilities, not direct drop-ins for every file workflow. | **Documented:** some workflows deliberately use reviewable local artifacts. The general format choice is not explained. |
| Salesforce integration | Project-specific `SalesforceClient` in `salesforce.py`, implemented with `requests`; OAuth client credentials are described in `profile-update-modernization-discovery.md` | Salesforce SDKs wrap common API operations. Direct HTTP provides more control. SOAP and bulk APIs serve different integration needs. | **Documented:** Salesforce remains the operational system and the current client uses OAuth client credentials. |
| Google Sheets publication | `google_sheets_publisher.py` uses the existing `requests` dependency for the Sheets REST API and the standard library for OAuth refresh-token handling | The Google API Python client can wrap HTTP requests and discovery, adding another dependency. Browser-auth libraries help with initial user consent but are unnecessary for unattended refresh-token use. | **Documented:** one atomic Sheets batch update publishes the six local CSV datasets and publication metadata. OAuth credentials and tokens stay under the user's home configuration directory. |
| Review and write-safety patterns | Read-only plans, explicit apply paths, fresh-record checks, audit events, and retry behavior are documented in README and `usage.md` | Transactions or workflow engines can coordinate some work, but do not replace the domain-specific checks and review rules by themselves. | **Documented:** for example, the README describes saving and reviewing a reconciliation plan before applying it. |
| Profile Update session identity and persistence | Current implementation: local files plus SQLite. Selected deployment target: Google Cloud Run, IAP with individual Google Workspace accounts, Secret Manager, Cloud Storage for files, and Cloud SQL for PostgreSQL for decisions and claims. | The selected services complement the Python review queue. Cloud SQL requires replacing SQLite for shared transactional state; Cloud Storage requires an explicit artifact-store adapter. These are deployment changes, not drop-in configuration. | **Documented:** CLI attribution defaults to `unknown`; Salesforce OAuth client credentials use the configured Salesforce actor. The service target is selected in issue #126, while database migration, identity wiring, IAP grants, and sandbox verification remain open. No dependency was added. |

## Development and operations tools

| Category and purpose | Current choice and evidence | Common alternatives and comparison | Why this choice may have been made |
|---|---|---|---|
| Linting and formatting | Ruff is configured in `pyproject.toml`; CI runs `ruff check src tests`. Rules include common error checks, import sorting, and Python modernization checks. | Flake8, isort, and Black are often combined for overlapping jobs. Ruff combines much of this functionality. Mypy and Pyright focus on type checking instead. | **Documented:** Ruff is the configured CI linter. |
| Tests and coverage | pytest, `pytest-cov`, and pytest configuration are in `pyproject.toml`; tests are under `tests/`. Coverage is configured for branches with an 80% minimum. | Built-in `unittest` is an alternative test framework. Coverage.py is commonly used to measure coverage. | **Documented:** pytest and the coverage threshold are configured. CI currently runs plain pytest, so this workflow does not visibly enforce the configured threshold. |
| Documentation site | MkDocs, Material theme, and `mkdocstrings[python]`; configuration in `mkdocs.yml`, Markdown pages in `docs/` | Sphinx is a common Python documentation system with a different configuration and extension ecosystem. MkDocs is Markdown-oriented. | **Inference:** the Markdown docs and configuration suggest a preference for authoring in Markdown. |
| Continuous integration | GitHub Actions workflow `.github/workflows/windows.yml` runs on pushes and pull requests, on Windows with Python 3.13, locked `uv` dependencies, pytest, and Ruff | GitLab CI, Azure Pipelines, and other hosted systems can perform similar checks. Linux and macOS runners check other platforms. | **Documented:** Windows and Python 3.13 are set in the workflow; the reason for Windows is not stated. |
| Local configuration and secrets | `.env.example` documents settings; README says the app loads `.env` automatically and that `.env` is ignored by Git | Environment variables, secret managers, and deployment configuration systems can supply settings in other environments. | **Documented:** `.env` is intended for local settings, including credentials, and should not be committed. |

## Conventions and possible inconsistencies

- No clearly deprecated Python convention stood out in the inspected
  configuration and source. The project uses a `src/` layout, type hints,
  dataclasses, `StrEnum`, and `zoneinfo`.
- `loguru` is declared but its use was not evident in the inspected imports.
  It may be used indirectly or may be an unused dependency; the repository
  does not explain it.
- Ruff formatting options are configured, but CI runs `ruff check` and does
  not visibly run `ruff format --check`.
- Coverage has an 80% minimum configured, but the CI test command is plain
  `pytest`; the workflow does not visibly enable coverage reporting.
- `tzdata` is declared even though Python 3.13 includes `zoneinfo`. This is
  not inherently inconsistent: a bundled timezone database can be useful on
  systems where the operating system does not provide one.

These are observations from repository configuration and source, not
recommendations to change the project. For a learning exercise, trace a command
from `app.py` through a workflow module into `SalesforceClient`, then compare
that direct HTTP approach with a Salesforce SDK.
