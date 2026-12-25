"""Stage 2 of the build: the published catalog tree in work/build/catalog/.

Inputs (all under work/): the bucket listing, the per-dataset tile tables
and summaries from tools/build_tiles.py, the sample checksums from
tools/samples.py, and the parsed NOAA metadata (tools/fetch_metadata.py).

Layout:

    catalog.json                      root
    index/                            every dataset and tile (collection)
      datasets.parquet  tiles.parquet footprints.pmtiles styles/ thumbnail.png
    <decade>s/catalog.json            one subcatalog per decade
      <year>/collection.json          one collection per start year
        items.parquet                 STAC-GeoParquet copy of the dataset items
        [<place>/catalog.json]        only in years with GROUP_AT or more datasets
          dav-<id>/dav-<id>.json      one item per NOAA dataset
          dav-<id>/tiles.parquet      STAC-GeoParquet, one row per COPC tile

The visual files (PMTiles, styles, thumbnails) come from
tools/build_visuals.py, and tools/finalize.py writes sizes and checksums
last. The build checks its counts before it writes anything.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely
import stac_geoparquet.arrow as sga

import docs
import geoparquet
import metadata
import site_config as cfg
import tiles as T
from build_tiles import _root_files, copc_folders
from common import HTTPS, REPO, WORK

OUT = WORK / "build" / "catalog"
TILES = WORK / "build" / "tiles"
SUMMARY = WORK / "build" / "summary"
TRACKED = REPO / "catalog"


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def iso(dt) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def nav_links(rel_json: str, title: str) -> list[dict]:
    return [
        {"rel": "alternate", "href": cfg.browser_url(rel_json), "type": "text/html",
         "title": f"Open {title} in the Portolan data browser"},
        {"rel": "vcs", "href": cfg.REPO_URL, "type": "text/html", "title": "Source repository"},
        {"rel": "issues", "href": cfg.REPO_URL + "/issues", "type": "text/html", "title": "Report a problem"},
        {"rel": "about", "href": cfg.SOURCE_COOP_PAGE, "type": "text/html",
         "title": "Hosting page on Source Cooperative"},
    ]


def doc_links(kind: str) -> list[dict]:
    return [
        {"rel": "describedby", "href": "./README.md", "type": "text/markdown", "title": f"{kind} README"},
        {"rel": "agents", "href": "./AGENTS.md", "type": "text/markdown", "title": f"{kind} agent guide"},
    ]


def license_links() -> list[dict]:
    return [{"rel": "license", "href": cfg.AWS_REGISTRY_PAGE, "type": "text/html", "title": cfg.LICENSE_TITLE}]


# --------------------------------------------------------------------------
# Datasets
# --------------------------------------------------------------------------

def dataset_interval(rec, summ):
    """(start, end, source) for a dataset: tile GPS times, else ISO, else year."""
    if summ["start"] and summ["tiles_with_gps_time"] == summ["tiles"]:
        return iso(summ["start"]), iso(summ["end"]), "gps"
    isom = rec.get("iso") or {}
    b, e = isom.get("time_begin"), isom.get("time_end")
    if b and e and re.match(r"^\d{4}-\d{2}-\d{2}", b) and re.match(r"^\d{4}-\d{2}-\d{2}", e):
        s = datetime.fromisoformat(b[:10]).replace(tzinfo=timezone.utc)
        t = datetime.fromisoformat(e[:10]).replace(tzinfo=timezone.utc).replace(hour=23, minute=59, second=59)
        if summ["start"]:
            s = min(s, datetime.fromisoformat(summ["start"]))
            t = max(t, datetime.fromisoformat(summ["end"]))
        return iso(s), iso(t), "iso"
    label = (rec.get("year_label") or "").replace(" ", "")
    years = [int(x) for x in label.split("-") if x.isdigit()]
    if years:
        return f"{min(years)}-01-01T00:00:00Z", f"{max(years)}-12-31T23:59:59Z", "year"
    if summ["start"]:
        return iso(summ["start"]), iso(summ["end"]), "gps"
    y = name_year(rec)
    if y:
        return f"{y}-01-01T00:00:00Z", f"{y}-12-31T23:59:59Z", "year"
    return None, None, None


def name_year(rec) -> str | None:
    """The year that leads the dataset's name (from its ISO title or
    index.html), as NOAA names them; the last resort for a dataset that is
    not in NOAA's table and has no usable times."""
    m = re.match(r"^\s*(\d{4})\b", rec.get("name") or "")
    return m.group(1) if m else None


def start_year(rec, start) -> str:
    label = rec.get("year_label") or ""
    m = re.match(r"^\s*(\d{4})", label)
    if m:
        return m.group(1)
    if start:
        return start[:4]
    y = name_year(rec)
    if y:
        return y
    raise SystemExit(f"dataset {rec['id']} has no year")


def density(points, geoms_area_m2):
    return float(points) / geoms_area_m2 if geoms_area_m2 > 0 else None


def area_m2(geom) -> float:
    """Approximate area of a lon/lat geometry, square metres (equirectangular at its latitude)."""
    if geom is None or geom.is_empty:
        return 0.0
    lat = shapely.centroid(geom).y
    return shapely.area(geom) * (111_320.0 ** 2) * np.cos(np.radians(lat))


def load_datasets(listing: str, allow_partial: bool = False):
    con = duckdb.connect()
    root_files, stac_cols = _root_files(con, listing)
    listed = copc_folders(con, listing)
    keys = [tuple(p.stem.split("__")) for p in sorted(SUMMARY.glob("*__*.json"))]
    keys = [k for k in keys if k in listed]
    missing = listed - set(keys)
    if missing and not allow_partial:
        raise SystemExit(f"{len(missing)} listed COPC folders have no summary (e.g. {sorted(missing)[:3]}); "
                         "run tools/read_headers.py and tools/build_tiles.py")
    recs = metadata.load(keys, root_files, stac_cols)
    sizes = dict(con.execute(
        f"""SELECT key, struct_pack(size := size, etag := etag) FROM read_parquet('{listing}')
            WHERE regexp_matches(key, '^laz/[^/]+/[^/]+/[^/]+\\.(xml|gpkg)$')"""
    ).fetchall())
    samples = json.loads((WORK / "build" / "samples.json").read_text())
    # A dataset's `updated` is the newest LastModified of its files in the
    # bucket, so a rebuild with no upstream change writes the same JSON.
    modified = {(g, d): t for g, d, t in con.execute(
        f"""SELECT split_part(key, '/', 2), split_part(key, '/', 3), max(last_modified)
            FROM read_parquet('{listing}') WHERE regexp_matches(key, '^laz/[^/]+/[0-9]+/') GROUP BY 1, 2"""
    ).fetchall()}
    out = []
    for g, d in keys:
        summ = json.loads((SUMMARY / f"{g}__{d}.json").read_text())
        if summ["tiles"] == 0:
            continue
        rec = recs[(g, d)]
        start, end, tsrc = dataset_interval(rec, summ)
        year = start_year(rec, start)
        # polygonal(): some build-6 summaries were written before build_tiles
        # applied polygonal() and hold a GeometryCollection with stray lines
        # (geoid18 28, 1403, 2559, 3692). An item geometry must be polygonal,
        # so keep this guard even once every summary is rebuilt.
        foot = T.polygonal(shapely.from_wkb(bytes.fromhex(summ["footprint_wkb_hex"])))
        sample = samples.get(f"{g}__{d}")
        if not sample:
            raise SystemExit(f"{g}/{d}: no sample checksum; run tools/samples.py")
        out.append({
            "g": g, "d": d, "rec": rec, "summ": summ, "start": start, "end": end, "time_source": tsrc,
            "year": year, "footprint": foot, "sample": sample, "sizes": sizes,
            "updated": iso(modified[(g, d)]),
        })
    return out


def newest(lst) -> str:
    return max(d["updated"] for d in lst)


def skipped_datasets(listing: str, datasets) -> list[dict]:
    """NOAA datasets with no COPC file in any geoid folder: the rows of
    NOAA's dataset table, and the numbered prefixes in the bucket, whose ID
    the mirror does not link. Each gets the point files it does have."""
    linked = {ds["d"] for ds in datasets}
    con = duckdb.connect()
    per = con.execute(f"""
        SELECT split_part(key, '/', 3) AS d, list(DISTINCT split_part(key, '/', 2) ORDER BY 1) AS folders,
               count(*) FILTER (WHERE lower(key) LIKE '%.laz' AND lower(key) NOT LIKE '%.copc.laz') AS laz,
               coalesce(sum(size) FILTER (WHERE lower(key) LIKE '%.laz' AND lower(key) NOT LIKE '%.copc.laz'), 0) AS laz_bytes
        FROM read_parquet('{listing}')
        WHERE regexp_matches(key, '^laz/[^/]+/[0-9]+/') GROUP BY 1""").fetchall()
    bucket = {d: (f, n, b) for d, f, n, b in per}
    table = json.loads((WORK / "sources" / "datasets.json").read_text())
    names = {}
    for row in table:
        names.setdefault(row["id"], (row["name"], row["year"]))
    out = []
    for d in sorted((set(bucket) | set(names)) - linked, key=int):
        f, n, b = bucket.get(d, ([], 0, 0))
        name, year = names.get(d, (None, None))
        out.append({"id": int(d), "name": name, "year": year, "folders": list(f), "laz": n, "laz_bytes": int(b)})
    return out


def assign_paths(datasets, places):
    by_year = defaultdict(list)
    for ds in datasets:
        group, ranked, overlaps = places.of(ds["footprint"])
        ds["place"] = group
        ds["places"] = ranked
        ds["place_overlaps"] = overlaps
        by_year[ds["year"]].append(ds)
    for year, lst in by_year.items():
        grouped = len(lst) >= cfg.GROUP_AT
        per_place = Counter(ds["place"] for ds in lst)
        for ds in lst:
            base = f"{cfg.decade_of(year)}/{year}"
            # A place that would itself hold GROUP_AT or more items is split
            # by source agency, at the same depth (florida-fdem, ...).
            split = grouped and per_place[ds["place"]] >= cfg.GROUP_AT
            src = ds["rec"].get("source") if split else None
            ds["group_source"] = (src or "") if split else None
            ds["group_title"] = (f"{ds['place']}, {src or 'source not named'}" if split else ds["place"])
            ds["group"] = (slug(ds["group_title"]) if split else slug(ds["place"])) if grouped else None
            ds["dir"] = f"{base}/{ds['group']}/dav-{ds['d']}" if grouped else f"{base}/dav-{ds['d']}"
            ds["item_id"] = f"dav-{ds['d']}"
            ds["cid"] = cfg.collection_id(year)
    return by_year


# --------------------------------------------------------------------------
# Tile partitions
# --------------------------------------------------------------------------

def tile_items(ds, table: pa.Table):
    """STAC item dicts, one per tile row, for the dataset's partition."""
    rows = table.to_pylist()
    item_url = cfg.public_url(f"{ds['dir']}/{ds['item_id']}.json")
    coll_url = cfg.public_url(f"{cfg.decade_of(ds['year'])}/{ds['year']}/collection.json")
    out = []
    for r in rows:
        g = shapely.from_wkb(r["geometry"])
        s, e = r["start_datetime"], r["end_datetime"]
        if s is None:
            s, e = ds["start"], ds["end"]
        links = [
            {"rel": "parent", "href": item_url, "type": "application/geo+json", "title": ds["rec"]["name"]},
            {"rel": "collection", "href": coll_url, "type": "application/json"},
        ]
        if r["upstream_stac_item"]:
            links.append({"rel": "alternate", "href": r["upstream_stac_item"], "type": "application/geo+json",
                          "title": "NOAA's STAC item for this tile"})
        asset = {"href": r["href"], "type": cfg.COPC_TYPE, "roles": ["data"],
                 "title": "COPC tile (LAS 1.4, in NOAA's bucket)", "file:size": r["size"]}
        if r["checksum"]:
            asset["file:checksum"] = r["checksum"]
        props = {
            "datetime": None,
            "start_datetime": iso(s),
            "end_datetime": iso(e),
            "pc:count": r["point_count"],
            "pc:type": "lidar",
            "pc:encoding": "LASzip",
            "pc:schemas": T.pc_schemas(r["point_format"]),
            "proj:code": f"EPSG:{r['horizontal_epsg']}" if r["horizontal_epsg"] else None,
            "proj:bbox": [r["native_minx"], r["native_miny"], r["native_minz"],
                          r["native_maxx"], r["native_maxy"], r["native_maxz"]],
            "dav:id": int(ds["d"]),
            "copc:spacing": r["spacing"],
            "las:point_format": r["point_format"],
            "time_source": "gps" if r["time_source"] == "gps" else "dataset",
        }
        out.append({
            "type": "Feature",
            "stac_version": cfg.STAC_VERSION,
            "stac_extensions": [cfg.PC_EXT, cfg.PROJ_EXT, cfg.FILE_EXT],
            "id": r["tile_id"],
            "collection": ds["cid"],
            "geometry": shapely.geometry.mapping(g),
            "bbox": list(shapely.bounds(g)),
            "properties": props,
            "links": links,
            "assets": {"data": asset},
        })
    return out


DATA_ASSET = pa.struct([
    ("href", pa.string()), ("type", pa.string()), ("roles", pa.list_(pa.string())),
    ("title", pa.string()), ("file:size", pa.int64()), ("file:checksum", pa.string()),
])


def conform_tiles(tbl: pa.Table) -> pa.Table:
    """One schema for every partition, so a reader can query them as one table.

    stac-geoparquet infers types per file: a partition where every tile has
    no EPSG code gets a null-typed `proj:code`, and one with no single-part
    checksum gets an asset struct without `file:checksum`.
    """
    i = tbl.schema.get_field_index("proj:code")
    tbl = tbl.set_column(i, "proj:code", tbl.column(i).cast(pa.string()))
    data = tbl.column("assets").combine_chunks().field("data")
    fields = []
    for f in DATA_ASSET:
        idx = data.type.get_field_index(f.name)
        fields.append(data.field(idx).cast(f.type) if idx >= 0 else pa.nulls(len(data), f.type))
    new_data = pa.StructArray.from_arrays(fields, fields=list(DATA_ASSET))
    assets = pa.StructArray.from_arrays([new_data], names=["data"])
    j = tbl.schema.get_field_index("assets")
    return tbl.set_column(j, "assets", assets)


def write_partition(ds) -> int:
    src = TILES / f"{ds['g']}__{ds['d']}.parquet"
    table = pq.read_table(src)
    items = tile_items(ds, table)
    reader = sga.parse_stac_items_to_arrow(items)
    tbl = conform_tiles(reader.read_all())
    dest = OUT / ds["dir"] / "tiles.parquet"
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_stac_parquet(tbl, dest)
    return len(items)


def _write_stac_parquet(tbl: pa.Table, dest: Path, row_group: int = 10_000):
    """stac-geoparquet's writer, with bounded row groups and a bbox covering."""
    tmp = dest.with_suffix(".tmp.parquet")
    sga.to_parquet(tbl, tmp)
    t = pq.read_table(tmp)
    md = dict(t.schema.metadata or {})
    geo = json.loads(md[b"geo"])
    col = geo["columns"]["geometry"]
    col["covering"] = {"bbox": {k: ["bbox", k] for k in ("xmin", "ymin", "xmax", "ymax")}}
    md[b"geo"] = json.dumps(geo).encode()
    t = t.replace_schema_metadata(md)
    pq.write_table(t, dest, compression="zstd", compression_level=9, row_group_size=row_group)
    tmp.unlink()


# --------------------------------------------------------------------------
# Items, collections, catalogs
# --------------------------------------------------------------------------

def local_file_meta(path: Path) -> dict:
    from finalize import sha256_multihash
    return {"file:size": path.stat().st_size, "file:checksum": sha256_multihash(path)}


MULTIPART_SHA = WORK / "sources" / "multipart_sha256.json"
_multipart: dict | None = None


def multipart_sha256(key: str, etag: str, size: int) -> str:
    """sha256 multihash of a file whose ETag is multipart (so not an MD5),
    downloaded once and cached by key and ETag. Only small metadata files
    (tile indexes, ISO records) take this path; point files never do."""
    global _multipart
    import hashlib
    import urllib.request
    if _multipart is None:
        _multipart = json.loads(MULTIPART_SHA.read_text()) if MULTIPART_SHA.exists() else {}
    ck = f"{key}|{etag}"
    if ck not in _multipart:
        h, got = hashlib.sha256(), 0
        with urllib.request.urlopen(HTTPS + quote(key), timeout=120) as r:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                got += len(chunk)
        if got != size:
            raise SystemExit(f"{key}: read {got} bytes, the listing says {size}")
        _multipart[ck] = "1220" + h.hexdigest()
        MULTIPART_SHA.write_text(json.dumps(_multipart, indent=1, sort_keys=True))
    return _multipart[ck]


def file_meta(ds, key):
    m = ds["sizes"].get(key)
    if not m:
        return {}
    out = {"file:size": m["size"]}
    ck = T.md5_multihash(m["etag"])
    if not ck and not key.endswith(".laz") and m["size"] <= 256 * 2**20:
        ck = multipart_sha256(key, m["etag"], m["size"])
    if ck:
        out["file:checksum"] = ck
    return out


def item_doc(ds, updated: str) -> dict:
    rec, summ = ds["rec"], ds["summ"]
    main = summ["crs"][0]
    pformats = Counter({int(k): v for k, v in summ["point_formats"].items()})
    foot = ds["footprint"]
    iso_m = rec.get("iso") or {}
    cons = iso_m.get("constraints") or {}
    desc = iso_m.get("abstract") or rec.get("stac_title") or rec["name"]
    providers = []
    if rec.get("source"):
        providers.append({"name": rec["source"], "roles": ["producer"],
                          "description": "Source agency, as NOAA's dataset table names it."})
    providers.append({k: v for k, v in cfg.OCM.items() if k != "description"} | {
        "roles": ["processor", "licensor"] + ([] if rec.get("source") else ["producer"])})
    providers.append(cfg.HOST)
    props = {
        "title": rec["name"],
        "description": desc,
        "datetime": None,
        "start_datetime": ds["start"],
        "end_datetime": ds["end"],
        "updated": updated,
        "providers": providers,
        "pc:count": summ["points"],
        "pc:type": "lidar",
        "pc:encoding": "LASzip",
        "pc:schemas": T.pc_schemas(pformats.most_common(1)[0][0]),
        "proj:code": f"EPSG:{main['horizontal_epsg']}" if main["horizontal_epsg"] else None,
        "proj:wkt2": main["wkt2"],
        "dav:id": int(ds["d"]),
        "dav:geoid_folder": ds["g"],
        "dav:year": rec.get("year_label") or ds["year"],
        "dav:source": rec.get("source"),
        "dav:vertical_datum": main["vertical_name"],
        "dav:horizontal_crs": main["horizontal_name"],
        "dav:tile_count": summ["tiles"],
        "dav:size_bytes": summ["bytes"],
        "dav:time_source": ds["time_source"],
        "regions": ds["places"],
    }
    if len(summ["crs"]) > 1:
        props["dav:other_crs"] = [c["name"] for c in summ["crs"][1:]]
    if cons.get("Cite As"):
        props["dav:cite_as"] = cons["Cite As"]
    if cons.get("Use Constraints"):
        props["dav:use_constraints"] = cons["Use Constraints"]
    props["table:columns"] = cfg.table_columns(cfg.TILE_PARTITION_COLUMNS)
    exts = [cfg.PC_EXT, cfg.PROJ_EXT, cfg.FILE_EXT, cfg.TABLE_EXT]
    if rec.get("classes"):
        exts.append(cfg.CLASS_EXT)

    sample = ds["sample"]
    assets = {
        "tiles": {
            "href": "./tiles.parquet",
            "type": cfg.PARQUET_TYPE,
            "roles": ["data"],
            "title": "COPC tile index (STAC-GeoParquet)",
            "description": "One row per COPC tile of this dataset: footprint, times, point count, "
                           "and the tile's href in NOAA's bucket as the `data` asset.",
            "table:row_count": summ["tiles"],
            "table:primary_geometry": "geometry",
            # Set here, not only in tools/finalize.py, so items.parquet
            # carries them too.
            **local_file_meta(OUT / ds["dir"] / "tiles.parquet"),
        },
        "sample": {
            "href": HTTPS + quote(sample["key"]),
            "type": cfg.COPC_TYPE,
            "roles": ["data", "sample"],
            "title": "One COPC tile, for a quick look",
            "description": "The tile closest to the median tile size, in NOAA's bucket. "
                           "Every tile is listed in the `tiles` asset.",
            "file:size": sample["size"],
            "file:checksum": sample["checksum"],
        },
    }
    if rec.get("classes"):
        # NOAA's STAC collection lists the ASPRS classes of the dataset's
        # Classification dimension. They describe the COPC data, so they sit
        # on the COPC asset; each gets a title from NOAA's description.
        assets["sample"]["classification:classes"] = [
            {k: v for k, v in c.items()} | {"title": c.get("title") or c.get("description") or c.get("name")}
            for c in rec["classes"]
        ]
    if rec.get("iso_key"):
        assets["iso-metadata"] = {
            "href": HTTPS + rec["iso_key"], "type": "application/xml",
            "roles": ["metadata", "iso-19115"], "title": "NOAA's ISO 19115-2 metadata record",
            "description": "The dataset's ISO 19115-2 XML record in NOAA's bucket: abstract, lineage, "
                           "accuracy, constraints and citation.",
        } | file_meta(ds, rec["iso_key"])
    gp = rec.get("gpkg") or []
    if gp:
        assets["tile-index"] = {
            "href": HTTPS + gp[0], "type": "application/geopackage+sqlite3",
            "roles": ["metadata"], "title": "NOAA's tile index (GeoPackage)",
            "description": "NOAA's own tile index in its bucket: one polygon per tile with its file "
                           "name, coordinate system and URL.",
        } | file_meta(ds, gp[0])

    links = [
        {"rel": "root", "href": _rel(ds["dir"], "catalog.json"), "type": "application/json"},
        {"rel": "parent", "href": "../catalog.json" if ds["group"] else "../collection.json", "type": "application/json"},
        {"rel": "collection", "href": "../../collection.json" if ds["group"] else "../collection.json",
         "type": "application/json"},
        {"rel": "self", "href": cfg.public_url(f"{ds['dir']}/{ds['item_id']}.json"), "type": "application/geo+json"},
        license_links()[0],
    ]
    if rec.get("dav"):
        links.append({"rel": "via", "href": rec["dav"], "type": "text/html",
                      "title": "This dataset in NOAA's Data Access Viewer"})
    else:
        links.append({"rel": "via", "href": HTTPS + rec["prefix"] + "index.html", "type": "text/html",
                      "title": "NOAA's download page for this dataset"})
    if rec.get("stac_key"):
        links.append({"rel": "canonical", "href": HTTPS + rec["stac_key"], "type": "application/json",
                      "title": "NOAA's STAC collection for this dataset"})
    if rec.get("inport"):
        links.append({"rel": "describedby", "href": rec["inport"], "type": "text/html",
                      "title": "NOAA InPort metadata record"})
    links.append({"rel": "related", "href": HTTPS + rec["prefix"] + "index.html", "type": "text/html",
                  "title": "NOAA's bulk download page (every file)"})
    for r in rec.get("reports") or []:
        links.append({"rel": "related", "href": r["href"], "type": _doc_type(r["href"]),
                      "title": f"Report: {r['title']}"})
    links += nav_links(f"{ds['dir']}/{ds['item_id']}.json", "this dataset")[:1]
    return {
        "type": "Feature",
        "stac_version": cfg.STAC_VERSION,
        "stac_extensions": exts,
        "id": ds["item_id"],
        "collection": ds["cid"],
        "geometry": shapely.geometry.mapping(foot),
        # The bounds of the tiles other than header outliers (bbox_core): the
        # simplified footprint lies inside them.
        "bbox": list(summ.get("bbox_core") or summ["bbox"]),
        "properties": props,
        "links": links,
        "assets": assets,
    }


def _doc_type(href: str) -> str:
    h = href.lower()
    for ext, t in ((".pdf", "application/pdf"), (".docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                   (".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                   (".pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
                   (".txt", "text/plain"), (".xml", "application/xml"), (".zip", "application/zip"),
                   (".kmz", "application/vnd.google-earth.kmz"), (".htm", "text/html"), (".csv", "text/csv")):
        if h.endswith(ext):
            return t
    return "application/octet-stream"


def _rel(from_dir: str, target: str) -> str:
    depth = from_dir.count("/") + 1
    return "../" * depth + target


def union_bbox(boxes):
    b = np.array(boxes)
    return [float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max())]


def sample_classes(item_classes) -> list[dict]:
    """The classes the `sample` assets of a collection's items use: each
    value once, with the title most of those items give it."""
    by_value = defaultdict(Counter)
    for classes in item_classes:
        for c in classes:
            by_value[c["value"]][json.dumps(c, sort_keys=True)] += 1
    out = []
    for v in sorted(by_value):
        best = sorted(by_value[v].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        out.append(json.loads(best))
    return out


def item_assets(items) -> dict:
    """The item_assets template: every asset key the items use, with the
    fields they share, and the union of the sample class lists."""
    tmpl = {}
    keys = ("type", "roles", "title", "description")
    for it in items:
        for k, a in it["assets"].items():
            if k not in tmpl:
                tmpl[k] = {f: a[f] for f in keys if f in a}
    classes = sample_classes(it["assets"]["sample"].get("classification:classes", []) for it in items)
    if classes and "sample" in tmpl:
        tmpl["sample"]["classification:classes"] = classes
    return tmpl


def collection_doc(year, lst, updated, groups, items) -> dict:
    cid = cfg.collection_id(year)
    rel_dir = f"{cfg.decade_of(year)}/{year}"
    starts = [d["start"] for d in lst if d["start"]]
    ends = [d["end"] for d in lst if d["end"]]
    title = f"Coastal lidar datasets started in {year}"
    links = [
        {"rel": "root", "href": "../../catalog.json", "type": "application/json"},
        {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
        {"rel": "self", "href": cfg.public_url(f"{rel_dir}/collection.json"), "type": "application/json"},
        *doc_links("Collection"),
        *license_links(),
        {"rel": "via", "href": cfg.DIGITAL_COAST_PAGE, "type": "text/html",
         "title": "Coastal lidar on NOAA Digital Coast"},
        {"rel": "canonical", "href": cfg.UPSTREAM_STAC_ROOT, "type": "application/json",
         "title": "NOAA's STAC catalog of the COPC datasets"},
        {"rel": "pmtiles", "href": "./footprints.pmtiles", "type": cfg.PMTILES_TYPE,
         "title": "Dataset and tile footprints", "pmtiles:layers": ["datasets", "tiles", "dataset_centres"]},
    ]
    if groups:
        for g in sorted(groups):
            links.append({"rel": "child", "href": f"./{g}/catalog.json", "type": "application/json",
                          "title": groups[g]})
    else:
        for d in sorted(lst, key=lambda x: x["item_id"]):
            links.append({"rel": "item", "href": f"./{d['item_id']}/{d['item_id']}.json",
                          "type": "application/geo+json", "title": d["rec"]["name"]})
    links += nav_links(f"{rel_dir}/collection.json", "this collection")
    pts = sum(d["summ"]["points"] for d in lst)
    ntiles = sum(d["summ"]["tiles"] for d in lst)
    nbytes = sum(d["summ"]["bytes"] for d in lst)
    desc = (
        f"The {len(lst)} NOAA Digital Coast lidar datasets whose collection started in {year}: "
        f"{ntiles:,} COPC tiles, {nbytes / 1e12:.2f} TB, {pts / 1e9:.1f} billion points, linked in place "
        "in NOAA's public bucket. Each item is one dataset, with its tile index as STAC-GeoParquet "
        "(`tiles.parquet`). Read the [agent guide](AGENTS.md) before you query."
    )
    return {
        "type": "Collection",
        "stac_version": cfg.STAC_VERSION,
        "stac_extensions": [cfg.PORTOLAN_SCHEMA, cfg.FILE_EXT, cfg.TABLE_EXT, cfg.WEB_MAP_LINKS_EXT, cfg.PC_EXT]
                           + ([cfg.CLASS_EXT] if any(d["rec"].get("classes") for d in lst) else []),
        "id": cid,
        "title": title,
        "description": desc,
        "keywords": cfg.KEYWORDS + [year],
        "license": cfg.LICENSE,
        "providers": cfg.PROVIDERS,
        "extent": {
            "spatial": {"bbox": [union_bbox([d["summ"]["bbox"] for d in lst])]},
            "temporal": {"interval": [[min(starts) if starts else None, max(ends) if ends else None]]},
        },
        "summaries": {
            "pc:type": ["lidar"],
            "pc:encoding": ["LASzip"],
            "dav:source": sorted({d["rec"].get("source") or "(not named)" for d in lst}),
        },
        "updated": updated,
        "links": links,
        "item_assets": item_assets(items),
        "assets": {
            "items": {
                "href": "./items.parquet", "type": cfg.PARQUET_TYPE, "roles": ["collection-mirror"],
                "title": "Dataset items (STAC-GeoParquet)",
                "description": "One row per dataset item of this collection.",
                "table:row_count": len(lst),
            },
        },
    }


def group_catalog_doc(year, group, title, lst, updated) -> dict:
    rel_dir = f"{cfg.decade_of(year)}/{year}/{group}"
    links = [
        {"rel": "root", "href": "../../../catalog.json", "type": "application/json"},
        {"rel": "parent", "href": "../collection.json", "type": "application/json"},
        {"rel": "self", "href": cfg.public_url(f"{rel_dir}/catalog.json"), "type": "application/json"},
        *doc_links("Catalog"),
    ]
    for d in sorted(lst, key=lambda x: x["item_id"]):
        links.append({"rel": "item", "href": f"./{d['item_id']}/{d['item_id']}.json",
                      "type": "application/geo+json", "title": d["rec"]["name"]})
    links += nav_links(f"{rel_dir}/catalog.json", "this catalog")
    return {
        "type": "Catalog", "stac_version": cfg.STAC_VERSION, "stac_extensions": [cfg.PORTOLAN_SCHEMA],
        "id": f"{cfg.collection_id(year)}-{group}",
        "updated": updated,
        "title": f"{title}: lidar datasets started in {year}",
        "description": (f"The {len(lst)} datasets of {year} whose footprint lies mostly in {lst[0]['place']} "
                        "(Natural Earth 1:10m admin-1 divisions)"
                        + ("" if lst[0]["group_source"] is None else
                           f", from source agency {lst[0]['group_source']}" if lst[0]["group_source"] else
                           ", with no source agency named in NOAA's table")
                        + ". See the [agent guide](AGENTS.md)."),
        "links": links,
    }


def decade_doc(decade, years, updated) -> dict:
    links = [
        {"rel": "root", "href": "../catalog.json", "type": "application/json"},
        {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
        {"rel": "self", "href": cfg.public_url(f"{decade}/catalog.json"), "type": "application/json"},
        *doc_links("Catalog"),
    ]
    for y in sorted(years):
        links.append({"rel": "child", "href": f"./{y}/collection.json", "type": "application/json",
                      "title": f"Coastal lidar datasets started in {y}"})
    links += nav_links(f"{decade}/catalog.json", "this catalog")
    return {
        "type": "Catalog", "stac_version": cfg.STAC_VERSION, "stac_extensions": [cfg.PORTOLAN_SCHEMA],
        "id": f"noaa-coastal-lidar-{decade}",
        "updated": updated,
        "title": f"Coastal lidar datasets of the {decade}",
        "description": (f"One collection per start year, {min(years)} to {max(years)}. "
                        "See the [agent guide](AGENTS.md)."),
        "links": links,
    }


# --------------------------------------------------------------------------
# Index collection: every dataset and tile, flat GeoParquet
# --------------------------------------------------------------------------

def write_index(datasets, updated):
    d_dir = OUT / "index"
    d_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for ds in datasets:
        s = ds["summ"]
        main = s["crs"][0]
        a = area_m2(ds["footprint"])
        ds["ppm2"] = round(density(s["points"], a), 3) if a else None
        rows.append({
            "dataset_id": int(ds["d"]),
            "name": ds["rec"]["name"],
            "year": int(ds["year"]),
            "start_datetime": ds["start"],
            "end_datetime": ds["end"],
            "source": ds["rec"].get("source"),
            "geoid_folder": ds["g"],
            "tile_count": s["tiles"],
            "size_bytes": s["bytes"],
            "point_count": s["points"],
            "points_per_m2": round(density(s["points"], a), 3) if a else None,
            "horizontal_crs": main["horizontal_name"],
            "horizontal_epsg": main["horizontal_epsg"],
            "vertical_datum": main["vertical_name"],
            "vertical_epsg": main["vertical_epsg"],
            "region": ds["place"],
            "item_href": cfg.public_url(f"{ds['dir']}/{ds['item_id']}.json"),
            "tiles_href": cfg.public_url(f"{ds['dir']}/tiles.parquet"),
            "dav_href": ds["rec"].get("dav"),
            "noaa_stac_href": HTTPS + ds["rec"]["stac_key"] if ds["rec"].get("stac_key") else None,
            "_geom": ds["footprint"],
        })
    geoms = [r.pop("_geom") for r in rows]
    b = shapely.bounds(np.array(geoms, dtype=object))
    order = geoparquet.hilbert_order((b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2, (-180, -90, 180, 90))
    rows = [rows[i] for i in order]
    geoms = [geoms[i] for i in order]
    b = b[order]
    for r in rows:
        for k in ("start_datetime", "end_datetime"):
            r[k] = datetime.fromisoformat(r[k].replace("Z", "+00:00")) if r[k] else None
    # The types table:columns documents (site_config.DATASET_COLUMNS).
    types = {"int32": pa.int32(), "int64": pa.int64(), "double": pa.float64(), "string": pa.string(),
             "timestamp": pa.timestamp("s", tz="UTC")}
    schema = pa.schema([(n, types[t]) for n, t, _ in cfg.DATASET_COLUMNS if n not in ("geometry", "bbox")])
    t = pa.Table.from_pylist(rows, schema=schema)
    t = t.append_column("geometry", pa.array([shapely.to_wkb(g) for g in geoms], pa.binary()))
    t = t.append_column("bbox", geoparquet.bbox_array(b[:, 0], b[:, 1], b[:, 2], b[:, 3]))
    geoparquet.write(t, d_dir / "datasets.parquet", {g.geom_type for g in geoms}, row_group=2048)

    # All tiles, in one Hilbert order over the world. Built by DuckDB so the
    # 2.3 million rows never sit in Python.
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order = true")
    year_of = {ds["d"]: int(ds["year"]) for ds in datasets}
    files = [str(TILES / f"{ds['g']}__{ds['d']}.parquet") for ds in datasets]
    con.execute("CREATE TABLE y (dataset_id VARCHAR, year INTEGER)")
    con.executemany("INSERT INTO y VALUES (?, ?)", list(year_of.items()))
    tmp = d_dir / "tiles.unsorted.parquet"
    con.execute(f"""COPY (
        SELECT CAST(t.dataset_id AS INTEGER) AS dataset_id, t.tile_id, y.year, t.href, t.size, t.checksum,
               t.point_count, t.las_version, t.point_format, t.spacing,
               t.native_minz AS min_z, t.native_maxz AS max_z, t.crs_name, t.horizontal_epsg, t.vertical_epsg,
               t.start_datetime, t.end_datetime, t.time_source, t.upstream_stac_item, t.geometry, t.bbox
        FROM read_parquet({files!r}) t JOIN y USING (dataset_id)
    ) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd)""")
    t = pq.read_table(tmp)
    tmp.unlink()
    bb = t.column("bbox").combine_chunks()
    cx = (bb.field("xmin").to_numpy() + bb.field("xmax").to_numpy()) / 2
    cy = (bb.field("ymin").to_numpy() + bb.field("ymax").to_numpy()) / 2
    order = geoparquet.hilbert_order(cx, cy, (-180, -90, 180, 90))
    t = t.take(pa.array(order))
    # Points per square metre, from the point count and the footprint area.
    g = shapely.from_wkb(t.column("geometry").to_numpy(zero_copy_only=False))
    lat = (bb.field("ymin").to_numpy() + bb.field("ymax").to_numpy())[order] / 2
    am2 = shapely.area(g) * (111_320.0 ** 2) * np.cos(np.radians(lat))
    dens = np.where(am2 > 0, t.column("point_count").to_numpy() / np.maximum(am2, 1e-9), np.nan)
    t = t.add_column(t.schema.get_field_index("point_count") + 1, "points_per_m2",
                     pa.array(np.round(dens, 3), pa.float64()))
    types = set(shapely.get_type_id(g).tolist())
    names = {3: "Polygon", 6: "MultiPolygon"}
    geoparquet.write(t, d_dir / "tiles.parquet", {names[i] for i in types}, row_group=20_000)

    # The raw headers of the linked datasets, and their coordinate systems:
    # what tools/read_headers.py caches, published so the sync can start
    # from it rather than read every file again (tools/sync.py).
    hfiles = [str(WORK / "headers" / f"{ds['g']}__{ds['d']}.parquet") for ds in datasets]
    con.execute(f"""COPY (SELECT * FROM read_parquet({hfiles!r}) ORDER BY key)
                    TO '{d_dir / "tile-headers.parquet"}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)""")
    con.execute(f"""COPY (SELECT DISTINCT w.wkt_sha1, w.wkt FROM read_parquet('{WORK / "headers" / "_wkt.parquet"}') w
                          SEMI JOIN read_parquet({hfiles!r}) h ON h.wkt_sha1 = w.wkt_sha1 ORDER BY 1)
                    TO '{d_dir / "tile-crs.parquet"}' (FORMAT parquet, COMPRESSION zstd)""")
    return len(rows), t.num_rows


def index_collection_doc(datasets, updated, n_tiles) -> dict:
    n_headers = pq.ParquetFile(OUT / "index" / "tile-headers.parquet").metadata.num_rows
    n_crs = pq.ParquetFile(OUT / "index" / "tile-crs.parquet").metadata.num_rows
    starts = [d["start"] for d in datasets if d["start"]]
    ends = [d["end"] for d in datasets if d["end"]]
    nbytes = sum(d["summ"]["bytes"] for d in datasets)
    pts = sum(d["summ"]["points"] for d in datasets)
    links = [
        {"rel": "root", "href": "../catalog.json", "type": "application/json"},
        {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
        {"rel": "self", "href": cfg.public_url("index/collection.json"), "type": "application/json"},
        *doc_links("Collection"),
        *license_links(),
        {"rel": "via", "href": cfg.DIGITAL_COAST_PAGE, "type": "text/html",
         "title": "Coastal lidar on NOAA Digital Coast"},
        {"rel": "canonical", "href": cfg.UPSTREAM_STAC_ROOT, "type": "application/json",
         "title": "NOAA's STAC catalog of the COPC datasets"},
        {"rel": "pmtiles", "href": "./footprints.pmtiles", "type": cfg.PMTILES_TYPE,
         "title": "Dataset and tile footprints", "pmtiles:layers": ["datasets", "tiles", "dataset_centres"]},
        *nav_links("index/collection.json", "this collection"),
    ]
    return {
        "type": "Collection",
        "stac_version": cfg.STAC_VERSION,
        "stac_extensions": [cfg.PORTOLAN_SCHEMA, cfg.FILE_EXT, cfg.TABLE_EXT, cfg.WEB_MAP_LINKS_EXT],
        "id": "noaa-coastal-lidar-index",
        "title": "Every coastal lidar dataset and COPC tile (index)",
        "description": (
            f"Two GeoParquet tables over the whole mirror: `datasets.parquet`, one row per NOAA dataset "
            f"({len(datasets):,}), and `tiles.parquet`, one row per COPC tile ({n_tiles:,} tiles, "
            f"{nbytes / 1e12:.1f} TB, {pts / 1e12:.2f} trillion points), each with its footprint and the "
            "tile's href in NOAA's bucket. Query them with DuckDB to find the tiles over a place, then "
            "read the tiles with PDAL or any COPC reader. Read the [agent guide](AGENTS.md) first."
        ),
        "keywords": cfg.KEYWORDS + ["index"],
        "license": cfg.LICENSE,
        "providers": cfg.PROVIDERS,
        "extent": {
            "spatial": {"bbox": [union_bbox([d["summ"]["bbox"] for d in datasets])]},
            "temporal": {"interval": [[min(starts), max(ends)]]},
        },
        "updated": updated,
        "links": links,
        "assets": {
            "datasets": {
                "href": "./datasets.parquet", "type": cfg.PARQUET_TYPE, "roles": ["data"],
                "title": "Datasets (GeoParquet)",
                "description": "One row per NOAA dataset with COPC tiles: footprint, years, source agency, "
                               "coordinate systems, tile and point counts, and links.",
                "table:row_count": len(datasets), "table:primary_geometry": "geometry",
                "table:columns": cfg.table_columns(cfg.DATASET_COLUMNS),
            },
            "tiles": {
                "href": "./tiles.parquet", "type": cfg.PARQUET_TYPE, "roles": ["data"],
                "title": "COPC tiles (GeoParquet)",
                "description": "One row per COPC tile: footprint, times, point count and density, "
                               "and the tile's href in NOAA's bucket.",
                "table:row_count": n_tiles, "table:primary_geometry": "geometry",
                "table:columns": cfg.table_columns(cfg.TILE_INDEX_COLUMNS),
            },
            "tile-headers": {
                "href": "./tile-headers.parquet", "type": cfg.PARQUET_TYPE, "roles": ["metadata"],
                "title": "Raw COPC header fields (Parquet)",
                "description": "One row per COPC file: the LAS 1.4 header and COPC info fields as read, "
                               "in the file's own coordinate system, with the S3 ETag. No geometry.",
                "table:row_count": n_headers,
                "table:columns": cfg.table_columns(cfg.HEADER_COLUMNS),
            },
            "tile-crs": {
                "href": "./tile-crs.parquet", "type": cfg.PARQUET_TYPE, "roles": ["metadata"],
                "title": "Coordinate systems of the tiles (Parquet)",
                "description": "The distinct coordinate system WKTs of the COPC files, keyed by SHA-1.",
                "table:row_count": n_crs,
                "table:columns": cfg.table_columns(cfg.CRS_COLUMNS),
            },
        },
    }


def root_doc(decades, updated) -> dict:
    root = json.loads((TRACKED / "catalog.json").read_text())
    keep = [l for l in root["links"] if l["rel"] not in ("child",)]
    children = [{"rel": "child", "href": "./index/collection.json", "type": "application/json",
                 "title": "Every coastal lidar dataset and COPC tile (index)"}]
    for dec in sorted(decades):
        children.append({"rel": "child", "href": f"./{dec}/catalog.json", "type": "application/json",
                         "title": f"Coastal lidar datasets of the {dec}"})
    root["links"] = keep + children
    root["updated"] = updated
    return root


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listing", default=str(WORK / "sources" / "listing.parquet"))
    ap.add_argument("--skip-partitions", action="store_true", help="reuse tiles.parquet partitions already in the tree")
    ap.add_argument("--allow-partial", action="store_true",
                    help="build from the summaries there are, while the header read runs (never publish this)")
    args = ap.parse_args()
    updated = (WORK / "sources" / "listed_at.txt").read_text().strip()

    import places as P

    datasets = load_datasets(args.listing, args.allow_partial)
    by_year = assign_paths(datasets, P.Places())
    # Count guards before anything is written.
    ids = [d["d"] for d in datasets]
    if len(ids) != len(set(ids)):
        raise SystemExit("a dataset id appears in two geoid folders")
    dirs = [d["dir"] for d in datasets]
    if len(dirs) != len(set(dirs)):
        raise SystemExit("two datasets share a directory")

    # Fresh tree, except the partitions when asked to reuse them. Visual
    # files from tools/build_visuals.py survive in place.
    keep_suffix = (".pmtiles", ".png")
    if OUT.exists():
        for p in sorted(OUT.rglob("*"), reverse=True):
            if p.is_file() and not p.name.endswith(keep_suffix) and not (
                    args.skip_partitions and p.name == "tiles.parquet") and "styles" not in p.parts:
                p.unlink()
    OUT.mkdir(parents=True, exist_ok=True)

    n_rows = 0
    for i, ds in enumerate(datasets):
        dest = OUT / ds["dir"] / "tiles.parquet"
        if args.skip_partitions and dest.exists():
            n_rows += pq.ParquetFile(dest).metadata.num_rows
            continue
        n_rows += write_partition(ds)
        if i % 100 == 0:
            print(f"partitions {i}/{len(datasets)}", file=sys.stderr, flush=True)
    # A reused partition whose dataset moved (a regrouping) or left is stale.
    live = {OUT / ds["dir"] / "tiles.parquet" for ds in datasets}
    for p in OUT.rglob("tiles.parquet"):
        if p.parent.name.startswith("dav-") and p not in live:
            p.unlink()
    for p in sorted(OUT.rglob("*"), reverse=True):
        if p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    expected = sum(d["summ"]["tiles"] for d in datasets)
    if n_rows != expected:
        raise SystemExit(f"partitions hold {n_rows} rows, summaries say {expected}")

    decades = defaultdict(list)
    for year, lst in sorted(by_year.items()):
        decades[cfg.decade_of(year)].append(year)
        items = []
        for ds in lst:
            item = item_doc(ds, ds["updated"])
            write_json(OUT / ds["dir"] / f"{ds['item_id']}.json", item)
            items.append(item)
        groups = {}
        if lst[0]["group"]:
            per = defaultdict(list)
            for ds in lst:
                per[ds["group"]].append(ds)
            for g, glst in per.items():
                groups[g] = glst[0]["group_title"]
                write_json(OUT / cfg.decade_of(year) / year / g / "catalog.json",
                           group_catalog_doc(year, g, glst[0]["group_title"], glst, newest(glst)))
        coll = collection_doc(year, lst, newest(lst), groups, items)
        write_json(OUT / cfg.decade_of(year) / year / "collection.json", coll)
        reader = sga.parse_stac_items_to_arrow(items)
        _write_stac_parquet(reader.read_all(), OUT / cfg.decade_of(year) / year / "items.parquet", 2048)
    for dec, years in decades.items():
        write_json(OUT / dec / "catalog.json",
                   decade_doc(dec, years, newest([d for y in years for d in by_year[y]])))
    n_ds, n_tiles = write_index(datasets, updated)
    if n_tiles != expected or n_ds != len(datasets):
        raise SystemExit(f"index holds {n_ds} datasets and {n_tiles} tiles; expected {len(datasets)} and {expected}")
    write_json(OUT / "index" / "collection.json", index_collection_doc(datasets, newest(datasets), n_tiles))
    write_json(OUT / "catalog.json", root_doc(decades, newest(datasets)))
    for p in TRACKED.rglob("*"):
        if p.is_file() and p.name != "catalog.json" and p.name != ".gitkeep":
            dest = OUT / p.relative_to(TRACKED)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    skipped = skipped_datasets(args.listing, datasets)
    (WORK / "build" / "skipped.json").write_text(json.dumps(skipped, indent=1))
    docs.write_all(OUT, datasets, by_year, updated, skipped)
    import sync
    scope = WORK / "sources" / "listing_scope.txt"
    stats = {
        # What the build was made from; tools/publish.py compares it with
        # sync/state.json. A subset listing is CI's test build.
        "listing_digest": sync.listing_digest(sync.digests(Path(args.listing))),
        "subset": not (scope.exists() and scope.read_text().strip() == "full"),
        "skipped": len(skipped),
        "datasets": len(datasets), "tiles": expected, "bytes": sum(d["summ"]["bytes"] for d in datasets),
        "points": sum(d["summ"]["points"] for d in datasets), "years": len(by_year),
    }
    (WORK / "build" / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats), file=sys.stderr)


if __name__ == "__main__":
    main()
