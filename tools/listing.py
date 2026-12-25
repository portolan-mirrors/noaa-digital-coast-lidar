"""List every object under laz/ in the upstream bucket.

Writes work/sources/listing.parquet with one row per object: key, size,
etag (quotes removed) and last_modified (UTC). The bucket holds about four
million objects under laz/, so each dataset prefix is listed in its own
thread (common.WORKERS at a time). A full listing takes about ten minutes.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import sys

import pyarrow as pa
import pyarrow.parquet as pq

from common import PREFIX, WORK, WORKERS, BUCKET, s3_client


def _prefixes(s3, prefix):
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=BUCKET, Prefix=prefix, Delimiter="/"
    ):
        out += [c["Prefix"] for c in page.get("CommonPrefixes", [])]
    return out


def _objects(s3, prefix, delimiter=None):
    kw = {"Bucket": BUCKET, "Prefix": prefix}
    if delimiter:
        kw["Delimiter"] = delimiter
    rows = []
    for page in s3.get_paginator("list_objects_v2").paginate(**kw):
        for o in page.get("Contents", []):
            rows.append((o["Key"], o["Size"], o["ETag"].strip('"'), o["LastModified"]))
    return rows


def dataset_prefixes(s3=None):
    """The laz/<geoid>/<dataset>/ prefixes, in listing order."""
    s3 = s3 or s3_client()
    out = []
    for geoid in _prefixes(s3, PREFIX):
        out += _prefixes(s3, geoid)
    return out


def list_all(out_path, only=None):
    from datetime import datetime, timezone

    started = datetime.now(timezone.utc).replace(microsecond=0)
    s3 = s3_client()
    if only:
        # A subset, for CI's test build: these dataset folders and the
        # files at the top of laz/ and of each geoid folder.
        prefixes = [f"{PREFIX}{x.strip('/')}/" for x in only]
    else:
        prefixes = dataset_prefixes(s3)
    rows = _objects(s3, PREFIX, "/") + _objects(s3, PREFIX + "stac/", "/")
    for geoid in {p.rsplit("/", 2)[0] + "/" for p in prefixes}:
        rows += _objects(s3, geoid, "/")
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for part in ex.map(lambda p: _objects(s3, p), prefixes):
            rows += part
    rows.sort()
    table = pa.table(
        {
            "key": [r[0] for r in rows],
            "size": pa.array([r[1] for r in rows], pa.int64()),
            "etag": [r[2] for r in rows],
            "last_modified": pa.array([r[3] for r in rows], pa.timestamp("us", tz="UTC")),
        }
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(out_path)
    (out_path.parent / "listed_at.txt").write_text(started.isoformat().replace("+00:00", "Z") + "\n")
    # A subset listing (CI's test build) must never reach sync/state.json or
    # the bucket; tools/sync.py and tools/publish.py read this marker.
    (out_path.parent / "listing_scope.txt").write_text(
        ("subset " + " ".join(only) if only else "full") + "\n")
    print(f"{len(prefixes)} dataset prefixes, {len(rows)} objects -> {out_path}", file=sys.stderr)
    return table


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(WORK / "sources" / "listing.parquet"))
    ap.add_argument("--only", nargs="*", metavar="GEOID/ID",
                    help="list only these dataset folders (CI's test build)")
    args = ap.parse_args()
    from pathlib import Path

    list_all(Path(args.out), args.only)


if __name__ == "__main__":
    main()
