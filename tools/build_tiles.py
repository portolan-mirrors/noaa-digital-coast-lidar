"""Stage 1 of the build: one flat tile table per dataset, plus a summary.

Reads the bucket listing, the cached COPC headers and the WKT table, and
writes for each dataset with .copc.laz files:

- work/build/tiles/<geoid>__<id>.parquet: one row per tile that passed the
  COPC header check, with its lon/lat footprint (the header's bounding box
  reprojected from the file's own coordinate system), times and header facts.
- work/build/summary/<geoid>__<id>.json: counts, extent, times, coordinate
  systems, the dataset footprint (union of tile footprints) and the tiles
  that failed the check.

A dataset is rebuilt only when its header cache changed, so the sync
rebuilds only the datasets whose listing moved.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
from collections import Counter
from urllib.parse import quote

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely
import shapely.errors

import geoparquet
import tiles as T
from common import HTTPS, WORK

HEADERS = WORK / "headers"
OUT_TILES = WORK / "build" / "tiles"
OUT_SUMMARY = WORK / "build" / "summary"
BUILD_VERSION = "8"  # bump to force every dataset to rebuild

TILE_SCHEMA = pa.schema([
    ("dataset_id", pa.string()),
    ("tile_id", pa.string()),
    ("href", pa.string()),
    ("key", pa.string()),
    ("size", pa.int64()),
    ("etag", pa.string()),
    ("checksum", pa.string()),
    ("point_count", pa.int64()),
    ("las_version", pa.string()),
    ("point_format", pa.int8()),
    ("spacing", pa.float64()),
    ("native_minx", pa.float64()),
    ("native_miny", pa.float64()),
    ("native_minz", pa.float64()),
    ("native_maxx", pa.float64()),
    ("native_maxy", pa.float64()),
    ("native_maxz", pa.float64()),
    ("crs_name", pa.string()),
    ("horizontal_epsg", pa.int32()),
    ("vertical_epsg", pa.int32()),
    ("start_datetime", pa.timestamp("s", tz="UTC")),
    ("end_datetime", pa.timestamp("s", tz="UTC")),
    ("time_source", pa.string()),
    ("upstream_stac_item", pa.string()),
    ("geometry", pa.binary()),
    ("bbox", geoparquet.BBOX_TYPE),
])


def _wkts():
    return {r["wkt_sha1"]: r["wkt"] for r in pq.read_table(HEADERS / "_wkt.parquet").to_pylist()}


def _year_window(rec):
    """The years a tile time may fall in: the table's year range, one either side."""
    label = (rec.get("year_label") or "").replace(" ", "")
    years = [int(x) for x in label.split("-") if x.isdigit()]
    iso = rec.get("iso") or {}
    for k in ("time_begin", "time_end"):
        if iso.get(k) and iso[k][:4].isdigit():
            years.append(int(iso[k][:4]))
    if not years:
        return 1990, 2100
    return min(years) - 1, max(years) + 1


def build_dataset(g, d, rec, stac_items, wkts):
    rows = pq.read_table(HEADERS / f"{g}__{d}.parquet").to_pylist()
    good = [r for r in rows if r["ok"] and r["wkt_sha1"]]
    bad = [{"key": r["key"], "error": r["error"] or "no coordinate system"} for r in rows
           if not (r["ok"] and r["wkt_sha1"])]
    lo, hi = _year_window(rec)

    by_wkt: dict[str, list[int]] = {}
    for i, r in enumerate(good):
        by_wkt.setdefault(r["wkt_sha1"], []).append(i)
    rings = [None] * len(good)
    crs = {}
    for sha, idx in by_wkt.items():
        crs[sha] = T.crs_info(wkts[sha])
        sub = [good[i] for i in idx]
        # A tile whose points all share one x or y (a tile of one point) has
        # a box with no area. Pad such a box by half a unit of the file's
        # coordinate system each side so the tile still has a footprint.
        minx = np.array([r["minx"] for r in sub], dtype=float)
        maxx = np.array([r["maxx"] for r in sub], dtype=float)
        miny = np.array([r["miny"] for r in sub], dtype=float)
        maxy = np.array([r["maxy"] for r in sub], dtype=float)
        pad = 0.5 if not crs[sha]["is_geographic"] else 0.5 / 111_000
        flat_x, flat_y = maxx <= minx, maxy <= miny
        minx, maxx = np.where(flat_x, minx - pad, minx), np.where(flat_x, maxx + pad, maxx)
        miny, maxy = np.where(flat_y, miny - pad, miny), np.where(flat_y, maxy + pad, maxy)
        fp = T.footprints(wkts[sha], minx, miny, maxx, maxy)
        for j, i in enumerate(idx):
            rings[i] = fp[j]

    keep, geoms = [], []
    for i, r in enumerate(good):
        ring = rings[i]
        if not np.all(np.isfinite(ring)) or np.abs(ring[:, 1]).max() > 90:
            bad.append({"key": r["key"], "error": "footprint does not reproject to lon/lat"})
            continue
        poly = T.ring_polygon(ring)
        if not poly.is_valid or poly.area == 0:
            poly = T.polygonal(shapely.make_valid(poly))
            if poly.is_empty or poly.area == 0:
                bad.append({"key": r["key"], "error": "empty footprint (zero-area header box)"})
                continue
        keep.append(r)
        geoms.append(poly)

    n = len(keep)
    starts, ends, sources = [], [], []
    for r in keep:
        s = e = None
        src = None
        if r["adjusted_gps_time"]:
            s, e = T.gps_to_utc(r["gpstime_min"]), T.gps_to_utc(r["gpstime_max"])
            if s and e and lo <= s.year <= hi and lo <= e.year <= hi and s <= e:
                src = "gps"
            else:
                s = e = None
        starts.append(s)
        ends.append(e)
        sources.append(src)

    tile_ids = [r["key"].rsplit("/", 1)[1][: -len(".copc.laz")] for r in keep]
    if len(set(tile_ids)) != len(tile_ids):
        prefix = f"laz/{g}/{d}/"
        tile_ids = [r["key"][len(prefix):-len(".copc.laz")].replace("/", "-") for r in keep]
    if len(set(tile_ids)) != len(tile_ids):
        raise SystemExit(f"{g}/{d}: tile ids are not unique")

    bounds = shapely.bounds(np.array(geoms, dtype=object)) if n else np.zeros((0, 4))
    order = geoparquet.hilbert_order((bounds[:, 0] + bounds[:, 2]) / 2, (bounds[:, 1] + bounds[:, 3]) / 2) if n else []
    keep = [keep[i] for i in order]
    geoms = [geoms[i] for i in order]
    starts = [starts[i] for i in order]
    ends = [ends[i] for i in order]
    sources = [sources[i] for i in order]
    tile_ids = [tile_ids[i] for i in order]
    bounds = bounds[order] if n else bounds

    table = pa.table({
        "dataset_id": [d] * n,
        "tile_id": tile_ids,
        "href": [HTTPS + quote(r["key"]) for r in keep],
        "key": [r["key"] for r in keep],
        "size": [r["size"] for r in keep],
        "etag": [r["etag"] for r in keep],
        "checksum": [T.md5_multihash(r["etag"]) for r in keep],
        "point_count": [r["point_count"] for r in keep],
        "las_version": [r["las_version"] for r in keep],
        "point_format": [r["point_format"] for r in keep],
        "spacing": [r["spacing"] for r in keep],
        "native_minx": [r["minx"] for r in keep],
        "native_miny": [r["miny"] for r in keep],
        "native_minz": [r["minz"] for r in keep],
        "native_maxx": [r["maxx"] for r in keep],
        "native_maxy": [r["maxy"] for r in keep],
        "native_maxz": [r["maxz"] for r in keep],
        "crs_name": [crs[r["wkt_sha1"]]["name"] for r in keep],
        "horizontal_epsg": [crs[r["wkt_sha1"]]["horizontal_epsg"] for r in keep],
        "vertical_epsg": [crs[r["wkt_sha1"]]["vertical_epsg"] for r in keep],
        "start_datetime": starts,
        "end_datetime": ends,
        "time_source": sources,
        "upstream_stac_item": [stac_items.get(r["key"].rsplit("/", 1)[1]) for r in keep],
        "geometry": [shapely.to_wkb(gm) for gm in geoms],
        "bbox": geoparquet.bbox_array(bounds[:, 0], bounds[:, 1], bounds[:, 2], bounds[:, 3]),
    }, schema=TILE_SCHEMA)
    types = {gm.geom_type for gm in geoms} or {"Polygon"}
    geoparquet.write(table, OUT_TILES / f"{g}__{d}.parquet", types)

    # Tiles whose header box is stretched by stray points far from the rest
    # (one CT tile's box runs 330 km out to sea). Their tile rows keep the
    # header box, which is what the file says; the dataset footprint and the
    # item bbox leave them out, so a search far offshore does not match.
    outlier = T.bounds_outliers(T.unwrapped_bounds(geoms)) if n else np.zeros(0, dtype=bool)
    core = [gm for gm, o in zip(geoms, outlier) if not o]
    core_bounds = bounds[~outlier] if n else bounds
    # Dataset footprint: the union of tile footprints, simplified to ~30 m.
    if n:
        snapped = [T.polygonal(x) for x in shapely.set_precision(np.array(core, dtype=object), 1e-7)]
        union = T.polygonal(shapely.union_all(np.array([x for x in snapped if not x.is_empty], dtype=object)))
        foot = T.polygonal(shapely.simplify(union, 0.0003, preserve_topology=True))
        if not foot.is_valid:
            # Simplified parts can overlap. make_valid fails on some of
            # those ("mixed-dimension"), so fall back to a zero buffer.
            try:
                foot = T.polygonal(shapely.make_valid(foot))
            except shapely.errors.GEOSException:
                foot = T.polygonal(foot.buffer(0))
        foot = shapely.normalize(foot)
    else:
        foot = None
    wkt_count = Counter(r["wkt_sha1"] for r in keep)
    main = wkt_count.most_common(1)[0][0] if keep else None
    t_s = [s for s in starts if s]
    t_e = [e for e in ends if e]
    summary = {
        "geoid": g,
        "id": d,
        "build_version": BUILD_VERSION,
        "tiles": n,
        "bytes": int(sum(r["size"] for r in keep)),
        "points": int(sum(r["point_count"] for r in keep)),
        "single_part_checksums": int(sum(1 for r in keep if T.md5_multihash(r["etag"]))),
        "bbox": [float(bounds[:, 0].min()), float(bounds[:, 1].min()),
                 float(bounds[:, 2].max()), float(bounds[:, 3].max())] if n else None,
        "bbox_core": [float(core_bounds[:, 0].min()), float(core_bounds[:, 1].min()),
                      float(core_bounds[:, 2].max()), float(core_bounds[:, 3].max())] if n else None,
        "outlier_tiles": [tile_ids[i] for i in np.flatnonzero(outlier)],
        "z_range": [float(min(r["minz"] for r in keep)), float(max(r["maxz"] for r in keep))] if n else None,
        "start": min(t_s).isoformat() if t_s else None,
        "end": max(t_e).isoformat() if t_e else None,
        "tiles_with_gps_time": len(t_s),
        "point_formats": dict(Counter(str(r["point_format"]) for r in keep)),
        "las_versions": dict(Counter(r["las_version"] for r in keep)),
        "crs": [dict(crs[sha], tiles=c, wkt_sha1=sha) for sha, c in wkt_count.most_common()],
        "main_wkt_sha1": main,
        "footprint_wkb_hex": shapely.to_wkb(foot, hex=True) if foot is not None else None,
        "failed": bad,
        "inputs": input_digest(rec, stac_items),
    }
    (OUT_SUMMARY / f"{g}__{d}.json").write_text(json.dumps(summary))
    return summary


def input_digest(rec, stac_items) -> str:
    """A hash of what a dataset's tiles depend on besides its headers: the
    year window for GPS times and NOAA's STAC item map."""
    import hashlib
    blob = json.dumps([_year_window(rec), sorted(stac_items.items())], default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def stac_item_maps(listing, con) -> dict:
    """stac_item_map for every dataset, from one scan of the listing."""
    out: dict = {}
    for (k,) in con.execute(
        f"""SELECT key FROM read_parquet('{listing}')
            WHERE regexp_matches(key, '^laz/[^/]+/[0-9]+/stac/') AND key LIKE '%.copc.laz.json'"""
    ).fetchall():
        _, g, d, _ = k.split("/", 3)
        out.setdefault((g, d), {})[k.rsplit("/", 1)[1][: -len(".json")]] = HTTPS + quote(k)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listing", default=str(WORK / "sources" / "listing.parquet"))
    ap.add_argument("--datasets", nargs="*")
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("NDCL_JOBS", "8")))
    args = ap.parse_args()
    OUT_TILES.mkdir(parents=True, exist_ok=True)
    OUT_SUMMARY.mkdir(parents=True, exist_ok=True)

    import metadata

    con = duckdb.connect()
    listed = copc_folders(con, args.listing)
    datasets = [tuple(p.stem.split("__")) for p in sorted(HEADERS.glob("*__*.parquet"))]
    datasets = [x for x in datasets if x in listed]
    if args.datasets:
        want = {tuple(x.split("/")) for x in args.datasets}
        datasets = [x for x in datasets if x in want]
    root_files, stac_cols = _root_files(con, args.listing)
    recs = metadata.load(datasets, root_files, stac_cols)
    maps = stac_item_maps(args.listing, con)
    todo = []
    for g, d in datasets:
        h = HEADERS / f"{g}__{d}.parquet"
        s = OUT_SUMMARY / f"{g}__{d}.json"
        t = OUT_TILES / f"{g}__{d}.parquet"
        if s.exists() and t.exists() and s.stat().st_mtime >= h.stat().st_mtime:
            old = json.loads(s.read_text())
            if (old.get("build_version") == BUILD_VERSION
                    and old.get("inputs") == input_digest(recs[(g, d)], maps.get((g, d), {}))):
                continue
        todo.append((g, d))
    print(f"{len(datasets)} datasets, {len(todo)} to build", file=sys.stderr, flush=True)
    wkts = _wkts()

    def one(gd):
        g, d = gd
        return build_dataset(g, d, recs[(g, d)], maps.get((g, d), {}), wkts)

    with cf.ThreadPoolExecutor(args.jobs) as ex:
        for s in ex.map(one, todo):
            print(f"{s['geoid']}/{s['id']}: {s['tiles']} tiles, {len(s['failed'])} failed", file=sys.stderr, flush=True)


def copc_folders(con, listing) -> set[tuple[str, str]]:
    """The (geoid, id) folders that hold .copc.laz files in this listing.
    Caches for any other folder (a dataset NOAA removed or moved) are
    ignored, so a stale cache never reaches the catalog."""
    return {tuple(r) for r in con.execute(
        f"""SELECT DISTINCT split_part(key, '/', 2), split_part(key, '/', 3)
            FROM read_parquet('{listing}') WHERE key LIKE '%.copc.laz'""").fetchall()}


def _root_files(con, listing):
    rows = con.execute(
        f"""SELECT key FROM read_parquet('{listing}')
            WHERE regexp_matches(key, '^laz/[^/]+/[^/]+/[^/]+$')
               OR key LIKE '%/stac/collection.json'"""
    ).fetchall()
    root, stac = {}, set()
    for (k,) in rows:
        parts = k.split("/")
        if k.endswith("/stac/collection.json"):
            stac.add(k)
        if len(parts) == 4:
            root.setdefault((parts[1], parts[2]), []).append(k)
    return root, stac


if __name__ == "__main__":
    main()
