"""Read the LAS/COPC header of every .copc.laz file in the listing.

One or two range requests per file (tools/copc_header.py). Results are
cached per dataset in work/headers/<geoid>__<dataset>.parquet and keyed on
(key, etag): a rerun reads only files that are new or whose ETag changed, so
the scheduled sync reads only new tiles. Files that fail the COPC check are
kept with their error, and the build leaves them out of the catalog.

Usage: read_headers.py [--datasets geoid/id ...] [--limit N]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import sys
import time

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

import copc_header
from urllib.parse import quote

from common import HTTPS, WORK, WORKERS

SCHEMA = pa.schema(
    [
        ("key", pa.string()),
        ("size", pa.int64()),
        ("etag", pa.string()),
        ("ok", pa.bool_()),
        ("error", pa.string()),
        ("las_version", pa.string()),
        ("point_format", pa.int8()),
        ("point_count", pa.int64()),
        ("minx", pa.float64()),
        ("miny", pa.float64()),
        ("minz", pa.float64()),
        ("maxx", pa.float64()),
        ("maxy", pa.float64()),
        ("maxz", pa.float64()),
        ("gpstime_min", pa.float64()),
        ("gpstime_max", pa.float64()),
        ("adjusted_gps_time", pa.bool_()),
        ("creation_year", pa.int16()),
        ("creation_doy", pa.int16()),
        ("spacing", pa.float64()),
        ("wkt_sha1", pa.string()),
        ("vlrs", pa.string()),
    ]
)
WKT_SCHEMA = pa.schema([("wkt_sha1", pa.string()), ("wkt", pa.string())])

_POOL = None


def _pool():
    """One urllib3 pool for all threads: plain HTTPS range GETs are far
    cheaper in CPU than boto3 calls, and the bucket allows anonymous reads."""
    global _POOL
    if _POOL is None:
        import urllib3

        _POOL = urllib3.PoolManager(
            maxsize=WORKERS * 2,
            retries=urllib3.Retry(total=8, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504)),
            timeout=urllib3.Timeout(connect=10, read=60),
        )
    return _POOL


def read_one(key, size, etag):
    url = HTTPS + quote(key)

    def get(a, b):
        r = _pool().request("GET", url, headers={"Range": f"bytes={a}-{b}"})
        if r.status not in (200, 206):
            raise IOError(f"HTTP {r.status} for {key}")
        return r.data

    row = {"key": key, "size": size, "etag": etag}
    try:
        h = copc_header.read_header(get, size)
    except copc_header.NotCopc as e:
        row.update(ok=False, error=str(e))
        return row, None
    except Exception as e:  # network: report, the next run retries it
        row.update(ok=None, error=f"{type(e).__name__}: {e}")
        return row, None
    sha = hashlib.sha1(h.wkt.encode()).hexdigest() if h.wkt else None
    row.update(
        ok=True,
        error=None if h.wkt else "no WKT coordinate system VLR",
        las_version=h.version,
        point_format=h.point_format,
        point_count=h.point_count,
        minx=h.minimum[0], miny=h.minimum[1], minz=h.minimum[2],
        maxx=h.maximum[0], maxy=h.maximum[1], maxz=h.maximum[2],
        gpstime_min=h.gpstime_min,
        gpstime_max=h.gpstime_max,
        adjusted_gps_time=h.adjusted_gps_time,
        creation_year=h.creation_year,
        creation_doy=h.creation_doy,
        spacing=h.spacing,
        wkt_sha1=sha,
        vlrs=" ".join(f"{u}/{r}" for u, r, _n in h.vlrs),
    )
    return row, (sha, h.wkt) if sha else None


def dataset_files(listing):
    """{(geoid, dataset): [(key, size, etag), ...]} for every .copc.laz."""
    con = duckdb.connect()
    rows = con.execute(
        f"""SELECT split_part(key,'/',2), split_part(key,'/',3), key, size, etag
            FROM read_parquet('{listing}') WHERE key LIKE '%.copc.laz' ORDER BY key"""
    ).fetchall()
    out = {}
    for g, d, k, s, e in rows:
        out.setdefault((g, d), []).append((k, s, e))
    return out


def cache_path(g, d):
    return WORK / "headers" / f"{g}__{d}.parquet"


def load_cache(path):
    if not path.exists():
        return {}
    t = pq.read_table(path).to_pylist()
    return {(r["key"], r["etag"]): r for r in t if r["ok"] is not None}


def update_wkt(new):
    path = WORK / "headers" / "_wkt.parquet"
    known = {}
    if path.exists():
        known = {r["wkt_sha1"]: r["wkt"] for r in pq.read_table(path).to_pylist()}
    before = len(known)
    known.update(new)
    if len(known) != before or not path.exists():
        rows = sorted(known.items())
        tmp = path.with_suffix(".tmp")
        pq.write_table(
            pa.table({"wkt_sha1": [r[0] for r in rows], "wkt": [r[1] for r in rows]}, WKT_SCHEMA),
            tmp,
        )
        tmp.replace(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listing", default=str(WORK / "sources" / "listing.parquet"))
    ap.add_argument("--datasets", nargs="*", help="geoid/dataset pairs; default all")
    ap.add_argument("--max-new", type=int, default=0, help="stop after reading this many files (0: no limit)")
    args = ap.parse_args()

    (WORK / "headers").mkdir(parents=True, exist_ok=True)
    files = dataset_files(args.listing)
    if args.datasets:
        want = {tuple(x.split("/")) for x in args.datasets}
        files = {k: v for k, v in files.items() if k in want}
    todo_total = 0
    plan = []
    for (g, d), fl in sorted(files.items()):
        cache = load_cache(cache_path(g, d))
        todo = [f for f in fl if (f[0], f[2]) not in cache]
        plan.append(((g, d), fl, cache, todo))
        todo_total += len(todo)
    print(f"{len(plan)} datasets, {todo_total} files to read", file=sys.stderr, flush=True)

    done = failed = 0
    t0 = time.time()
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for (g, d), fl, cache, todo in plan:
            if args.max_new and done >= args.max_new:
                break
            wkts = {}
            if todo:
                for row, wkt in ex.map(lambda f: read_one(*f), todo):
                    if row["ok"] is not None:
                        cache[(row["key"], row["etag"])] = row
                    else:
                        failed += 1
                    if wkt:
                        wkts[wkt[0]] = wkt[1]
                done += len(todo)
            current = {(k, e) for k, _s, e in fl}
            rows = [r for ke, r in sorted(cache.items()) if ke in current]
            path = cache_path(g, d)
            if todo or not path.exists() or len(rows) != len(load_cache(path)):
                tmp = path.with_suffix(".tmp")
                pq.write_table(pa.Table.from_pylist(rows, SCHEMA), tmp, compression="zstd")
                tmp.replace(path)
            if wkts:
                update_wkt(wkts)
            if todo:
                rate = done / max(time.time() - t0, 1e-6)
                print(
                    f"{g}/{d}: {len(todo)} read; {done}/{todo_total} at {rate:.0f}/s; {failed} network failures",
                    file=sys.stderr,
                    flush=True,
                )
    if failed:
        print(f"{failed} files failed on the network; rerun to retry them", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
