#!/usr/bin/env python3
"""Keep the mirror current with NOAA's bucket. Run by .github/workflows/sync.yml.

    python3 tools/sync.py probe              # did the bucket change?
    python3 tools/sync.py prepare            # rebuild; write the new state
    python3 tools/sync.py prepare --dry-run  # rebuild and report; keep the state
    python3 tools/sync.py record             # after a build by hand: write the state

**probe** lists `s3://noaa-nos-coastal-lidar-pds/laz/` (tools/listing.py:
about four million objects, so about 4,000 anonymous LIST requests and ten
minutes) and hashes each dataset folder's keys, ETags and sizes, plus the
ETags of NOAA's dataset table (`laz/index.html`) and STAC root. It compares
the hashes with `sync/state.json`. Equal means nothing upstream changed,
and the run stops there, having downloaded nothing but the listing. A new
dataset folder, a new or replaced tile and a changed metadata file all move
a hash.

**prepare** rebuilds the whole catalog from caches that the published
catalog itself carries, so it reads from NOAA only what changed:

1. The COPC headers: `index/tile-headers.parquet` and
   `index/tile-crs.parquet` are split back into the header cache, keyed on
   key and ETag. tools/read_headers.py then range-reads only the tiles whose
   key or ETag is new.
2. The sample checksums: the `sample` asset of each published dataset item
   gives its key, size and sha256. tools/samples.py streams a tile only when
   a dataset's median tile changed.
3. NOAA's metadata (dataset table, ISO records, STAC collections) is fetched
   again; it is a few thousand small files.

Then tools/build_tiles.py, tools/build_catalog.py, tools/build_visuals.py
and tools/finalize.py run as in a build by hand. A dataset whose files did
not change rebuilds to the same bytes, so tools/publish.py uploads only what
differs. Thumbnails are the tracked ones in catalog/; a run does not redraw
them.

Nothing here needs credentials. The workflow signs in after prepare and the
gates, then publishes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import site_config as cfg  # noqa: E402
from common import HTTPS, WORK  # noqa: E402

STATE = ROOT / "sync" / "state.json"
LISTING = WORK / "sources" / "listing.parquet"
PY = sys.executable


def run(*args: str) -> None:
    print("+ " + " ".join(args), file=sys.stderr, flush=True)
    subprocess.run([PY, *args], check=True, cwd=ROOT / "tools")


def output(**kv) -> None:
    """Step outputs for GitHub Actions, and a line on stdout."""
    path = os.environ.get("GITHUB_OUTPUT")
    for k, v in kv.items():
        v = str(v).lower() if isinstance(v, bool) else str(v)
        print(f"{k}={v}")
        if path:
            with open(path, "a") as f:
                f.write(f"{k}={v}\n")


def digests(listing: Path = LISTING) -> dict[str, str]:
    """One hash per dataset folder (`<geoid>/<id>`), over its keys, ETags and
    sizes, plus one over the files at the top of laz/ and laz/stac/."""
    import duckdb

    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    rows = con.execute(f"""
        SELECT CASE WHEN regexp_matches(key, '^laz/[^/]+/[0-9]+/')
                    THEN split_part(key, '/', 2) || '/' || split_part(key, '/', 3)
                    ELSE '_root' END AS ds,
               key, etag, size
        FROM read_parquet('{listing}')
        WHERE regexp_matches(key, '^laz/[^/]+/[0-9]+/')
           OR regexp_matches(key, '^laz/[^/]+$') OR regexp_matches(key, '^laz/stac/[^/]+$')
        ORDER BY ds, key""").fetchall()
    out: dict[str, hashlib._Hash] = {}
    for ds, key, etag, size in rows:
        h = out.setdefault(ds, hashlib.sha256())
        h.update(f"{key}\t{etag}\t{size}\n".encode())
    return {k: v.hexdigest()[:20] for k, v in sorted(out.items())}


def listing_digest(d: dict[str, str]) -> str:
    """One hash over the per-folder digests: what a build was made from."""
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:20]


def full_listing() -> bool:
    scope = WORK / "sources" / "listing_scope.txt"
    return scope.exists() and scope.read_text().strip() == "full"


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {"datasets": {}}


def diff(old: dict[str, str], new: dict[str, str]) -> dict[str, list[str]]:
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": sorted(k for k in set(old) & set(new) if old[k] != new[k]),
    }


def probe(args) -> int:
    run("listing.py")
    new = digests()
    d = diff(load_state().get("datasets", {}), new)
    n = sum(len(v) for v in d.values())
    report = {"listed_at": (WORK / "sources" / "listed_at.txt").read_text().strip(), **d}
    (WORK / "build").mkdir(parents=True, exist_ok=True)
    (WORK / "build" / "sync-probe.json").write_text(json.dumps(report, indent=1))
    print(f"{n} dataset folders changed: {len(d['added'])} added, {len(d['changed'])} changed, "
          f"{len(d['removed'])} removed", file=sys.stderr)
    output(due=bool(n) or args.force, changed_folders=n)
    return 0


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as r:
        return r.read()


def restore_caches() -> None:
    """The header cache and sample checksums, from the published catalog."""
    import duckdb
    import pyarrow.parquet as pq

    hdir = WORK / "headers"
    hdir.mkdir(parents=True, exist_ok=True)
    tmp = WORK / "scratch"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        for name in ("tile-headers.parquet", "tile-crs.parquet"):
            (tmp / name).write_bytes(fetch(cfg.public_url(f"index/{name}")))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print("no published header cache; every header is read again", file=sys.stderr)
            return
        raise
    con = duckdb.connect()
    folders = [r[0] for r in con.execute(
        f"SELECT DISTINCT split_part(key, '/', 2) || '__' || split_part(key, '/', 3) "
        f"FROM read_parquet('{tmp / 'tile-headers.parquet'}') ORDER BY 1").fetchall()]
    from build_tiles import copc_folders
    listed = copc_folders(con, LISTING)
    for f in folders:
        g, d = f.split("__")
        dest = hdir / f"{f}.parquet"
        if dest.exists() or (g, d) not in listed:  # removed or moved upstream
            continue
        con.execute(f"""COPY (SELECT * FROM read_parquet('{tmp / 'tile-headers.parquet'}')
                              WHERE key LIKE 'laz/{g}/{d}/%' ORDER BY key)
                        TO '{dest}' (FORMAT parquet, COMPRESSION zstd)""")
    wkt = hdir / "_wkt.parquet"
    if not wkt.exists():
        pq.write_table(pq.read_table(tmp / "tile-crs.parquet"), wkt)
    print(f"restored the header cache of {len(folders)} datasets", file=sys.stderr)

    # Samples: key, size and sha256 from each published item's sample asset;
    # the ETag from the header cache, so a replaced file is hashed again.
    samples_path = WORK / "build" / "samples.json"
    samples = json.loads(samples_path.read_text()) if samples_path.exists() else {}
    root = json.loads(fetch(cfg.public_url("catalog.json")))
    etags = dict(con.execute(
        f"SELECT key, etag FROM read_parquet('{tmp / 'tile-headers.parquet'}')").fetchall())
    n = 0
    for dec in (l for l in root["links"] if l["rel"] == "child" and "index/" not in l["href"]):
        dec_rel = dec["href"].removeprefix("./").rsplit("/", 1)[0]
        dec_doc = json.loads(fetch(cfg.public_url(dec["href"].removeprefix("./"))))
        for y in (l for l in dec_doc["links"] if l["rel"] == "child"):
            year_rel = f"{dec_rel}/{y['href'].removeprefix('./').rsplit('/', 1)[0]}"
            (tmp / "items.parquet").write_bytes(fetch(cfg.public_url(f"{year_rel}/items.parquet")))
            for href, size, checksum, folder in con.execute(f"""
                    SELECT assets.sample.href, assets.sample."file:size", assets.sample."file:checksum",
                           "dav:geoid_folder" || '__' || CAST("dav:id" AS VARCHAR)
                    FROM read_parquet('{tmp / 'items.parquet'}')""").fetchall():
                key = unquote(href.removeprefix(HTTPS))
                if folder not in samples and key in etags:
                    samples[folder] = {"key": key, "size": size, "checksum": checksum, "etag": etags[key]}
                    n += 1
    samples_path.parent.mkdir(parents=True, exist_ok=True)
    samples_path.write_text(json.dumps(samples, indent=0, sort_keys=True))
    print(f"restored {n} sample checksums", file=sys.stderr)


def prepare(args) -> int:
    if not LISTING.exists() or not full_listing():
        run("listing.py")
    new = digests()
    d = diff(load_state().get("datasets", {}), new)
    restore_caches()
    run("fetch_metadata.py")
    run("read_headers.py")
    run("build_tiles.py")
    run("samples.py")
    run("build_catalog.py")
    run("build_visuals.py")
    run("finalize.py")
    stats = json.loads((WORK / "build" / "stats.json").read_text())
    report = {**d, "stats": stats}
    (WORK / "build" / "sync-report.json").write_text(json.dumps(report, indent=1))
    # A forced run publishes too: a change to the build, the docs or the
    # styles ships with an unchanged listing. publish.py uploads only the
    # bytes that differ.
    changed = any(d.values()) or args.force
    state_changed = False
    if not args.dry_run:
        state = {"listed_at": (WORK / "sources" / "listed_at.txt").read_text().strip(),
                 "datasets": new, "stats": stats}
        old = load_state()
        # The stats too: a build change can move the counts with the same
        # listing, and publish.py checks the build against them.
        state_changed = old.get("datasets") != new or old.get("stats") != stats
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    output(changed=changed and not args.dry_run, state_changed=state_changed)
    return 0


def record(args) -> int:
    """Write sync/state.json from the listing and build in work/, after a
    build by hand."""
    if not full_listing():
        print("the listing in work/sources is a subset (listing.py --only); a subset build is never "
              "recorded. Run listing.py without --only and build again.", file=sys.stderr)
        return 1
    stats = json.loads((WORK / "build" / "stats.json").read_text())
    new = digests()
    if stats.get("listing_digest") != listing_digest(new):
        print("work/build was built from another listing; build again", file=sys.stderr)
        return 1
    listed_at = (WORK / "sources" / "listed_at.txt").read_text().strip()
    old = load_state()
    if old.get("listed_at", "") > listed_at and old.get("datasets") != new:
        print(f"sync/state.json records a newer listing ({old['listed_at']}) than work/ ({listed_at}); "
              "run listing.py and build again, then record", file=sys.stderr)
        return 1
    state = {"listed_at": listed_at, "datasets": new, "stats": stats}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    print(f"recorded {len(state['datasets'])} folders", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe")
    p.add_argument("--force", action="store_true", help="report due even when nothing changed")
    q = sub.add_parser("prepare")
    q.add_argument("--dry-run", action="store_true", help="rebuild and report; do not write sync/state.json")
    q.add_argument("--force", action="store_true", help="publish even when the listing is unchanged")
    sub.add_parser("record", help="write sync/state.json after a build by hand")
    args = ap.parse_args()
    return {"probe": probe, "prepare": prepare, "record": record}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
