"""Generate README.md and AGENTS.md beside every catalog and collection.

Every number is computed from the build. Prose that is not computed is
quoted from NOAA's files (and says so) or describes how this mirror builds
a field. Upstream text (dataset names, agencies) goes through md(), so it
cannot add markup, a link or a query to the docs. Each table of counts has
a claim check (an HTML comment with a query that returns rows only when the
table is wrong), which tests/test_queries.py runs.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

import site_config as cfg
import tiles as T

DATASETS_URL = cfg.public_url("index/datasets.parquet")
TILES_URL = cfg.public_url("index/tiles.parquet")
HEADERS_URL = cfg.public_url("index/tile-headers.parquet")
CRS_URL = cfg.public_url("index/tile-crs.parquet")
PDAL_SAMPLE = ("https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/laz/egm08/10190/necker/"
               "20210902_550500e_2582000n.copc.laz")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def md(text) -> str:
    """Upstream text made inert in Markdown: one line, no markup."""
    text = " ".join(str(text).split())
    for ch in "\\`*_[]|<>#":
        text = text.replace(ch, "\\" + ch)
    return text


def table(header, rows) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def lit(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    s = str(v)
    if "--" in s or "\n" in s or "\r" in s:
        raise SystemExit(f"build failed: value {v!r} cannot go in a claim check")
    return "'" + s.replace("'", "''") + "'"


def claim_check(source: str, keys: dict, values: dict, expected: list[tuple]) -> str:
    """A query that returns rows only when the table above it is wrong."""
    sel = ", ".join(f"{e} AS {a}" for a, e in [*keys.items(), *values.items()])
    rows = ", ".join("(" + ", ".join(lit(v) for v in row) + ")" for row in expected)
    cols = ", ".join(f"e_{a}" for a in [*keys, *values])
    on = " AND ".join(f"t.{a} = e.e_{a}" for a in keys) or "true"
    diff = " OR ".join(f"t.{a} IS DISTINCT FROM e.e_{a}" for a in values)
    group = " GROUP BY ALL" if keys else ""
    return ("<!-- claim check: rows mean the table above is wrong\n"
            f"WITH t AS (SELECT {sel} FROM {source}{group})\n"
            f"SELECT * FROM t FULL OUTER JOIN (VALUES {rows}) AS e({cols})\n"
            f"ON {on} WHERE {diff};\n-->")


def nav(rel_json: str) -> str:
    return (f"[Open in the data browser]({cfg.browser_url(rel_json)}) · "
            f"[Source repository]({cfg.REPO_URL}) · "
            f"[Report a problem]({cfg.REPO_URL}/issues) · "
            f"[Source Cooperative page]({cfg.SOURCE_COOP_PAGE})")


def tb(n) -> str:
    return f"{n / 1e12:,.2f}"


def gb(n) -> str:
    return f"{n / 1e9:,.1f}"


def bn(n) -> str:
    return f"{n / 1e9:,.1f}"


def example_point(datasets):
    """A point inside the footprint of the dataset with the most tiles, so
    the example queries return rows in any build."""
    big = max(datasets, key=lambda d: (d["summ"]["tiles"], d["item_id"]))
    p = big["footprint"].representative_point()
    return big, round(p.x, 3), round(p.y, 3)


def tot(lst):
    return (len(lst), sum(d["summ"]["tiles"] for d in lst), sum(d["summ"]["bytes"] for d in lst),
            sum(d["summ"]["points"] for d in lst))


LICENCE_BLOCK = (
    "NOAA states the terms in the dataset's entry in the [Registry of Open Data on AWS]"
    f"({cfg.AWS_REGISTRY_PAGE}):\n\n> " + cfg.LICENSE_TEXT + "\n\n"
    "The STAC `license` is `other`, with a `license` link to that page: no SPDX identifier states "
    "these terms. Many datasets add their own use constraints and a preferred citation in their ISO "
    "metadata; the dataset items carry them as `dav:use_constraints` and `dav:cite_as`, quoted from "
    "the record. NOAA's per-dataset STAC collections give `CC-BY-1.0` as the licence, which matches "
    "neither statement, so this mirror does not repeat it."
)

DENSITY_NOTE = (
    "`points_per_m2` is the point count in the LAS headers over the footprint area. It counts every "
    "return, including water surface and noise, so it runs higher than the nominal pulse density a "
    f"lidar specification states (for example the [USGS 3DEP quality levels]({cfg.QL_PAGE}): QL2 "
    "is 2 or more pulses per square metre). Bathymetric datasets have sparse returns over deep water, "
    "so their density is low for the area they cover."
)

CRS_NOTE = (
    "Each dataset keeps the coordinate system NOAA delivered it in: a projected or geographic "
    "horizontal system (UTM, State Plane, or NAD83 longitude and latitude) with a vertical datum. "
    "The vertical datum is in the WKT of every file, and NOAA files each dataset under a folder "
    "named after it (`egm08`, `geoid12b`, `geoid18`, `igld85`, `mllw`, `msl`). Footprints and bounding "
    "boxes in this catalog are OGC:CRS84; point coordinates in the COPC files are not, so pass "
    "bounds to a reader in the file's own system (the tile row's `proj:bbox`, or the `proj:wkt2` of "
    "the dataset item)."
)


def pdal_recipe() -> str:
    return f"""```json
[
  {{"type": "readers.copc",
   "filename": "{PDAL_SAMPLE}",
   "resolution": 2.0}},
  {{"type": "filters.stats", "dimensions": "Classification", "count": "Classification"}}
]
```

`pdal pipeline pipe.json --metadata meta.json` (PDAL 2.10.2) reads the COPC
hierarchy over HTTP range requests from the root level down to the first
level whose point spacing is 2 m or finer, and no deeper. On this tile, from
dataset 10190, the root level has a spacing of 3.40 m (the COPC info record's
`spacing`, also in `index/tile-headers.parquet`) and holds 53,724 points;
the root and the next level, at 1.70 m, hold the 550,231 points read, of the
file's 4,904,874. `filters.stats` counted the classes `9` (47,488), `40` (231,394), `41` (96,560) and `42` (174,789).
Add `"bounds": "([xmin, xmax], [ymin, ymax])"` in the file's coordinate
system to read a window, and drop `resolution` to read every point."""


# --------------------------------------------------------------------------
# Root
# --------------------------------------------------------------------------

STORMS = ("sandy", "irma", "maria", "michael", "florence", "harvey", "matthew", "katrina", "ike",
          "ian", "ida", "helene", "milton", "laura", "dorian", "isaac", "irene", "gustav", "rita",
          "wilma", "charley", "frances", "ivan", "jeanne", "dennis", "sally", "zeta", "delta", "idalia")
EVENT_RE = re.compile(
    # "Post-Sandy", "Post Hurricane Harvey", "Pre-Sandy", "Post-Flood", "Post-El Nino"
    r"\b(?:[Pp]ost|[Pp]re)[- ](?:[Hh]urricanes?\b|[A-Z][a-z]+)"
    r"|\b[Hh]urricanes?\b|\b[Tt]ropical [Ss]torm\b"
    r"|\(\s*(?i:" + "|".join(STORMS) + r")\s*\)")


def is_event_name(name: str) -> bool:
    """A dataset name that marks a storm or other event survey: "Post-Sandy",
    "Pre-Sandy", "Post-Flood", "Hurricane Michael", "(Irma)". Bare storm
    words that are also places ("Sandy River", "Florence County", "Idaho",
    "Milton Freewater") do not count. Case matters: NOAA capitalises the
    event after "Post"."""
    return bool(EVENT_RE.search(name or ""))


def fitness(datasets, by_decade) -> str:
    """Fitness for use: NOAA's own accuracy and limitation statements,
    quoted, and a density profile per decade against the USGS quality-level
    thresholds, generated from the index with a claim check."""
    rows, exp = [], []
    for dec in sorted(by_decade):
        lst = by_decade[dec]
        n2 = sum(1 for d in lst if (d.get("ppm2") or 0) >= 2)
        n8 = sum(1 for d in lst if (d.get("ppm2") or 0) >= 8)
        rows.append([dec, len(lst), n2, n8, f"{100 * n2 / len(lst):.0f}%"])
        exp.append((dec, len(lst), n2, n8))
    check = claim_check(f"'{DATASETS_URL}'", {"decade": "CAST(year // 10 * 10 AS VARCHAR) || 's'"},
                        {"n": "count(*)", "n2": "count(*) FILTER (WHERE points_per_m2 >= 2)",
                         "n8": "count(*) FILTER (WHERE points_per_m2 >= 8)"}, exp)
    events = sum(1 for d in datasets if is_event_name(d["rec"]["name"]))
    echeck = claim_check(f"'{DATASETS_URL}'", {}, {"n": f"count(*) FILTER (WHERE regexp_matches(name, {lit(EVENT_RE.pattern)}))"},
                         [(events,)])
    return f"""## Fitness for use

NOAA's [Coastal Topographic Lidar page]({cfg.DIGITAL_COAST_PAGE})
gives the accuracy as "Varies, generally less than 15 cm RMSEz", and warns:
"Users should not use the data for critical applications without a full
awareness of their limitations. NOAA reviews these data but does not guarantee
reported vertical or horizontal accuracies. Survey reports are linked in the
metadata where they exist." This catalog does not publish accuracy as data:
each dataset's stated accuracy is in its ISO record (the item's
`iso-metadata` asset) and in the survey reports its `related` links name.

The same page lists derived elevation products beside the point clouds, such
as the Sea Level Rise Viewer DEMs and NCEI's CUDEM tiles: the point clouds are
the input for bare-earth elevation models, shoreline and flood mapping. Point
density limits that use. Datasets per decade with a header point density at or
above the [USGS 3DEP quality-level](https://www.usgs.gov/3d-elevation-program/topographic-data-quality-levels-qls)
thresholds (QL2: 2, QL1: 8 per square metre):

{table(["Decade", "Datasets", "≥ 2 points/m²", "≥ 8 points/m²", "Share ≥ 2"], rows)}

{check}

Header density counts every return, so it overstates the pulse density a
specification states (see the [agent guide](AGENTS.md)). A dataset below 2
here is below QL2 unless its footprint takes in large empty areas, such as
deep water in a bathymetric survey. Low-density datasets suit regional
terrain and shoreline work, not building- or parcel-scale work. Coverage is coastal and uneven:
{events} dataset names mark a storm or other event survey ("Post-Sandy",
"Hurricane Michael", "(Irma)", "Post-Flood" and the like, matched by `docs.is_event_name` in the
repository), so storm-hit coasts tend to have repeat surveys while many other
places have one or none. Datasets keep their delivered vertical
datum (see the geoid folders in the agent guide): convert to one datum before
differencing two surveys.

{echeck}"""


def root_readme(datasets, by_decade, skipped, updated) -> str:
    n, t, b, p = tot(datasets)
    big, x, y = example_point(datasets)
    rows, exp = [], []
    for dec in sorted(by_decade):
        lst = by_decade[dec]
        dn, dt, dbytes, dp = tot(lst)
        years = sorted({d["year"] for d in lst})
        rows.append([f"[{dec}]({dec}/catalog.json)", f"{years[0]} to {years[-1]}" if len(years) > 1 else years[0],
                     dn, f"{dt:,}", tb(dbytes), bn(dp)])
        exp.append((dec, dn, dt))
    rows.append(["**All**", "", n, f"{t:,}", tb(b), bn(p)])
    check = claim_check(f"'{DATASETS_URL}'", {"decade": "CAST(year // 10 * 10 AS VARCHAR) || 's'"},
                        {"n": "count(*)", "tiles": "sum(tile_count)"}, exp)
    laz = [s for s in skipped if s["laz"]]
    skipped_rows = [[s["id"], md(s["name"]) if s["name"] else "(not in NOAA's table)",
                     ", ".join(s["folders"]) or "(no prefix)",
                     f"{s['laz']:,} LAZ ({gb(s['laz_bytes'])} GB)" if s["laz"] else "none"] for s in skipped]
    return f"""# {cfg.CATALOG_TITLE}

{nav("catalog.json")}

The NOAA Office for Coastal Management publishes the coastal lidar it
collects and gathers on [Digital Coast]({cfg.DIGITAL_COAST_PAGE}), and keeps
the point clouds in the public bucket `noaa-nos-coastal-lidar-pds` on the
[Registry of Open Data on AWS]({cfg.AWS_REGISTRY_PAGE}). This catalog links
every dataset that NOAA serves as COPC (Cloud-Optimized Point Cloud, LAS 1.4
with an octree index) in place: no point data is copied. It adds what a
reader needs to find tiles without listing four million objects: a dataset
and tile index as GeoParquet, one STAC item per dataset with its tiles as
STAC-GeoParquet, footprint maps, and these docs.

{n:,} datasets, {t:,} COPC tiles, {tb(b)} TB, {bn(p)} billion points, as
listed on {updated[:10]}.

{table(["Decade", "Start years", "Datasets", "COPC tiles", "TB", "Billion points"], rows)}

{check}

The [index collection](index/collection.json) holds every dataset and
every tile in two GeoParquet files. Read the [agent guide](AGENTS.md)
before you query.

## Find tiles and read points

DuckDB over the tile index, from anywhere, with no credentials:

```sql
SELECT dataset_id, tile_id, href, point_count, points_per_m2
FROM '{TILES_URL}'
WHERE bbox.xmin < {x + 0.01:.3f} AND bbox.xmax > {x - 0.01:.3f}
  AND bbox.ymin < {y + 0.01:.3f} AND bbox.ymax > {y - 0.01:.3f}
ORDER BY dataset_id, tile_id
LIMIT 5;
```

Each `href` is a COPC file that a COPC reader such as PDAL, or a browser
viewer such as [viewer.copc.io](https://viewer.copc.io), reads over HTTP
range requests. A PDAL pipeline that reads one tile's coarse levels:

{pdal_recipe()}

{fitness(datasets, by_decade)}

## The browser and COPC

The [Portolan data browser]({cfg.browser_url("catalog.json")}) draws the
footprints from each collection's PMTiles and the dataset items' footprints.
Each dataset item has one `sample` COPC asset, which the browser offers to
open in an external COPC viewer; it does not draw points in its own map. The
other tiles of a dataset are rows of its `tiles.parquet`.

## Datasets not included

{len(skipped)} datasets in NOAA's table or bucket have no COPC file, so this
catalog leaves them out.

{table(["ID", "Name in NOAA's table", "Bucket folders", "Point files"], skipped_rows)}

{"Two of them hold plain LAZ, which is not COPC." if len(laz) == 2 else f"{len(laz)} of them hold plain LAZ, which is not COPC."}

## Licence and citation

{LICENCE_BLOCK}

## Provenance

- Tiles: a listing of `s3://noaa-nos-coastal-lidar-pds/laz/`, and the
  header of every `.copc.laz` file in it (an HTTP range request for the
  first 4 KiB: LAS header, COPC info record, coordinate system WKT).
- Dataset names, years and agencies: NOAA's dataset table,
  [`laz/index.html`]({cfg.UPSTREAM_TABLE}).
- Descriptions, use constraints and citations: each dataset's ISO 19115-2
  record in the bucket.
- Classification classes and per-tile STAC items: NOAA's
  [STAC catalog]({cfg.UPSTREAM_STAC_ROOT}), where NOAA publishes one for the dataset.
- Places: Natural Earth 1:10m admin-1 states and provinces.

Contact: {cfg.CONTACT_EMAIL}. Report a problem with this mirror in the
[repository's issues]({cfg.REPO_URL}/issues). NOAA's own contact for the data
is in each ISO record.
"""


def outlier_rule(datasets) -> str:
    """The rule on tiles whose header box is stretched by stray points,
    with the datasets and tiles concerned, from the summaries."""
    hit = sorted(((int(d["d"]), d["summ"].get("outlier_tiles") or []) for d in datasets
                  if d["summ"].get("outlier_tiles")), key=lambda x: x[0])
    if not hit:
        return ("- No tile's header box is both more than "
                f"{T.OUTLIER_FACTOR} times its dataset's median tile box and reaching well beyond "
                "the dataset's other tiles.")
    k = sum(len(t) for _, t in hit)
    shown = ", ".join(f"{i} (`{'`, `'.join(t[:2])}`{', ...' if len(t) > 2 else ''})" for i, t in hit[:12])
    more = f", and {len(hit) - 12} more datasets" if len(hit) > 12 else ""
    return (f"- {k} tiles in {len(hit)} datasets have a header box more than {T.OUTLIER_FACTOR} times "
            "their dataset's median tile box that also reaches well beyond the dataset's other tiles "
            "(one Connecticut tile's box runs out to sea past Cape Cod). The build reads only the "
            "headers, so it does not know which points stretch the box. Their rows in the tile files "
            "keep the header box, which is what the file says; the dataset's footprint and its item "
            f"`bbox` leave them out, so a dataset search does not match places far from the data. The tiles: {shown}{more}.")


def root_agents(datasets, by_decade, skipped, updated) -> str:
    n, t, b, p = tot(datasets)
    folders = Counter(d["g"] for d in datasets)
    frow = [[f"`{g}`", c] for g, c in sorted(folders.items())]
    fcheck = claim_check(f"'{DATASETS_URL}'", {"geoid_folder": "geoid_folder"}, {"n": "count(*)"},
                         sorted(folders.items()))
    pf = Counter()
    for d in datasets:
        for k, v in d["summ"]["point_formats"].items():
            pf[int(k)] += v
    pfrow = [[k, f"{v:,}"] for k, v in sorted(pf.items())]
    pfcheck = claim_check(f"'{TILES_URL}'", {"point_format": "point_format"}, {"n": "count(*)"},
                          sorted(pf.items()))
    src = Counter(d["time_source"] for d in datasets)
    no_gps = sum(1 for d in datasets if d["summ"]["tiles_with_gps_time"] == 0)
    some_gps = sum(1 for d in datasets if 0 < d["summ"]["tiles_with_gps_time"] < d["summ"]["tiles"])
    return f"""# Agent guide: {cfg.CATALOG_TITLE}

{nav("catalog.json")}

{n:,} NOAA coastal lidar datasets, {t:,} COPC tiles ({tb(b)} TB), linked in
place in `s3://noaa-nos-coastal-lidar-pds` (us-east-1, anonymous). Listed
{updated[:10]}. Nothing here needs credentials.

## Start here

| You want | Read |
|---|---|
| Datasets: names, years, agencies, footprints, counts | [`index/datasets.parquet`]({DATASETS_URL}), one row per dataset |
| Tiles anywhere: footprint, href, point count | [`index/tiles.parquet`]({TILES_URL}), one row per COPC file |
| Raw header fields of every tile | [`index/tile-headers.parquet`]({HEADERS_URL}) |
| One dataset as STAC | `<decade>s/<year>/[<place>/]dav-<id>/dav-<id>.json`; the `item_href` column gives the URL |
| One dataset's tiles as STAC items | `tiles.parquet` beside that item; the `tiles_href` column gives the URL |
| The datasets of a year as STAC | `<decade>s/<year>/items.parquet` |

Column tables are in the [index agent guide](index/AGENTS.md). The join key
is NOAA's dataset ID: `dataset_id` in the index files, `dav:id` in the STAC
items, and the folder name in the bucket (`laz/<geoid_folder>/<id>/`).

## Rules that prevent wrong answers

- {CRS_NOTE}
- {DENSITY_NOTE}
- A dataset's `year` is its start year from NOAA's table (`dav:year` keeps
  the table's label, such as `2016 - 2017`). Collections are by that year.
- Tile times come from the files only when the file says it uses adjusted
  standard GPS time and the time falls within a year of the dataset's
  years; `time_source` says which. In {no_gps} datasets no tile has a
  usable time, and in {some_gps} only some tiles do. A dataset item takes
  its period from the tile times when every tile has one ({src.get("gps", 0)}
  datasets), else from the ISO record's time period, widened to any tile times
  ({src.get("iso", 0)}),
  else from the years in NOAA's table, or failing those from the year that
  leads the dataset's name ({src.get("year", 0)}); a dataset with only some
  tile times and no ISO period or table years takes those tile times.
- `checksum` and `file:checksum` are an MD5 multihash (`d50110...`) taken
  from the S3 ETag; they are null where NOAA uploaded the file in parts,
  since that ETag is not an MD5. `size` is always set. The few small
  metadata assets (tile indexes, ISO records) uploaded in parts carry a
  SHA-256 multihash (`1220...`) computed from the file instead.
{outlier_rule(datasets)}
- `region` is the Natural Earth admin-1 division (a US state by name) the
  footprint overlaps most. `regions` on the item lists every one it
  overlaps, largest first.

## What the data holds

Datasets per geoid folder:

{table(["Folder", "Datasets"], frow)}

{fcheck}

Tiles per LAS point data record format (6 has no colour, 7 adds RGB, 8
adds RGB and near-infrared, as the [ASPRS LAS 1.4 specification](https://github.com/ASPRSorg/LAS)
defines them):

{table(["Point format", "Tiles"], pfrow)}

{pfcheck}

{ITEM_PROPERTIES}

## Queries

The largest datasets:

```sql
SELECT dataset_id, name, year, tile_count, round(size_bytes / 1e12, 2) AS tb
FROM '{DATASETS_URL}'
ORDER BY size_bytes DESC
LIMIT 5;
```

Datasets per start year and agency:

```sql
SELECT year, source, count(*) AS datasets, sum(tile_count) AS tiles
FROM '{DATASETS_URL}'
GROUP BY ALL
ORDER BY year DESC, datasets DESC
LIMIT 10;
```

Read points with PDAL: see the [README](README.md#find-tiles-and-read-points).
{len(skipped)} NOAA datasets have no COPC and are not here; the README lists them.
"""


# --------------------------------------------------------------------------
# Index
# --------------------------------------------------------------------------

def col_table(spec) -> str:
    return table(["Column", "Type", "Meaning"], [[f"`{a}`", f"`{b}`", c] for a, b, c in spec])


def index_readme(datasets) -> str:
    n, t, b, p = tot(datasets)
    return f"""# Index of every dataset and COPC tile

{nav("index/collection.json")}

Two GeoParquet files over the whole catalog, for search without STAC:
[`datasets.parquet`]({DATASETS_URL}) (one row per dataset) and
[`tiles.parquet`]({TILES_URL}) (one row per COPC file; the row counts are the assets' `table:row_count`). Both are
GeoParquet 1.1 in OGC:CRS84 with a `bbox` covering column, sorted along a
Hilbert curve so a bounding-box filter reads few row groups.
[`tile-headers.parquet`]({HEADERS_URL}) keeps the raw header fields of every
tile, as read, and is what the sync reads instead of every file again.

The map shows dataset footprints by start year, and from zoom 11 the tiles.
Read the [agent guide](AGENTS.md) for every column.

## Quickstart

Tiles per horizontal coordinate system, the first thing to know before
merging tiles from several datasets:

```sql
SELECT horizontal_epsg, count(*) AS tiles, count(DISTINCT dataset_id) AS datasets
FROM '{TILES_URL}'
GROUP BY ALL
ORDER BY tiles DESC
LIMIT 5;
```

## Known limitations

- Tile footprints are the header boxes of the files, reprojected: they cover
  the file's points but also any empty corners, so a window query can return
  a tile with no points in the window.
- {sum(len(d["summ"].get("outlier_tiles") or []) for d in datasets)} tiles have a header box stretched far beyond their dataset's other
  tiles; the [catalog agent guide](../AGENTS.md) lists them.
- `checksum` is null for the {sum(d["summ"]["tiles"] - d["summ"]["single_part_checksums"] for d in datasets):,} tiles NOAA uploaded in parts.

{claim_check(f"'{TILES_URL}'", {}, {"nulls": "count(*) FILTER (WHERE checksum IS NULL)"},
             [(sum(d["summ"]["tiles"] - d["summ"]["single_part_checksums"] for d in datasets),)])}

## Licence

NOAA's terms, quoted, are in the [catalog README](../README.md#licence-and-citation).
"""


def index_agents(datasets) -> str:
    big, x, y = example_point(datasets)
    srcs = Counter(d["rec"].get("source") or "(not named)" for d in datasets)
    top = sorted(srcs.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    names = ", ".join(lit(s) for s, _ in top)
    check = claim_check(f"(SELECT * FROM '{DATASETS_URL}' WHERE coalesce(source, '(not named)') IN ({names}))",
                        {"source": "coalesce(source, '(not named)')"}, {"n": "count(*)"}, top)
    return f"""# Agent guide: index collection

{nav("index/collection.json")}

## `datasets.parquet`

{col_table(cfg.DATASET_COLUMNS)}

## `tiles.parquet`

{col_table(cfg.TILE_INDEX_COLUMNS)}

## `tile-headers.parquet`

The fields of each COPC file's LAS 1.4 header and COPC info record, as
`tools/read_headers.py` read them. No geometry: the bounds are in the
file's own coordinate system.

{col_table(cfg.HEADER_COLUMNS)}

[`tile-crs.parquet`]({CRS_URL}):

{col_table(cfg.CRS_COLUMNS)}

## Agencies

The ten agencies with the most datasets, as NOAA's table names them:

{table(["Source agency", "Datasets"], [[md(s), c] for s, c in top])}

{check}

## Queries

Tiles of one dataset in a window, densest first:

```sql
SELECT tile_id, href, point_count, points_per_m2
FROM '{TILES_URL}'
WHERE dataset_id = {big['d']}
  AND bbox.xmin < {x + 0.05:.3f} AND bbox.xmax > {x - 0.05:.3f}
ORDER BY points_per_m2 DESC
LIMIT 5;
```

Datasets over a point, newest first:

```sql
SELECT dataset_id, name, year, source, points_per_m2
FROM '{DATASETS_URL}'
WHERE bbox.xmin <= {x} AND bbox.xmax >= {x} AND bbox.ymin <= {y} AND bbox.ymax >= {y}
ORDER BY year DESC
LIMIT 5;
```

{DENSITY_NOTE}
"""


# --------------------------------------------------------------------------
# Decades, years, places
# --------------------------------------------------------------------------

def decade_readme(dec, lst) -> str:
    by_year = defaultdict(list)
    for d in lst:
        by_year[d["year"]].append(d)
    rows, exp = [], []
    for y in sorted(by_year):
        yn, yt, yb, yp = tot(by_year[y])
        rows.append([f"[{y}]({y}/collection.json)", yn, f"{yt:,}", tb(yb), bn(yp)])
        exp.append((int(y), yn, yt))
    dec0 = int(dec[:4])
    src = f"(SELECT * FROM '{DATASETS_URL}' WHERE year BETWEEN {dec0} AND {dec0 + 9})"
    check = claim_check(src, {"year": "year"}, {"n": "count(*)", "tiles": "sum(tile_count)"}, exp)
    return f"""# Coastal lidar datasets of the {dec}

{nav(f"{dec}/catalog.json")}

One collection per start year.

{table(["Start year", "Datasets", "COPC tiles", "TB", "Billion points"], rows)}

{check}

See the [catalog README](../README.md) for the licence and how to read the
points, and the [agent guide](AGENTS.md) for the layout.
"""


def decade_agents(dec, lst) -> str:
    years = sorted({d["year"] for d in lst})
    srcs = Counter(d["rec"].get("source") or "(not named)" for d in lst)
    top = sorted(srcs.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return f"""# Agent guide: datasets of the {dec}

{nav(f"{dec}/catalog.json")}

Collections `noaa-coastal-lidar-<year>` for {", ".join(years)}, each at
`./<year>/collection.json` with its dataset items as STAC-GeoParquet at
`./<year>/items.parquet`. The most frequent agencies of the decade:
{"; ".join(f"{md(s)} ({c})" for s, c in top)}.

Datasets of the decade from the index:

```sql
SELECT year, count(*) AS datasets, sum(tile_count) AS tiles
FROM '{DATASETS_URL}'
WHERE year BETWEEN {int(dec[:4])} AND {int(dec[:4]) + 9}
GROUP BY year
ORDER BY year;
```

Column tables and rules are in the [catalog agent guide](../AGENTS.md).
"""


def dataset_rows(lst, link_prefix=""):
    rows = []
    for d in sorted(lst, key=lambda x: (-x["summ"]["bytes"], x["item_id"])):
        href = f"{link_prefix}{d['item_id']}/{d['item_id']}.json"
        rows.append([f"[{d['d']}]({href})", md(d["rec"]["name"]), md(d["rec"].get("source") or ""),
                     f"{d['summ']['tiles']:,}", gb(d["summ"]["bytes"]), md(d["place"])])
    return rows


def year_readme(year, lst, groups) -> str:
    n, t, b, p = tot(lst)
    rel = f"{cfg.decade_of(year)}/{year}/collection.json"
    if groups:
        per = defaultdict(list)
        for d in lst:
            per[d["group"]].append(d)
        grows = [[f"[{md(per[g][0]['group_title'])}]({g}/catalog.json)", len(per[g]),
                  f"{sum(x['summ']['tiles'] for x in per[g]):,}", tb(sum(x["summ"]["bytes"] for x in per[g]))]
                 for g in sorted(per)]
        exp = sorted(Counter(d["place"] for d in lst).items())
        split = sorted({d["place"] for d in lst if d["group_source"] is not None})
        note = (f" A place with {cfg.GROUP_AT} or more datasets in the year ({', '.join(map(md, split))}) "
                "is split further by source agency." if split else "")
        body = (f"The items are grouped by place, the Natural Earth admin-1 division each footprint "
                f"overlaps most:\n\n{table(['Place', 'Datasets', 'COPC tiles', 'TB'], grows)}\n\n"
                + (note.strip() + "\n\n" if note else "")
                + claim_check(f"(SELECT * FROM '{DATASETS_URL}' WHERE year = {int(year)})",
                              {"region": "region"}, {"n": "count(*)"}, exp))
    else:
        exp = sorted((int(d["d"]), d["summ"]["tiles"]) for d in lst)
        body = (table(["ID", "Name", "Source agency", "COPC tiles", "GB", "Place"], dataset_rows(lst)) + "\n\n"
                + claim_check(f"(SELECT * FROM '{DATASETS_URL}' WHERE year = {int(year)})",
                              {"dataset_id": "dataset_id"}, {"tiles": "tile_count"}, exp))
    agencies = Counter(d["rec"]["source"] for d in lst if d["rec"].get("source"))
    unnamed = sum(1 for d in lst if not d["rec"].get("source"))
    top = ", ".join(md(a) for a, _ in agencies.most_common(3))
    more = f" and {len(agencies) - 3} other agencies" if len(agencies) > 3 else ""
    flown = (f"They were flown for {top}{more}" if agencies else "NOAA's table names no source agency for them")
    if agencies and unnamed:
        flown += f" (NOAA's table names no agency for {unnamed} of them)"
    return f"""# Coastal lidar datasets started in {year}

{nav(rel)}

{n} dataset{"" if n == 1 else "s"} whose survey started in {year}, {t:,} COPC tiles, {tb(b)} TB,
{bn(p)} billion points. {flown}, and the NOAA
Office for Coastal Management gathers and serves them through
[Digital Coast]({cfg.DIGITAL_COAST_PAGE}), from its
[public bucket]({cfg.AWS_REGISTRY_PAGE}).

{body}

Each dataset is a STAC item with its tiles as STAC-GeoParquet in
`tiles.parquet` beside it. The map shows footprints by point density,
datasets below zoom 11 and tiles from zoom 11, in the same classes for every
year so that years compare; a second style colours them by source agency.

## Quickstart

The year's densest datasets, from the index:

```sql
SELECT dataset_id, name, source, tile_count, round(points_per_m2, 1) AS points_per_m2
FROM '{DATASETS_URL}'
WHERE year = {int(year)}
ORDER BY points_per_m2 DESC NULLS LAST
LIMIT 5;
```

{year_limits(lst)}

Licence and reading recipes are in the [catalog README](../../README.md), and
NOAA's accuracy statement in its [fitness for use](../../README.md#fitness-for-use) section; the year's quirks, dataset by dataset, are in
the [agent guide](AGENTS.md).
"""


def year_limits(lst) -> str:
    """Known limitations of one year's datasets, as counts from the summaries."""
    n = len(lst)
    low = sum(1 for d in lst if (d.get("ppm2") or 0) < 2)
    no_t = sum(1 for d in lst if d["summ"]["tiles_with_gps_time"] == 0)
    part = sum(1 for d in lst if 0 < d["summ"]["tiles_with_gps_time"] < d["summ"]["tiles"])
    mixed = sum(1 for d in lst if len(d["summ"]["crs"]) > 1)
    no_iso = sum(1 for d in lst if not d["rec"].get("iso_key"))
    out = [f"- {low} of {n} have a header point density under 2 per square metre (or none computed), "
           "the USGS QL2 threshold" + ("; they are below QL2 unless the footprint takes in large empty "
                                        "areas, such as deep water in a bathymetric survey." if low else ".")]
    if no_t or part:
        out.append(f"- {no_t} have no usable tile times and {part} have times on only some tiles.")
    if mixed:
        out.append(f"- {mixed} mix coordinate systems across their tiles.")
    if no_iso:
        out.append(f"- {no_iso} have no ISO record in NOAA's bucket.")
    check = claim_check(f"(SELECT * FROM '{DATASETS_URL}' WHERE year = {int(lst[0]['year'])})", {},
                        {"n": "count(*)", "low": "count(*) FILTER (WHERE coalesce(points_per_m2, 0) < 2)"},
                        [(n, low)])
    return "## Known limitations\n\n" + "\n".join(out) + "\n\n" + check


ITEM_PROPERTIES = """## Dataset item properties

`title` and `description` (NOAA's table name and ISO abstract),
`start_datetime` and `end_datetime`, `pc:count` (the sum of the tiles' point
counts), `pc:schemas` (the dimensions of the most common point format),
`proj:code` and `proj:wkt2` (the coordinate system of most tiles), `dav:id`,
`dav:geoid_folder`, `dav:year`, `dav:source`, `dav:vertical_datum`,
`dav:horizontal_crs`, `dav:tile_count`, `dav:size_bytes`, `dav:time_source`,
`regions`, and where the ISO record has them `dav:cite_as` and
`dav:use_constraints`. Assets: `tiles` (the tile index), `sample` (one COPC
tile, with NOAA's classification classes where NOAA lists them),
`iso-metadata` and `tile-index` (NOAA's GeoPackage)."""


def _top(counter, n=3, raw=False):
    parts = [f"{k if raw else md(k)} ({v})" for k, v in counter.most_common(n)]
    more = len(counter) - n
    return ", ".join(parts) + (f", and {more} more" if more > 0 else "")


def year_profile(lst) -> str:
    """What sets one year's datasets apart, generated from the summaries:
    coordinate systems, vertical datums, point formats, geoid folders,
    time sources, and the datasets that mix several coordinate systems."""
    horiz, vert, fmt, folder, tsrc, agency = (Counter() for _ in range(6))
    mixed = []
    for d in lst:
        crs = d["summ"]["crs"]
        main = crs[0] if crs else {}
        horiz[main.get("horizontal_name") or "(no CRS in header)"] += 1
        vert[main.get("vertical_name") or "(none named)"] += 1
        for k in d["summ"]["point_formats"]:
            fmt[f"format {k}"] += 1
        folder[f"`{d['g']}`"] += 1
        tsrc[d["time_source"] or "none"] += 1
        agency[d["rec"].get("source") or "(not named)"] += 1
        if len(crs) > 1:
            mixed.append(f"[{d['d']}]({_item_href(d)}) ({len(crs)} systems)")
    lines = [
        "## This year's datasets",
        "",
        f"- Source agencies: {_top(agency, 4)}.",
        f"- Horizontal systems (of most tiles): {_top(horiz)}.",
        f"- Vertical datums: {_top(vert)}.",
        f"- Point formats (datasets with any tile in each): {_top(fmt, 4)}.",
        f"- Geoid folders: {_top(folder, 6, raw=True)}.",
        "- Period source (`dav:time_source`): " + _top(Counter({f"`{k}`": v for k, v in tsrc.items()}), 4, raw=True) + ".",
    ]
    if mixed:
        lines.append(f"- Tiles in more than one coordinate system: {', '.join(sorted(mixed)[:8])}"
                     + (f", and {len(mixed) - 8} more" if len(mixed) > 8 else "")
                     + ". Reproject per tile, from each tile's own WKT, before merging.")
    def ids(sel, why):
        hit = sorted((d for d in lst if sel(d)), key=lambda d: int(d["d"]))
        if not hit:
            return
        shown = "; ".join(f"[{d['d']}]({_item_href(d)}) {md(d['rec']['name'])}" for d in hit[:5])
        more = (f"; and {len(hit) - 5} more: " + ", ".join(f"[{d['d']}]({_item_href(d)})" for d in hit[5:])
                if len(hit) > 5 else "")
        lines.append(f"- {why} ({len(hit)}): {shown}{more}.")
    ids(lambda d: d["summ"]["tiles_with_gps_time"] == 0,
        "No tile has a usable GPS time, so the dataset's period comes from the ISO record, the table or the name, and its STAC tile rows carry that period")
    ids(lambda d: 0 < d["summ"]["tiles_with_gps_time"] < d["summ"]["tiles"],
        "Only some tiles have a usable GPS time")
    ids(lambda d: not d["rec"].get("iso_key"), "No ISO record in the bucket, so `description` is NOAA's title and there is no `dav:cite_as` or `dav:use_constraints`")
    ids(lambda d: bool(d["summ"].get("outlier_tiles")), "A tile with an oversized header box, left out of the footprint")
    lines += ["", "Item properties are listed in the [catalog agent guide](../../AGENTS.md#dataset-item-properties)."]
    return "\n".join(lines)


def _item_href(d) -> str:
    rel = d["dir"].split("/", 2)[2]  # below the year directory
    return f"{rel}/{d['item_id']}.json"


def year_agents(year, lst, groups) -> str:
    big = max(lst, key=lambda d: (d["summ"]["tiles"], d["item_id"]))
    rel = f"{cfg.decade_of(year)}/{year}/collection.json"
    tiles_url = cfg.public_url(f"{big['dir']}/tiles.parquet")
    items_url = cfg.public_url(f"{cfg.decade_of(year)}/{year}/items.parquet")
    layout = ("`./<place>/dav-<id>/dav-<id>.json`, with the place subcatalogs at `./<place>/catalog.json`"
              if groups else "`./dav-<id>/dav-<id>.json`")
    return f"""# Agent guide: coastal lidar datasets started in {year}

{nav(rel)}

Collection `{cfg.collection_id(year)}`: {len(lst)} dataset items at
{layout}. [`items.parquet`]({items_url}) holds the same items as
STAC-GeoParquet, one row per dataset.

{year_profile(lst)}

## Queries

The datasets of the year:

```sql
SELECT id, title, "dav:tile_count" AS tiles
FROM '{items_url}'
ORDER BY tiles DESC
LIMIT 5;
```

Tiles of dataset {big['d']} (the year's largest by tile count) as STAC
rows, with the COPC href:

```sql
SELECT id, assets.data.href AS href, "pc:count", start_datetime
FROM '{tiles_url}'
ORDER BY "pc:count" DESC
LIMIT 5;
```

Rules, column tables and PDAL recipes are in the
[catalog agent guide](../../AGENTS.md).
"""


def group_where(year, lst) -> str:
    """The SQL filter that selects a group's datasets from the index."""
    w = f"year = {int(year)} AND region = {lit(lst[0]['place'])}"
    src = lst[0]["group_source"]
    if src is not None:
        w += f" AND source = {lit(src)}" if src else " AND source IS NULL"
    return w


def group_readme(year, group, lst) -> str:
    n, t, b, p = tot(lst)
    place = lst[0]["place"]
    title = lst[0]["group_title"]
    rel = f"{cfg.decade_of(year)}/{year}/{group}/catalog.json"
    exp = sorted((int(d["d"]), d["summ"]["tiles"]) for d in lst)
    check = claim_check(f"(SELECT * FROM '{DATASETS_URL}' WHERE {group_where(year, lst)})",
                        {"dataset_id": "dataset_id"}, {"tiles": "tile_count"}, exp)
    by = (f" and whose source agency is {md(lst[0]['group_source'])}" if lst[0]["group_source"]
          else " and whose source agency NOAA's table leaves empty" if lst[0]["group_source"] == "" else "")
    return f"""# {md(title)}: coastal lidar datasets started in {year}

{nav(rel)}

{n} dataset{"" if n == 1 else "s"}, {t:,} COPC tiles, {tb(b)} TB, whose footprints lie mostly in
{md(place)}{by}.

{table(["ID", "Name", "Source agency", "COPC tiles", "GB", "Place"], dataset_rows(lst))}

{check}

Licence and reading recipes are in the [catalog README](../../../README.md).
"""


def group_agents(year, group, lst) -> str:
    title = lst[0]["group_title"]
    return f"""# Agent guide: {md(title)}, {year}

{nav(f"{cfg.decade_of(year)}/{year}/{group}/catalog.json")}

{len(lst)} dataset items of collection `{cfg.collection_id(year)}`, at
`./dav-<id>/dav-<id>.json` with each dataset's tiles in
`./dav-<id>/tiles.parquet`. The same datasets in the index:

```sql
SELECT dataset_id, name, tile_count, points_per_m2
FROM '{DATASETS_URL}'
WHERE {group_where(year, lst)}
ORDER BY tile_count DESC;
```

Item properties are listed in the [catalog agent guide](../../../AGENTS.md#dataset-item-properties).
"""


# --------------------------------------------------------------------------

def write_all(out: Path, datasets, by_year, updated, skipped):
    def w(rel: str, readme: str, agents: str):
        d = out / rel
        (d / "README.md").write_text(readme, encoding="utf-8")
        (d / "AGENTS.md").write_text(agents, encoding="utf-8")

    by_decade = defaultdict(list)
    for d in datasets:
        by_decade[cfg.decade_of(d["year"])].append(d)
    w("", root_readme(datasets, by_decade, skipped, updated), root_agents(datasets, by_decade, skipped, updated))
    w("index", index_readme(datasets), index_agents(datasets))
    for dec, lst in by_decade.items():
        w(dec, decade_readme(dec, lst), decade_agents(dec, lst))
    for year, lst in by_year.items():
        groups = {d["group"] for d in lst if d["group"]}
        base = f"{cfg.decade_of(year)}/{year}"
        w(base, year_readme(year, lst, groups), year_agents(year, lst, groups))
        for g in groups:
            glst = [d for d in lst if d["group"] == g]
            w(f"{base}/{g}", group_readme(year, g, glst), group_agents(year, g, glst))
