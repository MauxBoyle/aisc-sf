"""Publish Profile Update staging CSVs to a Google spreadsheet."""

from __future__ import annotations

import csv
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import requests

GOOGLE_CONFIG_DIR = Path.home() / ".config" / "aisc-google"
GOOGLE_CREDENTIALS_PATH = GOOGLE_CONFIG_DIR / "credentials.json"
GOOGLE_TOKEN_PATH = GOOGLE_CONFIG_DIR / "token.json"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
METADATA_WORKSHEET = "Metadata"
DATASET_MAPPINGS: dict[str, str] = {
    "profile_updates.csv": "StagedData",
    "accounts.csv": "Accounts",
    "existing_contacts.csv": "ExistingContacts",
    "proposed_people.csv": "ProposedPeople",
    "role_assignments.csv": "RoleAssignments",
    "identity_warnings.csv": "IdentityWarnings",
}


class PublisherError(ValueError):
    """Raised when staging input or Google configuration is invalid."""


@dataclass(frozen=True)
class PublisherConfig:
    """Configuration for publishing one staging directory."""

    spreadsheet_id: str
    staging_directory: Path
    credentials_path: Path = GOOGLE_CREDENTIALS_PATH
    token_path: Path = GOOGLE_TOKEN_PATH


@dataclass(frozen=True)
class StagingDataset:
    """Validated CSV data and its destination worksheet."""

    worksheet: str
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class PublishResult:
    """Outcome and row counts from a publication attempt."""

    success: bool
    row_counts: Mapping[str, int] = field(default_factory=dict)
    errors: tuple[str, ...] = ()
    published_at: datetime | None = None


def load_staging_data(directory: Path) -> dict[str, StagingDataset]:
    """Read and validate all six required CSV files before publication.

    Args:
        directory: Directory containing the six staging CSV files.

    Returns:
        Validated datasets in the established CSV-to-worksheet mapping.

    Raises:
        PublisherError: If a file is missing, unreadable, or malformed.
    """
    datasets: dict[str, StagingDataset] = {}
    for filename, worksheet in DATASET_MAPPINGS.items():
        path = directory / filename
        try:
            with path.open(newline="", encoding="utf-8") as source:
                reader = csv.reader(source, strict=True)
                headers = next(reader, None)
                if not headers or any(not header for header in headers):
                    raise PublisherError(f"{path}: CSV must have non-empty headers.")
                rows: list[tuple[str, ...]] = []
                for row_number, row in enumerate(reader, start=2):
                    if len(row) != len(headers):
                        raise PublisherError(
                            f"{path}: row {row_number} has {len(row)} fields; "
                            f"expected {len(headers)}."
                        )
                    rows.append(tuple(row))
        except (OSError, UnicodeError, csv.Error, StopIteration) as error:
            raise PublisherError(f"Cannot read {path}: {error}") from error
        datasets[filename] = StagingDataset(
            worksheet=worksheet,
            headers=tuple(headers),
            rows=tuple(rows),
        )
    return datasets


def refresh_access_token(
    credentials_path: Path,
    token_path: Path,
    *,
    session: Any | None = None,
) -> str:
    """Refresh a Google access token without opening a browser.

    Args:
        credentials_path: OAuth client JSON created by Google Cloud.
        token_path: Local JSON file containing the refresh token.
        session: Optional requests-compatible session for testing.

    Returns:
        A current OAuth access token.

    Raises:
        PublisherError: If credentials, token, or refresh response is invalid.
    """
    try:
        credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
        saved_token = json.loads(token_path.read_text(encoding="utf-8"))
        client = credentials.get("installed") or credentials.get("web") or credentials
        client_id = client["client_id"]
        client_secret = client["client_secret"]
        refresh_token = saved_token["refresh_token"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise PublisherError(
            "Google OAuth files are invalid. Configure credentials.json and token.json "
            f"under {GOOGLE_CONFIG_DIR}: {error}"
        ) from error
    expiry = saved_token.get("expiry")
    if saved_token.get("access_token") and expiry:
        try:
            expires_at = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
            if expires_at > datetime.now(UTC) + timedelta(minutes=1):
                return str(saved_token["access_token"])
        except ValueError:
            pass
    http = session or requests.Session()
    try:
        response = http.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        access_token = payload["access_token"]
        expires_in = int(payload.get("expires_in", 3600))
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        raise PublisherError(f"Google OAuth token refresh failed: {error}") from error
    saved_token.update(
        {
            "access_token": access_token,
            "expiry": (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat(),
        }
    )
    try:
        token_path.write_text(
            json.dumps(saved_token, indent=2) + "\n", encoding="utf-8"
        )
        if os.name == "posix":
            token_path.chmod(0o600)
    except OSError as error:
        raise PublisherError(f"Cannot save refreshed Google token: {error}") from error
    return str(access_token)


class GoogleSheetsPublisher:
    """Publish validated CSV snapshots through the Google Sheets API."""

    def __init__(self, config: PublisherConfig, *, session: Any | None = None) -> None:
        """Create a publisher with explicit config and an optional HTTP session.

        Args:
            config: Spreadsheet and local staging configuration.
            session: Optional requests-compatible session for tests.
        """
        self.config = config
        self.session = session or requests.Session()

    def publish(self, *, now: datetime | None = None) -> PublishResult:
        """Validate inputs and atomically replace all mapped worksheet data.

        Args:
            now: Optional timestamp override for deterministic callers/tests.

        Returns:
            A result with dataset row counts and any actionable errors.
        """
        try:
            datasets = load_staging_data(self.config.staging_directory)
            source_snapshot_at = _source_snapshot_timestamp(
                self.config.staging_directory
            )
            access_token = refresh_access_token(
                self.config.credentials_path,
                self.config.token_path,
                session=self.session,
            )
            published_at = now or datetime.now(UTC)
            self._publish_batch(
                datasets, access_token, published_at, source_snapshot_at
            )
        except (
            PublisherError,
            requests.RequestException,
            OSError,
            ValueError,
        ) as error:
            return PublishResult(success=False, errors=(str(error),))
        return PublishResult(
            success=True,
            row_counts={name: len(dataset.rows) for name, dataset in datasets.items()},
            published_at=published_at,
        )

    def _publish_batch(
        self,
        datasets: Mapping[str, StagingDataset],
        access_token: str,
        published_at: datetime,
        source_snapshot_at: datetime,
    ) -> None:
        """Build and send the one atomic Sheets batch update."""
        headers = {"Authorization": f"Bearer {access_token}"}
        spreadsheet_url = f"{GOOGLE_SHEETS_API}/{quote(self.config.spreadsheet_id)}"
        response = self.session.get(
            spreadsheet_url,
            params={"fields": "sheets(properties(sheetId,title))"},
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        sheet_payload = response.json()
        sheet_ids = {
            sheet["properties"]["title"]: sheet["properties"]["sheetId"]
            for sheet in sheet_payload.get("sheets", [])
        }
        required_sheets = {*DATASET_MAPPINGS.values(), METADATA_WORKSHEET}
        missing = sorted(required_sheets - sheet_ids.keys())
        if missing:
            raise PublisherError(
                "Spreadsheet is missing required worksheets: " + ", ".join(missing)
            )

        previous_rows = self._read_previous_rows(datasets, spreadsheet_url, headers)
        requests_body: list[dict[str, object]] = []
        for filename, dataset in datasets.items():
            prior_row_count = previous_rows[filename]
            row_count = max(prior_row_count, len(dataset.rows) + 1)
            values = [dataset.headers, *dataset.rows]
            padded_rows: list[list[str | None]] = [
                list(row) + [None] * (len(dataset.headers) - len(row)) for row in values
            ]
            padded_rows.extend(
                [None] * len(dataset.headers) for _ in range(row_count - len(values))
            )
            requests_body.append(
                {
                    "updateCells": {
                        "start": {
                            "sheetId": sheet_ids[dataset.worksheet],
                            "rowIndex": 0,
                            "columnIndex": 0,
                        },
                        "rows": [
                            {
                                "values": [
                                    (
                                        {"userEnteredValue": {"stringValue": value}}
                                        if value is not None
                                        else {}
                                    )
                                    for value in row
                                ]
                            }
                            for row in padded_rows
                        ],
                        "fields": "userEnteredValue",
                    }
                }
            )
        metadata = [
            ("source_snapshot_utc", source_snapshot_at.isoformat()),
            (
                "last_successful_publication_utc",
                published_at.astimezone(UTC).isoformat(),
            ),
            ("staging_snapshot", str(self.config.staging_directory.resolve())),
            *[
                (filename, str(len(dataset.rows)))
                for filename, dataset in datasets.items()
            ],
        ]
        requests_body.append(
            {
                "updateCells": {
                    "start": {
                        "sheetId": sheet_ids[METADATA_WORKSHEET],
                        "rowIndex": 0,
                        "columnIndex": 0,
                    },
                    "rows": [
                        {
                            "values": [
                                {"userEnteredValue": {"stringValue": label}},
                                {"userEnteredValue": {"stringValue": value}},
                            ]
                        }
                        for label, value in metadata
                    ],
                    "fields": "userEnteredValue",
                }
            }
        )
        response = self.session.post(
            f"{spreadsheet_url}:batchUpdate",
            json=cast(Any, {"requests": requests_body}),
            headers=headers,
            timeout=60,
        )
        response.raise_for_status()

    def _read_previous_rows(
        self,
        datasets: Mapping[str, StagingDataset],
        spreadsheet_url: str,
        headers: Mapping[str, str],
    ) -> dict[str, int]:
        """Find existing row counts in the mapped source columns."""
        ranges = [
            f"'{dataset.worksheet}'!A1:{_column_name(len(dataset.headers))}"
            for dataset in datasets.values()
        ]
        response = self.session.get(
            f"{spreadsheet_url}/values:batchGet",
            params={"ranges": ranges, "valueRenderOption": "FORMULA"},
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        value_ranges = payload.get("valueRanges", [])
        return {
            filename: len(value_range.get("values", []))
            for filename, value_range in zip(datasets, value_ranges, strict=True)
        }


def _column_name(index: int) -> str:
    """Convert a one-based spreadsheet column number to its A1 name."""
    column = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        column = chr(65 + remainder) + column
    return column


def _source_snapshot_timestamp(directory: Path) -> datetime:
    """Read the UTC creation timestamp encoded in a staging folder name.

    Args:
        directory: Timestamped staging snapshot directory.

    Returns:
        The snapshot timestamp in UTC.

    Raises:
        PublisherError: If the directory does not use the staging timestamp format.
    """
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z)(?:-\d+)?",
        directory.name,
    )
    if match is None:
        raise PublisherError(
            f"Staging directory {directory} has no valid snapshot timestamp. "
            "Use a folder created by stage-profile-updates."
        )
    return datetime.strptime(match.group(1), "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=UTC)
