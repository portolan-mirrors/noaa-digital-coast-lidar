#!/usr/bin/env python3
"""The data bbox a collection thumbnail frames (tools/thumbnails.sh).

    python3 tools/thumb_bbox.py index|<year>

Coastal lidar footprints are thin strips spread from Guam to the Virgin
Islands, so a whole-extent frame shows almost nothing at card size. This
frames where most of the collection's datasets are instead: the 10th to
90th percentile box of the dataset centres, grown to the full footprints of
the datasets whose centres fall inside it. The result goes through the
skill's frame.py, which makes it 3:2.
"""
from __future__ import annotations

import sys

import duckdb
import numpy as np

import site_config as cfg
from common import WORK


def main() -> int:
    label = sys.argv[1]
    where = "" if label == "index" else f"WHERE year = {int(label)}"
    rows = duckdb.connect().execute(
        f"""SELECT bbox.xmin, bbox.ymin, bbox.xmax, bbox.ymax
            FROM read_parquet('{WORK / "build" / "catalog" / "index" / "datasets.parquet"}') {where}"""
    ).fetchall()
    b = np.array(rows, dtype=float)
    cx, cy = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
    if len(b) >= cfg.THUMB_PERCENTILE_MIN:
        lo_x, hi_x = np.quantile(cx, [0.1, 0.9])
        lo_y, hi_y = np.quantile(cy, [0.1, 0.9])
        inside = (cx >= lo_x) & (cx <= hi_x) & (cy >= lo_y) & (cy <= hi_y)
        if inside.sum() >= 1:
            b = b[inside]
    print(f"{b[:, 0].min():.5f},{b[:, 1].min():.5f},{b[:, 2].max():.5f},{b[:, 3].max():.5f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
