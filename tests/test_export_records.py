from datetime import datetime
from uuid import uuid4

import pyarrow.parquet as pq
import pytest
from pyarrow import fs

from poprox_concepts.domain import Click, Demographics, WebLogin
from poprox_storage.concepts.qualtrics_survey import QualtricsCleanResponse
from poprox_storage.repositories.demographics import convert_to_records as convert_demographics_to_records
from poprox_storage.repositories.panel_management import (
    S3PanelManagementRepository,
    convert_clicks_to_records,
    convert_logins_to_records,
)
from poprox_storage.repositories.qualtrics_survey import extract_and_flatten as flatten_survey_responses


@pytest.fixture
def local_repo(tmp_path, monkeypatch):
    """A panel management repo that writes parquet files to a temp dir instead of S3."""
    monkeypatch.setattr(S3PanelManagementRepository, "_filesystem", lambda self: fs.LocalFileSystem())
    return S3PanelManagementRepository(str(tmp_path)), tmp_path


def _read(tmp_path, file_name):
    return pq.read_table(str(tmp_path / file_name))


def test_all_null_columns_are_kept(local_repo):
    repo, tmp_path = local_repo
    records = [{"a": 1, "b": None}, {"a": 2, "b": None}]
    file_name = repo._write_records_as_parquet(records, str(tmp_path), "nulls", datetime(2026, 1, 1))
    table = _read(tmp_path, file_name)
    assert table.column_names == ["a", "b"]
    assert table.column("b").null_count == 2


def test_batched_writer_streams_and_handles_empty_input(local_repo):
    repo, tmp_path = local_repo
    newsletter_id, account_id, article_id = uuid4(), uuid4(), uuid4()
    row = {
        "impression_id": uuid4(),
        "newsletter_id": newsletter_id,
        "account_id": account_id,
        "newsletter_created_at": datetime(2025, 1, 2, 12),
        "article_id": article_id,
        "position": 1,
        "position_in_section": 1,
        "section_position": 1,
        "section_title": "Your Top Stories",
        "section_flavor": "topic",
        "section_personalized": True,
        "section_seed_entity_id": None,
        "feedback": True,
    }
    file_name, num_rows = repo.store_impressions_as_parquet(
        iter([[row], [], [dict(row, impression_id=uuid4(), position=2, feedback=None)]]),
        str(tmp_path),
        "impressions",
        datetime(2026, 1, 1),
    )
    table = _read(tmp_path, file_name).to_pylist()
    assert num_rows == 2
    assert [r["position"] for r in table] == [1, 2]
    assert [r["impression_feedback"] for r in table] == [True, None]
    assert table[0]["newsletter_id"] == str(newsletter_id)

    empty_name, empty_rows = repo.store_impressions_as_parquet(
        iter([]), str(tmp_path), "impressions_empty", datetime(2026, 1, 1)
    )
    empty = _read(tmp_path, empty_name)
    assert empty_rows == 0
    assert empty.num_rows == 0
    assert "impression_feedback" in empty.column_names


def test_newsletter_summaries_keep_original_columns(local_repo):
    repo, tmp_path = local_repo
    summary = {
        "newsletter_id": uuid4(),
        "account_id": uuid4(),
        "created_at": datetime(2025, 1, 2),
        "treatment_id": None,
        "experience_id": None,
        "recommender_name": "nrms",
        "recommender_version": "1",
        "feedback": None,
        "impression_count": 10,
    }
    file_name, _ = repo.store_newsletter_summaries_as_parquet([summary], str(tmp_path), "newsletters")
    table = _read(tmp_path, file_name)
    # the three columns existing panel exports had come first, unchanged
    assert table.column_names[:3] == ["newsletter_id", "account_id", "created_at"]
    assert table.to_pylist()[0]["impression_count"] == 10


def test_click_records_keep_ids_and_flag_filtered_clicks():
    account_id = uuid4()
    newsletter_id = uuid4()
    kept = Click(newsletter_id=newsletter_id, article_id=uuid4(), impression_id=uuid4(), timestamp=datetime(2025, 1, 1))
    dropped = Click(newsletter_id=newsletter_id, article_id=uuid4(), timestamp=datetime(2025, 1, 1, 0, 0, 0, 100))

    records = convert_clicks_to_records({account_id: [kept, dropped]}, {account_id: [kept]})
    assert [r["passes_click_filter"] for r in records] == [True, False]
    assert records[0]["article_id"] == str(kept.article_id)
    assert records[0]["impression_id"] == str(kept.impression_id)
    assert records[1]["impression_id"] is None
    assert isinstance(records[0]["created_at"], datetime)

    # without a filtered set there is no flag column (unchanged shape for existing callers)
    assert "passes_click_filter" not in convert_clicks_to_records({account_id: [kept]})[0]


def test_logins_without_newsletter_use_null_not_empty_string():
    login = WebLogin(account_id=uuid4(), newsletter_id=None, endpoint="topics", created_at=datetime(2025, 1, 1))
    assert convert_logins_to_records([login])[0]["newsletter_id"] is None


def test_demographics_records_include_created_at_and_optional_email_client():
    demo = Demographics(
        account_id=uuid4(),
        gender="Woman",
        birth_year=1980,
        zip3="554",
        education="Doctorate",
        race="Asian",
        email_client="Gmail",
        created_at=datetime(2025, 1, 1),
    )
    record = convert_demographics_to_records([demo])[0]
    assert record["created_at"] == datetime(2025, 1, 1)
    assert "email_client" not in record
    assert convert_demographics_to_records([demo], include_email_client=True)[0]["email_client"] == "Gmail"


def test_survey_code_none_is_null_not_string():
    response = QualtricsCleanResponse(
        account_id=uuid4(),
        survey_id=uuid4(),
        qualtrics_id="SV_123",
        survey_code=None,
        survey_response_id=uuid4(),
        survey_instance_id=uuid4(),
        response_values={"QID1": "1", "finished": 1, "progress": 100, "recordedDate": "2025-01-01T00:00:00"},
        created_at=datetime(2025, 1, 1),
    )
    rows = flatten_survey_responses([response])
    assert rows[0]["survey_code"] is None
    assert rows[0]["qualtrics_id"] == "SV_123"
