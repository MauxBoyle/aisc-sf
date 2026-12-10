import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

from aisc_salesforce import app
from aisc_salesforce.google_sheets_publisher import (
    DATASET_MAPPINGS,
    GoogleSheetsPublisher,
    PublisherConfig,
    PublishResult,
    load_staging_data,
    refresh_access_token,
)


def _write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def _staging_directory(directory: Path) -> Path:
    directory = directory / "2026-01-02T03-04-05Z"
    directory.mkdir()
    for filename in DATASET_MAPPINGS:
        _write_csv(directory / filename, ["identifier", "value"], [["001", "=1+1"]])
    return directory


def _config(directory: Path) -> PublisherConfig:
    credentials = directory / "credentials.json"
    token = directory / "token.json"
    credentials.write_text(
        json.dumps({"installed": {"client_id": "client", "client_secret": "secret"}}),
        encoding="utf-8",
    )
    token.write_text(json.dumps({"refresh_token": "refresh"}), encoding="utf-8")
    return PublisherConfig("sheet-id", directory, credentials, token)


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self.responses: list[object] = []

    def get(self, url: str, **kwargs: object) -> "FakeResponse":
        self.calls.append(("GET", url, kwargs))
        return FakeResponse(self.responses.pop(0))

    def post(self, url: str, **kwargs: object) -> "FakeResponse":
        self.calls.append(("POST", url, kwargs))
        return FakeResponse(self.responses.pop(0))


class FakeResponse:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self.payload


class FailedResponse(FakeResponse):
    def raise_for_status(self) -> None:
        raise requests.HTTPError("batch rejected")


def test_load_staging_data_maps_all_files_and_keeps_text(tmp_path: Path) -> None:
    directory = _staging_directory(tmp_path)
    _write_csv(
        directory / "profile_updates.csv",
        ["record_id", "phone"],
        [["001", "=1+1"]],
    )

    data = load_staging_data(directory)

    assert len(data) == 6
    assert data["profile_updates.csv"].rows == (("001", "=1+1"),)
    assert data["profile_updates.csv"].worksheet == "StagedData"


@pytest.mark.parametrize("failure", ["missing", "malformed", "unreadable"])
def test_invalid_csv_is_rejected_before_api_calls(tmp_path: Path, failure: str) -> None:
    directory = _staging_directory(tmp_path)
    path = directory / "accounts.csv"
    if failure == "missing":
        path.unlink()
    elif failure == "malformed":
        path.write_text('a,b\n1,"unfinished', encoding="utf-8")
    else:
        path.unlink()
        path.mkdir()
    session = FakeSession()
    publisher = GoogleSheetsPublisher(
        _config(directory),
        session=session,  # type: ignore[arg-type]
    )
    try:
        result = publisher.publish(now=datetime(2026, 1, 2, tzinfo=UTC))
        assert not result.success
        assert result.errors
        assert session.calls == []
    finally:
        if failure == "unreadable":
            path.rmdir()


def test_publish_batches_six_datasets_and_metadata_atomically(tmp_path: Path) -> None:
    directory = _staging_directory(tmp_path)
    session = FakeSession()
    session.responses = [
        {"access_token": "token", "expires_in": 3600},
        {
            "sheets": [
                {"properties": {"sheetId": index, "title": title}}
                for index, title in enumerate(
                    [*DATASET_MAPPINGS.values(), "Metadata", "ProcessingHistory"]
                )
            ]
        },
        {"valueRanges": [{"values": [["name", "value"]]} for _ in range(6)]},
        {},
    ]
    publisher = GoogleSheetsPublisher(
        _config(directory),
        session=session,  # type: ignore[arg-type]
    )

    result = publisher.publish(now=datetime(2026, 1, 2, 3, 4, tzinfo=UTC))

    assert result.success
    assert result.row_counts == {filename: 1 for filename in DATASET_MAPPINGS}
    assert len([call for call in session.calls if call[0] == "POST"]) == 2
    body = session.calls[-1][2]["json"]
    assert isinstance(body, dict)
    requests = body["requests"]
    assert isinstance(requests, list) and len(requests) == 7
    cells = requests[0]["updateCells"]["rows"][1]["values"]
    assert cells[0]["userEnteredValue"] == {"stringValue": "001"}
    assert cells[1]["userEnteredValue"] == {"stringValue": "=1+1"}
    assert requests[-1]["updateCells"]["start"]["sheetId"] == 6


def test_previous_rows_are_cleared_and_other_content_is_not_updated(
    tmp_path: Path,
) -> None:
    directory = _staging_directory(tmp_path)
    session = FakeSession()
    session.responses = [
        {"access_token": "token", "expires_in": 3600},
        {
            "sheets": [
                {"properties": {"sheetId": index, "title": title}}
                for index, title in enumerate([*DATASET_MAPPINGS.values(), "Metadata"])
            ]
        },
        {
            "valueRanges": [
                {"values": [["identifier", "value"], ["old", "row"], ["stale", "row"]]}
                for _ in DATASET_MAPPINGS
            ]
        },
        {},
    ]
    publisher = GoogleSheetsPublisher(
        _config(directory),
        session=session,  # type: ignore[arg-type]
    )

    publisher.publish(now=datetime(2026, 1, 2, tzinfo=UTC))

    requests = session.calls[-1][2]["json"]["requests"]  # type: ignore[index]
    first_dataset_rows = requests[0]["updateCells"]["rows"]
    assert len(first_dataset_rows) == 3
    assert first_dataset_rows[-1]["values"] == [
        {},
        {},
    ]
    updated_sheet_ids = {
        request["updateCells"]["start"]["sheetId"] for request in requests
    }
    assert updated_sheet_ids == set(range(7))
    assert all(
        request["updateCells"]["fields"] == "userEnteredValue" for request in requests
    )


def test_rejected_batch_does_not_report_publication_success(tmp_path: Path) -> None:
    directory = _staging_directory(tmp_path)
    session = FakeSession()
    session.responses = [
        {"access_token": "token", "expires_in": 3600},
        {
            "sheets": [
                {"properties": {"sheetId": index, "title": title}}
                for index, title in enumerate([*DATASET_MAPPINGS.values(), "Metadata"])
            ]
        },
        {"valueRanges": [{"values": []} for _ in range(6)]},
        RuntimeError("batch rejected"),
    ]
    original_post = session.post

    def post(url: str, **kwargs: object) -> FakeResponse:
        response = original_post(url, **kwargs)
        if isinstance(response.payload, Exception):
            return FailedResponse(response.payload)
        return response

    session.post = post  # type: ignore[method-assign]
    publisher = GoogleSheetsPublisher(_config(directory), session=session)  # type: ignore[arg-type]

    result = publisher.publish(now=datetime(2026, 1, 2, tzinfo=UTC))

    assert not result.success
    assert result.published_at is None
    batch_calls = [call for call in session.calls if call[0] == "POST"]
    assert len(batch_calls) == 2
    assert ":batchUpdate" in batch_calls[-1][1]


def test_google_access_token_refresh_is_unattended(tmp_path: Path) -> None:
    credentials = tmp_path / "credentials.json"
    token = tmp_path / "token.json"
    credentials.write_text(
        json.dumps({"installed": {"client_id": "client", "client_secret": "secret"}}),
        encoding="utf-8",
    )
    token.write_text(json.dumps({"refresh_token": "refresh"}), encoding="utf-8")
    session = FakeSession()
    session.responses = [{"access_token": "new-token", "expires_in": 3600}]

    assert refresh_access_token(credentials, token, session=session) == "new-token"  # type: ignore[arg-type]
    saved = json.loads(token.read_text(encoding="utf-8"))
    assert saved["refresh_token"] == "refresh"
    assert saved["access_token"] == "new-token"


def test_cli_flags_override_environment_defaults(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "env-sheet")
    monkeypatch.setenv("PROFILE_STAGING_DIR", "env-staging")
    monkeypatch.setattr(app, "_load_dotenv", lambda path: None)
    captured: list[PublisherConfig] = []

    class FakePublisher:
        def __init__(self, config: PublisherConfig) -> None:
            captured.append(config)

        def publish(self) -> PublishResult:
            return PublishResult(
                True, {"accounts.csv": 4}, published_at=datetime.now(UTC)
            )

    monkeypatch.setattr(app, "GoogleSheetsPublisher", FakePublisher)
    assert (
        app.main(
            [
                "publish-profile-staging",
                "--spreadsheet-id",
                "cli-sheet",
                "--staging-dir",
                str(tmp_path),
            ]
        )
        == 0
    )
    assert captured[0].spreadsheet_id == "cli-sheet"
    assert captured[0].staging_directory == tmp_path


@pytest.mark.parametrize(
    ("cli_staging_directory", "environment_staging_directory"),
    [
        (None, None),
        (None, ""),
        (None, "   "),
        ("", "env-staging"),
        ("   ", "env-staging"),
    ],
    ids=[
        "missing-cli-and-environment",
        "empty-environment",
        "whitespace-environment",
        "empty-cli-does-not-fall-back-to-environment",
        "whitespace-cli-does-not-fall-back-to-environment",
    ],
)
def test_missing_staging_directory_configuration_is_actionable(
    monkeypatch,
    capsys,
    cli_staging_directory: str | None,
    environment_staging_directory: str | None,
) -> None:
    monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "env-sheet")
    monkeypatch.delenv("PROFILE_STAGING_DIR", raising=False)
    if environment_staging_directory is not None:
        monkeypatch.setenv("PROFILE_STAGING_DIR", environment_staging_directory)
    monkeypatch.setattr(app, "_load_dotenv", lambda path: None)

    class UnexpectedPublisher:
        def __init__(self, config: PublisherConfig) -> None:
            raise AssertionError("invalid configuration must not call the publisher")

    monkeypatch.setattr(app, "GoogleSheetsPublisher", UnexpectedPublisher)

    arguments = ["publish-profile-staging"]
    if cli_staging_directory is not None:
        arguments.extend(["--staging-dir", cli_staging_directory])

    assert app.main(arguments) == 1
    assert "set PROFILE_STAGING_DIR or pass --staging-dir" in capsys.readouterr().out


def test_failed_google_publication_reports_error(monkeypatch, capsys) -> None:
    monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "env-sheet")
    monkeypatch.setenv("PROFILE_STAGING_DIR", "env-staging")
    monkeypatch.setattr(app, "_load_dotenv", lambda path: None)

    class FakePublisher:
        def __init__(self, config: PublisherConfig) -> None:
            pass

        def publish(self) -> PublishResult:
            return PublishResult(False, errors=("accounts.csv is missing",))

    monkeypatch.setattr(app, "GoogleSheetsPublisher", FakePublisher)
    assert app.main(["publish-profile-staging"]) == 1
    assert "accounts.csv is missing" in capsys.readouterr().out
