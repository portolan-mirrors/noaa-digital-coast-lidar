"""Footprint tiles and styles for every collection.

For each year collection and for the index collection:

- footprints.pmtiles, two layers: `datasets` (dataset footprints, zoom 0
  to 14) and `tiles` (COPC tile footprints, zoom 9 to 14), built with
  tippecanoe from the GeoParquet the collection references.
- styles/*.json, MapLibre styles over that file. Each fill layer colours by
  a `step` or `match` expression, so the data browser draws a legend.

Run after tools/build_catalog.py. A collection's PMTiles is rebuilt only
when its inputs changed (a digest of the source rows in work/build/visuals/).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import duckdb

import site_config as cfg
from common import WORK

OUT = WORK / "build" / "catalog"
STATE = WORK / "build" / "visuals"
TIPPECANOE = os.environ.get("TIPPECANOE", "tippecanoe")
TILE_JOIN = os.environ.get("TILE_JOIN", "tile-join")
TILES_MINZOOM = 9
CENTRES_MAXZOOM = 7

# Colours for the source-agency style: Okabe-Ito, then grey for the rest.
AGENCY_COLORS = ["#E69F00", "#56B4E9", "#009E73", "#F0E442", "#0072B2", "#D55E00", "#CC79A7", "#000000"]


def _con():
    con = duckdb.connect()
    con.sql("INSTALL spatial; LOAD spatial;")
    try:  # DuckDB 2.0 asks for the axis order to be stated
        con.sql("SET geometry_always_xy = true")
    except duckdb.Error:
        pass
    return con


def _geom(con, path: Path) -> str:
    """The geometry column as GEOMETRY: DuckDB reads GeoParquet geometry as
    GEOMETRY when the spatial extension is loaded, and as BLOB otherwise."""
    t = {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT geometry FROM read_parquet('{path}')").fetchall()}
    return "geometry" if t["geometry"].startswith("GEOMETRY") else "ST_GeomFromWKB(geometry)"


def export(con, year: str | None, ds_path: Path, tiles_path: Path) -> str:
    """Write the two GeoJSONSeq inputs; return a digest of what they hold."""
    idx = OUT / "index"
    gd, gt = _geom(con, idx / "datasets.parquet"), _geom(con, idx / "tiles.parquet")
    where = f"WHERE year = {int(year)}" if year else ""
    con.execute(f"""COPY (
        SELECT dataset_id, name, year, coalesce(source, '(not named)') AS source, tile_count,
               point_count, round(points_per_m2, 2) AS points_per_m2,
               round(size_bytes / 1e9, 2) AS size_gb, region,
               {gd} AS geometry
        FROM read_parquet('{idx / "datasets.parquet"}') {where}
    ) TO '{ds_path}' (FORMAT gdal, DRIVER 'GeoJSONSeq')""")
    con.execute(f"""COPY (
        SELECT dataset_id, tile_id, year, point_count, round(points_per_m2, 2) AS points_per_m2,
               {gt} AS geometry
        FROM read_parquet('{idx / "tiles.parquet"}') {where}
    ) TO '{tiles_path}' (FORMAT gdal, DRIVER 'GeoJSONSeq')""")
    con.execute(f"""COPY (
        SELECT dataset_id, name, year, coalesce(source, '(not named)') AS source,
               round(points_per_m2, 2) AS points_per_m2, ST_PointOnSurface({gd}) AS geometry
        FROM read_parquet('{idx / "datasets.parquet"}') {where}
    ) TO '{ds_path.with_suffix(".centres.geojsonl")}' (FORMAT gdal, DRIVER 'GeoJSONSeq')""")
    h = hashlib.sha256()
    for p in (ds_path, tiles_path, ds_path.with_suffix(".centres.geojsonl")):
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def tile(ds_path: Path, tiles_path: Path, out: Path, name: str) -> None:
    """Two tippecanoe runs (datasets from zoom 0, tiles from zoom 9) joined."""
    tmp = out.with_suffix(".tmp.pmtiles")
    a, b = out.with_suffix(".datasets.pmtiles"), out.with_suffix(".tiles.pmtiles")
    c = out.with_suffix(".centres.pmtiles")
    common = ["--force", "-q", "-z14", "--no-tiny-polygon-reduction", "--simplification=4"]
    subprocess.run([TIPPECANOE, "-o", str(a), *common, "-Z0", "-l", "datasets",
                    "--coalesce-densest-as-needed", str(ds_path)], check=True)
    subprocess.run([TIPPECANOE, "-o", str(c), "--force", "-q", "-Z0", f"-z{CENTRES_MAXZOOM}", "-l", "dataset_centres",
                    "-r1", "--no-feature-limit", "--no-tile-size-limit", str(ds_path.with_suffix(".centres.geojsonl"))],
                   check=True)
    subprocess.run([TIPPECANOE, "-o", str(b), *common, f"-Z{TILES_MINZOOM}", "-l", "tiles",
                    "--drop-densest-as-needed", str(tiles_path)], check=True)
    subprocess.run([TILE_JOIN, "-o", str(tmp), "--force", "-q", "--no-tile-size-limit",
                    "-n", name, "-A", "NOAA Office for Coastal Management; Portolan mirror", str(a), str(b), str(c)],
                   check=True)
    for f in (a, b, c):
        f.unlink()
    tmp.replace(out)


def set_header_bounds(path: Path, bbox) -> None:
    """Write the data's own bounds, centre and a zoom that fits them into
    the PMTiles v3 header. tile-join writes the bounds of the tiles it
    joined, which reach past the data (to 180 degrees when a zoom 0 tile is
    in the archive)."""
    import math
    import struct
    w, s, e, n = bbox
    span = max(e - w, (n - s) * 1.5, 1e-6)
    zoom = max(0, min(14, int(math.floor(math.log2(360 * 2 / span)))))
    with path.open("r+b") as f:
        head = f.read(127)
        if head[:7] != b"PMTiles" or head[7] != 3:
            raise SystemExit(f"{path}: not a PMTiles v3 archive")
        f.seek(102)
        f.write(struct.pack("<iiiiBii", round(w * 1e7), round(s * 1e7), round(e * 1e7), round(n * 1e7),
                            zoom, round((w + e) / 2 * 1e7), round((s + n) / 2 * 1e7)))


def density_fill() -> list:
    return ["step", ["coalesce", ["get", "points_per_m2"], 0], *cfg.DENSITY_STEPS]


def year_fill() -> list:
    return ["step", ["get", "year"], *cfg.YEAR_STEPS]


def agency_fill(sources: list[str]) -> list:
    expr: list = ["match", ["get", "source"]]
    for s, c in zip(sources, AGENCY_COLORS):
        expr += [s, c]
    return expr + ["#bdbdbd"]


def style(name: str, description: str, ds_fill, tile_fill) -> dict:
    return {
        "version": 8,
        "name": name,
        "metadata": {"description": description},
        "sources": {"data": {"type": "vector", "url": "pmtiles://../footprints.pmtiles",
                             "attribution": "NOAA Office for Coastal Management"}},
        "layers": [
            {"id": "datasets-fill", "type": "fill", "source": "data", "source-layer": "datasets",
             "maxzoom": 11, "paint": {"fill-color": ds_fill, "fill-opacity": 0.75}},
            {"id": "datasets-outline", "type": "line", "source": "data", "source-layer": "datasets",
             "paint": {"line-color": "#1a1a1a", "line-width": ["interpolate", ["linear"], ["zoom"], 0, 0.6, 10, 1.2]}},
            {"id": "dataset-centres", "type": "circle", "source": "data", "source-layer": "dataset_centres",
             "maxzoom": 7, "paint": {"circle-color": ds_fill, "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 3.5, 7, 6],
                                     "circle-stroke-color": "#1a1a1a", "circle-stroke-width": 0.8}},
            {"id": "tiles-fill", "type": "fill", "source": "data", "source-layer": "tiles",
             "minzoom": 11, "paint": {"fill-color": tile_fill, "fill-opacity": 0.7}},
            {"id": "tiles-outline", "type": "line", "source": "data", "source-layer": "tiles",
             "minzoom": 11, "paint": {"line-color": "#333333", "line-width": 0.4}},
        ],
    }


DENSITY_DESC = (
    "Points per square metre: the point count in the LAS headers over the footprint area. "
    "Classes break at 0.5, 2, 8 and 20; the first three are the nominal pulse densities of USGS "
    "3DEP quality levels 3, 2 and 1 (QL0 and QL1 share 8). Point density counts every return, "
    "so it runs higher than pulse density. Datasets below zoom 11, COPC tiles from zoom 11."
)


def styles_for(year: str | None, sources: list[str]) -> list[tuple[str, dict, bool]]:
    dens = style("Point density", DENSITY_DESC, density_fill(), density_fill())
    if year is None:
        yr = style("Start year of the dataset",
                   "Datasets coloured by start year in five-year bands (to 1999, 2000 to 2004, ... 2020 "
                   "and later). COPC tiles from zoom 11, coloured the same way.", year_fill(), year_fill())
        return [("start-year", yr, True), ("point-density", dens, False)]
    ag = style("Source agency",
               f"Datasets coloured by the source agency NOAA's dataset table names; the {len(sources)} "
               "most frequent agencies of the year get a colour, the rest grey. COPC tiles from zoom 11 "
               "by point density.", agency_fill(sources), density_fill())
    return [("point-density", dens, True), ("source-agency", ag, False)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    con = _con()
    years = [r[0] for r in con.execute(
        f"SELECT DISTINCT CAST(year AS VARCHAR) FROM read_parquet('{OUT / 'index' / 'datasets.parquet'}') ORDER BY 1"
    ).fetchall()]
    targets = [(None, OUT / "index")] + [(y, OUT / cfg.decade_of(y) / y) for y in years]
    meta = {}
    for year, cdir in targets:
        label = year or "index"
        with tempfile.TemporaryDirectory(dir=WORK / "build") as td:
            dsp, tp = Path(td) / "datasets.geojsonl", Path(td) / "tiles.geojsonl"
            digest = export(con, year, dsp, tp)
            stamp = STATE / f"{label}.sha256"
            out = cdir / "footprints.pmtiles"
            if args.force or not out.exists() or not stamp.exists() or stamp.read_text() != digest:
                print(f"{label}: tiling", file=sys.stderr, flush=True)
                tile(dsp, tp, out, cfg.CATALOG_TITLE if year is None else f"Coastal lidar {year}")
                stamp.write_text(digest)
            bounds = json.loads((cdir / "collection.json").read_text())["extent"]["spatial"]["bbox"][0]
            set_header_bounds(out, bounds)
        where = f"WHERE year = {int(year)}" if year else ""
        srcs = Counter(dict(con.execute(
            f"""SELECT coalesce(source, '(not named)'), count(*) FROM read_parquet('{OUT / 'index' / 'datasets.parquet'}')
                {where} GROUP BY 1""").fetchall()))
        top = [s for s, _ in sorted(srcs.items(), key=lambda kv: (-kv[1], kv[0]))][: len(AGENCY_COLORS)]
        sdir = cdir / "styles"
        sdir.mkdir(exist_ok=True)
        for old in sdir.glob("*.json"):
            old.unlink()
        entries = []
        for sid, doc, default in styles_for(year, top):
            (sdir / f"{sid}.json").write_text(json.dumps(doc, indent=2) + "\n")
            entries.append({"id": sid, "title": doc["name"], "description": doc["metadata"]["description"],
                            "default": default})
        meta[label] = {"styles": entries, "agencies": top}
    (STATE / "styles.json").write_text(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()
