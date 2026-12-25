"""Shared paths and the anonymous S3 client for the NOAA coastal lidar bucket."""
from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("NDCL_WORK", REPO / "work"))
BUCKET = "noaa-nos-coastal-lidar-pds"
BUCKET_REGION = "us-east-1"
HTTPS = f"https://{BUCKET}.s3.amazonaws.com/"
PREFIX = "laz/"
# The repository's limit on parallel requests to the upstream bucket.
WORKERS = int(os.environ.get("NDCL_WORKERS", "16"))


def s3_client():
    """An unsigned boto3 client: the bucket is public, and requests are anonymous."""
    import boto3
    from botocore import UNSIGNED
    from botocore.config import Config

    return boto3.session.Session().client(
        "s3",
        region_name=BUCKET_REGION,
        config=Config(
            signature_version=UNSIGNED,
            max_pool_connections=WORKERS * 2,
            retries={"max_attempts": 10, "mode": "adaptive"},
        ),
    )
