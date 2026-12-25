"""Tile rows: from cached COPC headers to footprints, times and STAC fields.

Everything here is derived from the file headers (tools/read_headers.py)
and the coordinate system WKT each file carries.
"""
from __future__ import annotations

import functools
from datetime import datetime, timedelta, timezone

import numpy as np
from pyproj import CRS, Transformer

GPS_EPOCH = datetime(1980, 1, 6, tzinfo=timezone.utc)
# GPS time runs ahead of UTC by the leap seconds since 1980. (UTC start of
# each offset, seconds.) Source: IERS Bulletin C, https://hpiers.obspm.fr/eoppc/bul/bulc/Leap_Second.dat
LEAPS = [
    (datetime(1981, 7, 1, tzinfo=timezone.utc), 1), (datetime(1982, 7, 1, tzinfo=timezone.utc), 2),
    (datetime(1983, 7, 1, tzinfo=timezone.utc), 3), (datetime(1985, 7, 1, tzinfo=timezone.utc), 4),
    (datetime(1988, 1, 1, tzinfo=timezone.utc), 5), (datetime(1990, 1, 1, tzinfo=timezone.utc), 6),
    (datetime(1991, 1, 1, tzinfo=timezone.utc), 7), (datetime(1992, 7, 1, tzinfo=timezone.utc), 8),
    (datetime(1993, 7, 1, tzinfo=timezone.utc), 9), (datetime(1994, 7, 1, tzinfo=timezone.utc), 10),
    (datetime(1996, 1, 1, tzinfo=timezone.utc), 11), (datetime(1997, 7, 1, tzinfo=timezone.utc), 12),
    (datetime(1999, 1, 1, tzinfo=timezone.utc), 13), (datetime(2006, 1, 1, tzinfo=timezone.utc), 14),
    (datetime(2009, 1, 1, tzinfo=timezone.utc), 15), (datetime(2012, 7, 1, tzinfo=timezone.utc), 16),
    (datetime(2015, 7, 1, tzinfo=timezone.utc), 17), (datetime(2017, 1, 1, tzinfo=timezone.utc), 18),
]

# The dimensions of each LAS 1.4 point data record format COPC allows, with
# the names, sizes and types NOAA's own STAC items give for format 6
# (PDAL's dimension names and in-memory sizes). Format 7 adds Red, Green and
# Blue, and format 8 adds Infrared (LAS 1.4 R15, tables 17 to 19). Extra
# bytes dimensions are not listed.
_PDRF6 = [
    ("X", 8, "floating"), ("Y", 8, "floating"), ("Z", 8, "floating"),
    ("Intensity", 2, "unsigned"), ("ReturnNumber", 1, "unsigned"),
    ("NumberOfReturns", 1, "unsigned"), ("ScanDirectionFlag", 1, "unsigned"),
    ("EdgeOfFlightLine", 1, "unsigned"), ("Classification", 1, "unsigned"),
    ("Synthetic", 1, "unsigned"), ("KeyPoint", 1, "unsigned"), ("Withheld", 1, "unsigned"),
    ("Overlap", 1, "unsigned"), ("ScanAngleRank", 4, "floating"), ("UserData", 1, "unsigned"),
    ("PointSourceId", 2, "unsigned"), ("GpsTime", 8, "floating"), ("ScanChannel", 1, "unsigned"),
]
_RGB = [("Red", 2, "unsigned"), ("Green", 2, "unsigned"), ("Blue", 2, "unsigned")]
_NIR = [("Infrared", 2, "unsigned")]


def pc_schemas(point_format: int) -> list[dict]:
    dims = _PDRF6 + (_RGB if point_format in (7, 8) else []) + (_NIR if point_format == 8 else [])
    return [{"name": n, "size": s, "type": t} for n, s, t in dims]


def gps_to_utc(gps_seconds: float) -> datetime | None:
    """Adjusted standard GPS time (GPS seconds minus 1e9) to UTC."""
    if gps_seconds is None or not np.isfinite(gps_seconds):
        return None
    try:
        t = GPS_EPOCH + timedelta(seconds=float(gps_seconds) + 1e9)
    except OverflowError:
        return None
    offset = 0
    for start, n in LEAPS:
        if t - timedelta(seconds=n) >= start:
            offset = n
    return t - timedelta(seconds=offset)


@functools.lru_cache(maxsize=None)
def crs_info(wkt: str) -> dict:
    """Horizontal and vertical parts of a file's coordinate system."""
    crs = CRS.from_wkt(wkt)
    horiz, vert = crs, None
    if crs.is_compound:
        for sub in crs.sub_crs_list:
            if sub.is_vertical:
                vert = sub
            else:
                horiz = sub
    elif crs.is_vertical:
        horiz = None
        vert = crs
    h_epsg = horiz.to_epsg(min_confidence=70) if horiz is not None else None
    v_epsg = vert.to_epsg(min_confidence=70) if vert is not None else None
    unit = None
    if horiz is not None and horiz.axis_info:
        unit = horiz.axis_info[0].unit_name
    return {
        "name": crs.name,
        "horizontal_name": horiz.name if horiz is not None else None,
        "horizontal_epsg": h_epsg,
        "vertical_name": vert.name if vert is not None else None,
        "vertical_epsg": v_epsg,
        "horizontal_unit": unit,
        "wkt2": crs.to_wkt(),
        "is_geographic": bool(horiz is not None and horiz.is_geographic),
    }


@functools.lru_cache(maxsize=None)
def _transformer(wkt: str) -> Transformer:
    crs = CRS.from_wkt(wkt)
    if crs.is_compound:
        crs = next(s for s in crs.sub_crs_list if not s.is_vertical)
    return Transformer.from_crs(crs, "OGC:CRS84", always_xy=True)


def footprints(wkt: str, minx, miny, maxx, maxy, n: int = 4):
    """Each tile's header box as a ring of lon/lat points, n points per edge.

    Returns an array of shape (tiles, 4 * n + 1, 2).
    """
    minx, miny, maxx, maxy = (np.asarray(a, dtype=float) for a in (minx, miny, maxx, maxy))
    t = np.linspace(0.0, 1.0, n, endpoint=False)
    xs = np.concatenate([
        minx[:, None] + (maxx - minx)[:, None] * t,          # bottom, west to east
        np.repeat(maxx[:, None], n, 1),                       # east, south to north
        maxx[:, None] - (maxx - minx)[:, None] * t,           # top, east to west
        np.repeat(minx[:, None], n, 1),                       # west, north to south
    ], axis=1)
    ys = np.concatenate([
        np.repeat(miny[:, None], n, 1),
        miny[:, None] + (maxy - miny)[:, None] * t,
        np.repeat(maxy[:, None], n, 1),
        maxy[:, None] - (maxy - miny)[:, None] * t,
    ], axis=1)
    xs = np.concatenate([xs, xs[:, :1]], axis=1)
    ys = np.concatenate([ys, ys[:, :1]], axis=1)
    lon, lat = _transformer(wkt).transform(xs, ys)
    return np.stack([lon, lat], axis=-1)


def polygonal(g):
    """Only the polygon parts of a geometry: make_valid and set_precision can
    leave lines or points beside them (a GeometryCollection), which later
    overlays refuse as mixed-dimension input."""
    import shapely
    if g is None or g.is_empty or g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    parts = []
    for p in getattr(g, "geoms", [g]):
        if p.geom_type == "Polygon":
            parts.append(p)
        elif p.geom_type in ("MultiPolygon", "GeometryCollection"):
            q = polygonal(p)
            if q is not None and not q.is_empty:
                parts += list(getattr(q, "geoms", [q]))
    if not parts:
        return shapely.Polygon()
    return parts[0] if len(parts) == 1 else shapely.MultiPolygon(parts)


def ring_polygon(ring):
    """A lon/lat ring as a Polygon, or as a MultiPolygon split at the
    antimeridian when the ring crosses it (RFC 7946 section 3.1.9). A ring
    crosses when consecutive points jump by more than 180 degrees."""
    import shapely
    import shapely.affinity
    lon = ring[:, 0]
    if np.abs(np.diff(lon)).max() <= 180:
        return shapely.Polygon(ring)
    shifted = ring.copy()
    shifted[:, 0] = np.where(lon < 0, lon + 360, lon)
    p = shapely.Polygon(shifted)
    east = shapely.clip_by_rect(p, -180, -90, 180, 90)
    west = shapely.affinity.translate(shapely.clip_by_rect(p, 180, -90, 540, 90), xoff=-360)
    parts = [g for g in (east, west) if not g.is_empty]
    polys = []
    for g in parts:
        polys += list(g.geoms) if hasattr(g, "geoms") else [g]
    return shapely.MultiPolygon(polys) if len(polys) > 1 else polys[0]


def md5_multihash(etag: str) -> str | None:
    """file:checksum from a single-part S3 ETag (the MD5 of the bytes).

    A multipart ETag (with a dash) is not a digest of the file, so it gives
    no checksum. Multihash code 0xd5 (varint d5 01) is md5, 0x10 the
    16-byte length.
    """
    if etag and len(etag) == 32 and "-" not in etag:
        try:
            int(etag, 16)
        except ValueError:
            return None
        return "d50110" + etag.lower()
    return None


OUTLIER_FACTOR = 100   # times the dataset's median tile box area
OUTLIER_MIN_TILES = 10
OUTLIER_MARGIN = 0.25  # of the other tiles' extent, each side


def unwrapped_bounds(geoms):
    """lon/lat boxes for outlier tests: a footprint split at the
    antimeridian (a MultiPolygon whose box runs -180 to 180) is measured with
    its western parts shifted by 360 degrees, so an ordinary tile there keeps
    its ordinary size."""
    import numpy as np
    import shapely
    out = np.array(shapely.bounds(np.array(geoms, dtype=object)), dtype=float).reshape(-1, 4)
    for i, g in enumerate(geoms):
        if out[i, 0] <= -180 + 1e-9 and out[i, 2] >= 180 - 1e-9 and hasattr(g, "geoms"):
            parts = np.array([p.bounds for p in g.geoms], dtype=float)
            parts[parts[:, 2] <= 0, 0] += 360
            parts[parts[:, 2] <= 0, 2] += 360
            out[i] = [parts[:, 0].min(), parts[:, 1].min(), parts[:, 2].max(), parts[:, 3].max()]
    return out


def bounds_outliers(bounds):
    """Which tiles' lon/lat boxes are stretched by stray points: a box with
    more than OUTLIER_FACTOR times the dataset's median box area, that also
    reaches more than OUTLIER_MARGIN of the other tiles' extent beyond it,
    in a dataset of at least OUTLIER_MIN_TILES tiles. Large tiles inside the
    dataset's extent (place-wide model-point files) and evenly large tiles
    (the coarse 1990s strips) are never flagged."""
    import numpy as np
    b = np.asarray(bounds, dtype=float).reshape(-1, 4)
    none = np.zeros(len(b), dtype=bool)
    if len(b) < OUTLIER_MIN_TILES:
        return none
    area = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    med = float(np.median(area))
    big = area > OUTLIER_FACTOR * med if med > 0 else none
    if not big.any() or big.all():
        return none
    rest = b[~big]
    x0, y0, x1, y1 = rest[:, 0].min(), rest[:, 1].min(), rest[:, 2].max(), rest[:, 3].max()
    mx, my = OUTLIER_MARGIN * (x1 - x0), OUTLIER_MARGIN * (y1 - y0)
    beyond = (b[:, 0] < x0 - mx) | (b[:, 2] > x1 + mx) | (b[:, 1] < y0 - my) | (b[:, 3] > y1 + my)
    return big & beyond
