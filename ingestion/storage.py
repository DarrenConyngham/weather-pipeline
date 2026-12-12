"""Writing raw files under DATA_ROOT, which is a local folder or an s3://bucket/prefix URI."""

import gzip
import json
from datetime import datetime
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# S3 error codes meaning "an object with this key already exists" for a conditional write.
# 412 is the normal answer; 409 means a concurrent write to the same key won the race.
_ALREADY_EXISTS_CODES = {"PreconditionFailed", "ConditionalRequestConflict"}


def raw_key(dataset: str, location_id: str, ingested_at: datetime) -> str:
    """Relative path of a raw file, partitioned by ingest date (Hive-style)."""
    run_ts = ingested_at.strftime("%Y%m%dT%H%M%SZ")
    partition = f"ingest_date={ingested_at:%Y-%m-%d}"
    return f"raw/open_meteo/{dataset}/{partition}/{location_id}_{run_ts}.json.gz"


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split 's3://bucket/some/prefix' into ('bucket', 'some/prefix'). The prefix may be empty."""
    if not uri.startswith("s3://"):
        raise ValueError(f"not an s3:// URI: {uri}")
    bucket, _, prefix = uri.removeprefix("s3://").partition("/")
    if not bucket:
        raise ValueError(f"no bucket in S3 URI: {uri}")
    return bucket, prefix.strip("/")


def encode_record(record: dict) -> bytes:
    """Gzipped JSON bytes. mtime=0 keeps the output identical for identical input."""
    return gzip.compress(json.dumps(record).encode("utf-8"), mtime=0)


def write_raw(data_root: str, key: str, record: dict, s3_client=None) -> str:
    """Write a record as gzipped JSON and return where it went.

    Refuses to overwrite, because the raw zone is immutable: raises FileExistsError if
    the file already exists, for both local and S3 roots.
    """
    if data_root.startswith("s3://"):
        return _write_raw_s3(data_root, key, encode_record(record), s3_client)

    path = Path(data_root) / key
    path.parent.mkdir(parents=True, exist_ok=True)
    # Mode "xb" fails if the file already exists, enforcing append-only at the filesystem level.
    with open(path, "xb") as f:
        f.write(encode_record(record))
    return str(path)


def _write_raw_s3(data_root: str, key: str, body: bytes, s3_client) -> str:
    bucket, prefix = parse_s3_uri(data_root)
    object_key = f"{prefix}/{key}" if prefix else key
    client = s3_client or boto3.client("s3")
    try:
        # IfNoneMatch="*" makes S3 itself reject the write if the key already exists.
        # Checking first and then writing would leave a gap where two runs could both write.
        client.put_object(
            Bucket=bucket,
            Key=object_key,
            Body=body,
            IfNoneMatch="*",
            # No ContentEncoding=gzip on purpose: some HTTP clients would then unzip the
            # file on download, and readers that expect a .gz file would fail.
            ContentType="application/gzip",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in _ALREADY_EXISTS_CODES:
            raise FileExistsError(f"s3://{bucket}/{object_key} already exists") from exc
        raise
    return f"s3://{bucket}/{object_key}"
