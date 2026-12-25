"""Pick one sample COPC tile per dataset and hash it.

Each dataset item carries one tile as a `sample` asset, so a reader can open
a tile of the dataset straight from the data browser (copc.io, Potree)
before querying the tile index. The sample is the tile whose size is
closest to the dataset's median tile size (ties: the first in the index).

The asset needs `file:checksum`. Most tiles were uploaded in parts, so their
ETag is not a digest; this tool streams the sample once and records its
sha256 in work/build/samples.json, keyed on key and ETag, so a rerun hashes
only new or changed samples.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import sys
from urllib.parse import quote

import duckdb
import urllib3

from common import HTTPS, WORK, WORKERS

TILES = WORK / "build" / "tiles"
CACHE = WORK / "build" / "samples.json"


def choose(path) -> dict:
    con = duckdb.connect()
    row = con.execute(
        f"""WITH t AS (SELECT row_number() OVER () AS i, key, size, etag FROM read_parquet('{path}')),
                 m AS (SELECT quantile_disc(size, 0.5) AS med FROM t)
            SELECT key, size, etag FROM t, m ORDER BY abs(size - med), i LIMIT 1"""
    ).fetchone()
    if row is None:  # every tile of the dataset failed the checks
        return None
    return {"key": row[0], "size": row[1], "etag": row[2]}


_http = urllib3.PoolManager(maxsize=WORKERS * 2, retries=urllib3.Retry(total=8, backoff_factor=1))


def sha256_of(key: str, size: int) -> str:
    h = hashlib.sha256()
    r = _http.request("GET", HTTPS + quote(key), preload_content=False)
    if r.status != 200:
        raise IOError(f"HTTP {r.status} for {key}")
    n = 0
    for chunk in r.stream(1 << 20):
        h.update(chunk)
        n += len(chunk)
    r.release_conn()
    if n != size:
        raise IOError(f"{key}: read {n} bytes, listing says {size}")
    return "1220" + h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.parse_args()
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    picks = {}
    for p in sorted(TILES.glob("*__*.parquet")):
        pick = choose(p)
        if pick:
            picks[p.stem] = pick
    todo = [(ds, s) for ds, s in picks.items()
            if cache.get(ds, {}).get("key") != s["key"] or cache[ds].get("etag") != s["etag"]]
    print(f"{len(picks)} datasets, {len(todo)} samples to hash", file=sys.stderr, flush=True)

    def one(t):
        ds, s = t
        return ds, dict(s, checksum=sha256_of(s["key"], s["size"]))

    done = 0
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for ds, s in ex.map(one, todo):
            cache[ds] = s
            done += 1
            if done % 50 == 0:
                CACHE.write_text(json.dumps(cache, indent=0, sort_keys=True))
                print(f"{done}/{len(todo)}", file=sys.stderr, flush=True)
    cache = {k: v for k, v in cache.items() if k in picks}
    CACHE.write_text(json.dumps(cache, indent=0, sort_keys=True))


if __name__ == "__main__":
    main()
