"""Small GeoParquet helpers: Hilbert order, bbox covering, writing.

GeoParquet 1.1 with a `bbox` covering column and WKB geometry in OGC:CRS84.
Rows are written in Hilbert order of their bbox centres, with row groups of
at most `row_group` rows, so a reader skips row groups by their bbox
statistics.
"""
from __future__ import annotations

import json

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

BBOX_TYPE = pa.struct(
    [("xmin", pa.float64()), ("ymin", pa.float64()), ("xmax", pa.float64()), ("ymax", pa.float64())]
)


def hilbert_order(cx, cy, extent=None, bits: int = 16) -> np.ndarray:
    """Argsort of points along a Hilbert curve over their extent."""
    cx = np.asarray(cx, dtype=float)
    cy = np.asarray(cy, dtype=float)
    if len(cx) == 0:
        return np.zeros(0, dtype=np.int64)
    x0, y0, x1, y1 = extent or (cx.min(), cy.min(), cx.max(), cy.max())
    n = (1 << bits) - 1
    # 2**bits cells per axis; the maximum falls in the last cell.
    xi = np.clip(np.floor((cx - x0) / max(x1 - x0, 1e-12) * (n + 1)).astype(np.int64), 0, n)
    yi = np.clip(np.floor((cy - y0) / max(y1 - y0, 1e-12) * (n + 1)).astype(np.int64), 0, n)
    d = np.zeros(len(cx), dtype=np.int64)
    s = 1 << (bits - 1)
    while s > 0:
        rx = ((xi & s) > 0).astype(np.int64)
        ry = ((yi & s) > 0).astype(np.int64)
        d += s * s * ((3 * rx) ^ ry)
        # rotate
        flip = ry == 0
        swap_x = flip & (rx == 1)
        xi = np.where(swap_x, n - xi, xi)
        yi = np.where(swap_x, n - yi, yi)
        xi, yi = np.where(flip, yi, xi), np.where(flip, xi, yi)
        s >>= 1
    return np.argsort(d, kind="stable")


def bbox_array(xmin, ymin, xmax, ymax) -> pa.StructArray:
    return pa.StructArray.from_arrays(
        [pa.array(np.asarray(v, dtype=float)) for v in (xmin, ymin, xmax, ymax)],
        fields=list(BBOX_TYPE),
    )


def geo_metadata(geometry_types, bbox, extra: dict | None = None) -> bytes:
    meta = {
        "version": "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": sorted(geometry_types),
                "bbox": [float(b) for b in bbox],
                "covering": {
                    "bbox": {
                        "xmin": ["bbox", "xmin"],
                        "ymin": ["bbox", "ymin"],
                        "xmax": ["bbox", "xmax"],
                        "ymax": ["bbox", "ymax"],
                    }
                },
            }
        },
    }
    if extra:
        meta.update(extra)
    return json.dumps(meta).encode()


def write(table: pa.Table, path, geometry_types, row_group: int = 10_000, extra_meta=None) -> None:
    """Write a table that already holds `geometry` (WKB) and `bbox` columns."""
    b = table.column("bbox").combine_chunks()
    bbox = [
        float(np.nanmin(b.field("xmin").to_numpy())),
        float(np.nanmin(b.field("ymin").to_numpy())),
        float(np.nanmax(b.field("xmax").to_numpy())),
        float(np.nanmax(b.field("ymax").to_numpy())),
    ] if len(table) else [0.0, 0.0, 0.0, 0.0]
    md = dict(table.schema.metadata or {})
    md[b"geo"] = geo_metadata(geometry_types, bbox)
    if extra_meta:
        md.update(extra_meta)
    table = table.replace_schema_metadata(md)
    tmp = str(path) + ".tmp"
    pq.write_table(
        table, tmp, compression="zstd", compression_level=9, row_group_size=row_group,
        write_statistics=True,
    )
    import os

    os.replace(tmp, path)
