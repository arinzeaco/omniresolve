"""PDF bytes in Cloudflare R2, or on local disk when R2 is not configured."""

from pathlib import Path

from app.core.config import settings


def r2_configured() -> bool:
    """True when the four R2 settings needed to reach the bucket are set."""
    return all(
        (
            settings.r2_account_id.strip(),
            settings.r2_access_key_id.strip(),
            settings.r2_secret_access_key.strip(),
            settings.r2_bucket.strip(),
        )
    )


def put_bytes(key: str, data: bytes) -> None:
    """Store a PDF under this key."""
    if r2_configured():
        _r2().put_object(Bucket=settings.r2_bucket, Key=key, Body=data)
        return
    path = _local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def get_bytes(key: str) -> bytes:
    """Read a PDF back from the store that holds it."""
    if r2_configured():
        response = _r2().get_object(Bucket=settings.r2_bucket, Key=key)
        return response["Body"].read()
    return _local_path(key).read_bytes()


def delete_bytes(key: str) -> None:
    """Remove a PDF. A missing local file is ignored."""
    if r2_configured():
        _r2().delete_object(Bucket=settings.r2_bucket, Key=key)
        return
    path = _local_path(key)
    if path.exists():
        path.unlink()


def _r2():
    """S3 client pointed at the account's R2 endpoint."""
    import boto3

    endpoint = settings.r2_endpoint.strip() or (
        f"https://{settings.r2_account_id.strip()}.r2.cloudflarestorage.com"
    )
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key,
        region_name="auto",
    )


def _local_path(key: str) -> Path:
    """Local file for this key. The key cannot climb out of the storage directory."""
    root = Path(settings.document_storage_dir).resolve()
    path = (root / key).resolve()
    if path != root and root not in path.parents:
        raise ValueError("Invalid storage key")
    return path
