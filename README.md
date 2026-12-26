# NOAA Digital Coast coastal lidar (COPC): a Portolan mirror

[Open in data browser](https://browser.portolan-sdi.org/#/external/data.source.coop/portolan-mirrors/noaa-digital-coast-lidar/catalog.json) ·
[Source repository](https://github.com/portolan-mirrors/noaa-digital-coast-lidar) ·
[Report a problem](https://github.com/portolan-mirrors/noaa-digital-coast-lidar/issues) ·
[Hosting repository](https://source.coop/portolan-mirrors/noaa-digital-coast-lidar)

This repository builds a [Portolan](https://www.portolan-sdi.org/) catalog of
the lidar point clouds that the NOAA Office for Coastal Management
distributes through [Digital Coast](https://coast.noaa.gov/digitalcoast/data/coastallidar.html)
and the [Registry of Open Data on AWS](https://registry.opendata.aws/noaa-coastal-lidar/).
It publishes to Source Cooperative at
`https://data.source.coop/portolan-mirrors/noaa-digital-coast-lidar/catalog.json`.

Every dataset NOAA serves as COPC (Cloud-Optimized Point Cloud) is linked in
place in NOAA's bucket, `s3://noaa-nos-coastal-lidar-pds/laz/`. No point
data is copied. The mirror hosts the STAC JSON, a dataset and tile index as
GeoParquet, one STAC-GeoParquet tile table per dataset, footprint PMTiles,
styles, thumbnails and docs. The counts, the licence statement and the
datasets left out (those without COPC) are in the published
[catalog README](https://data.source.coop/portolan-mirrors/noaa-digital-coast-lidar/README.md),
which the build computes. Contact: [nissim@radiant.earth](mailto:nissim@radiant.earth).

## What the build does

Eight steps, each a script in `tools/`, run from that directory. Each
reads what the one before wrote under `work/`. The tests and
`tools/publish.py` always read the repository's `work/`, so to build on
another disk make `work` a symlink to it (`.gitignore` allows that) rather
than setting `NDCL_WORK`, which only the build steps read.

| Step | Script | Writes | Notes |
|---|---|---|---|
| 1 | `listing.py` | `work/sources/listing.parquet` | Every object under `laz/`: key, size, ETag, LastModified. About ten minutes, 16 threads. `--only GEOID/ID ...` lists a subset. |
| 2 | `fetch_metadata.py` | `work/sources/datasets.json`, `work/sources/meta/` | NOAA's dataset table (`laz/index.html`), the ISO 19115-2 records and the per-dataset STAC collections, cached by ETag. |
| 3 | `read_headers.py` | `work/headers/` | Two range requests at most per `.copc.laz` (the first 4 KiB, and the EVLRs when the WKT is there). Parses the LAS 1.4 header and the COPC info record (`copc_header.py`), and refuses anything that is not COPC 1.0. Cached by key and ETag. About 100 files a second at 16 threads, so a first read of every file takes most of a day. |
| 4 | `build_tiles.py` | `work/build/tiles/`, `work/build/summary/` | One tile table and summary per dataset: footprints reprojected from each file's own WKT, UTC times from adjusted GPS time, counts. |
| 5 | `samples.py` | `work/build/samples.json` | Streams each dataset's median-size tile through sha256, for the `sample` asset's checksum. The bytes are discarded. |
| 6 | `build_catalog.py` | `work/build/catalog/` | The STAC tree, the index GeoParquet, the item indexes and the docs (`docs.py`). |
| 7 | `build_visuals.py` | `footprints.pmtiles`, `styles/` | tippecanoe and tile-join per collection. |
| 8 | `finalize.py` | sizes and checksums | Registers the visual assets and writes `file:size` and sha256 `file:checksum` on every local asset. |

Thumbnails are drawn by `tools/thumbnails.sh` with chiitiler (the
portolan-thumbnails skill), looked at, and committed under `catalog/`. The
build copies `catalog/` (the root `catalog.json` and the thumbnails) into
the tree. Rerun steps 6 and 8 after drawing them.

Dependencies: Python 3.12 or newer with `requirements.txt`, tippecanoe 2.x
with tile-join, and DuckDB's spatial extension (downloaded on first use).
Run steps 4 and 6 under a memory limit, for example
`systemd-run --user --scope -p MemoryMax=40G`.

## Layout of the catalog

```
catalog.json
index/                     every dataset and tile: datasets.parquet, tiles.parquet,
                           tile-headers.parquet, tile-crs.parquet, footprints.pmtiles
<decade>s/catalog.json
  <year>/collection.json   one collection per start year, items.parquet
    [<place>/catalog.json] in years with 20 or more datasets
      dav-<id>/dav-<id>.json   one item per NOAA dataset
      dav-<id>/tiles.parquet   STAC-GeoParquet, one row per COPC tile
```

Each dataset item has a `sample` asset, one COPC tile, so a STAC client (and
the Portolan browser's external COPC viewers) can open a point cloud without
reading the tile table.

## Publishing by hand

`tools/publish.py` refuses a build unless it came from a full listing (not
`listing.py --only`), from the listing whose per-folder digests
`sync/state.json` records, and with the dataset and tile counts recorded
there. So CI's five-dataset test build, or a build made before pulling a
newer sync commit, is refused. After a full listing and a full build by
hand, record the state, and check the counts it wrote:

```bash
.venv/bin/python tools/sync.py record
git diff sync/state.json
```

`record` refuses a subset listing and a build made from another listing.

CI writes to the bucket (`write_prefix` in `catalog.publish.yaml`) with the
org OIDC role. A maintainer writes through the Source Cooperative gateway
with an AWS profile whose `credential_process` is the `source-coop` CLI, so
a long upload refreshes its credentials instead of expiring:

```ini
# ~/.aws/config
[profile source-coop-proxy]
credential_process = source-coop creds
endpoint_url = https://data.source.coop
region = us-west-2
```

```bash
(
  unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
  export AWS_PROFILE=source-coop-proxy
  export PUBLISH_WRITE_PREFIX=s3://portolan-mirrors/noaa-digital-coast-lidar
  export PUBLISH_ENDPOINT_URL=https://data.source.coop
  .venv/bin/python tools/publish.py              # dry run
  .venv/bin/python tools/publish.py --confirm    # upload
)
```

Publishing compares size and MD5 with the bucket's ETags and uploads only
what changed. It never deletes. When `--confirm` exits 0, commit and push
`sync/state.json` to `main`, so the next scheduled probe starts from it.
Do not commit it when the publish failed: the next probe would then see no
change and never publish the missing files.

## How this mirror stays current

NOAA adds datasets and reprocesses old ones with no stated schedule.
`.github/workflows/sync.yml` runs every Monday at 05:17 UTC. Run it by hand
with `force` to rebuild and publish with an unchanged listing (after a change
to the build, the docs or the styles), or with `dry_run` to rebuild and
report without publishing.

1. **Probe.** `tools/sync.py probe` lists `laz/` (about 4,000 anonymous
   LIST requests) and hashes each dataset folder's keys, ETags and sizes.
   It compares the hashes with `sync/state.json`. A new dataset, a new or
   replaced tile and a changed metadata file each move a hash. When none
   moved, the run skips the rebuild and the publish, but still runs the
   live check of step 4.
2. **Rebuild.** `tools/sync.py prepare` restores the header cache from the
   published `index/tile-headers.parquet` and `index/tile-crs.parquet`, and
   the sample checksums from the published items. It then runs the eight
   steps, so only new or replaced tiles are read from NOAA and only new
   samples are hashed. Unchanged datasets rebuild to the same bytes: each
   item's `updated` is the newest LastModified of its dataset's files.
3. **Gates.** `tests/run_all.py` and the documented queries on the build.
4. **Publish.** The job assumes
   `arn:aws:iam::939788573396:role/source-coop-portolan-mirrors` through
   GitHub OIDC (`id-token: write`, no secrets), publishes with
   `tools/publish.py --confirm`. Every run, published or not, then runs
   `tests/test_queries.py --live`: the documented queries and claim checks
   against the published catalog, and a header range read of one linked
   COPC file per geoid folder in NOAA's bucket. A failure there opens the
   sync issue like any other.
5. **Record.** A second job, with the only repository write token and no
   cloud credentials, commits `sync/state.json`.

A failed run opens one "Scheduled sync failed" issue, or comments on the
open one. Nothing after the failed step runs, so a failure before
**Publish** leaves the bucket and `sync/state.json` as they were, and the
next run tries again. A failure during or after **Publish** can leave the
bucket ahead of git: run the workflow again with `force`, which rebuilds,
republishes only the bytes that differ, and commits the state. Thumbnails are not redrawn by the sync; redraw one by hand when a
year gains datasets.

A dataset that NOAA removes drops out at the next rebuild (the dataset set
comes from the listing). Its published JSON stays in the bucket, since
publishing never deletes; remove it by hand.

## Tests

`python3 tests/run_all.py` runs the offline unit checks (header parser,
GPS time, Hilbert order, sync digests, docs helpers), the publish contract,
and on the build in `publish_dir`: links, item indexes
(`tests/test_item_indexes.py` fails when a collection with items lacks its
`items.parquet`), STAC validation and rashid. `tests/test_queries.py
--local-data` runs every SQL block and claim check in the generated docs
against the build; `--live` reads the published docs of the root, the index, each decade and
the first year of each decade, and runs their queries against the bucket.

CI (`.github/workflows/ci.yml`) builds a five-dataset catalog from NOAA's
bucket with the same eight steps and runs all of these on it.

## Browser access

Every linked file must be readable from a web page. NOAA's bucket answers a
cross-origin range GET with `206` and `Access-Control-Allow-Origin: *`.
`Range` is a CORS-safelisted header for a single range, so browsers send no
preflight. NOAA's CORS rule does not expose `Content-Range` or allow
`Range` in a preflight (an `OPTIONS` with
`Access-Control-Request-Headers: range` gets `403`), which a client that
sends custom headers would need.

## License

Apache-2.0, covering the tooling in this repository. The data carries
NOAA's terms, quoted in the published catalog README.
