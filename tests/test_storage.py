import gzip
import json
from datetime import UTC, datetime

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from ingestion import storage

INGESTED_AT = datetime(2026, 10, 25, 4, 5, 6, tzinfo=UTC)


def test_raw_key_is_hive_partitioned_by_ingest_date():
    key = storage.raw_key("weather", "cpt_cbd", INGESTED_AT)

    assert key == "raw/open_meteo/weather/ingest_date=2026-10-25/cpt_cbd_20261025T040506Z.json.gz"


def test_write_raw_writes_gzipped_json(tmp_path):
    record = {"location_id": "cpt_cbd", "response": {"hourly": {}}}

    path = storage.write_raw(str(tmp_path), "raw/a/b.json.gz", record)

    assert path == str(tmp_path / "raw/a/b.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        assert json.load(f) == record


def test_write_raw_never_overwrites(tmp_path):
    """The raw zone is immutable: a second write to the same key must fail."""
    storage.write_raw(str(tmp_path), "raw/a/b.json.gz", {"v": 1})

    with pytest.raises(FileExistsError):
        storage.write_raw(str(tmp_path), "raw/a/b.json.gz", {"v": 2})

    with gzip.open(tmp_path / "raw/a/b.json.gz", "rt", encoding="utf-8") as f:
        assert json.load(f) == {"v": 1}


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("s3://bucket/weather-pipeline", ("bucket", "weather-pipeline")),
        ("s3://bucket/a/b/", ("bucket", "a/b")),
        ("s3://bucket", ("bucket", "")),
    ],
)
def test_parse_s3_uri(uri, expected):
    assert storage.parse_s3_uri(uri) == expected


@pytest.mark.parametrize("uri", ["./data", "s3://", "s3:///prefix"])
def test_parse_s3_uri_rejects_bad_uris(uri):
    with pytest.raises(ValueError):
        storage.parse_s3_uri(uri)


@pytest.fixture
def s3():
    """A real boto3 S3 client whose calls are intercepted by a Stubber: nothing reaches AWS."""
    client = boto3.client(
        "s3", region_name="eu-west-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


def test_write_raw_s3_puts_conditional_gzipped_object(s3):
    client, stubber = s3
    record = {"location_id": "cpt_cbd", "response": {"hourly": {}}}
    stubber.add_response(
        "put_object",
        {},
        expected_params={
            "Bucket": "bucket",
            "Key": "weather-pipeline/raw/a/b.json.gz",
            "Body": storage.encode_record(record),
            "IfNoneMatch": "*",
            "ContentType": ANY,
        },
    )

    uri = storage.write_raw("s3://bucket/weather-pipeline", "raw/a/b.json.gz", record, client)

    assert uri == "s3://bucket/weather-pipeline/raw/a/b.json.gz"
    assert json.loads(gzip.decompress(storage.encode_record(record))) == record


@pytest.mark.parametrize(
    ("code", "status"), [("PreconditionFailed", 412), ("ConditionalRequestConflict", 409)]
)
def test_write_raw_s3_never_overwrites(s3, code, status):
    """S3 rejecting the conditional write surfaces as FileExistsError, same as local."""
    client, stubber = s3
    stubber.add_client_error("put_object", service_error_code=code, http_status_code=status)

    with pytest.raises(FileExistsError):
        storage.write_raw("s3://bucket/p", "raw/a/b.json.gz", {"v": 2}, client)


def test_write_raw_s3_other_errors_propagate(s3):
    """Other errors (e.g. missing permissions) fail loudly instead of passing as duplicates."""
    client, stubber = s3
    stubber.add_client_error("put_object", service_error_code="AccessDenied", http_status_code=403)

    with pytest.raises(ClientError) as exc_info:
        storage.write_raw("s3://bucket/p", "raw/a/b.json.gz", {}, client)
    assert not isinstance(exc_info.value, FileExistsError)
