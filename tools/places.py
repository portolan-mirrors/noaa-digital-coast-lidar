"""Which state or territory a dataset covers.

Each dataset footprint is intersected with the Natural Earth 1:10m admin-1
divisions (public domain). A division of the United States is named by its
state name, any other by its country or territory (`admin`), so Puerto Rico,
Guam and the US Virgin Islands keep their own names. The zip is pinned by
sha256 and read from this mirror's bucket copy first (vendor/, outside the
catalog), then from noaa-eri's copy, then from Natural Earth.
"""
from __future__ import annotations

import hashlib
import sys
import time
import urllib.request

import duckdb
import shapely

from common import WORK

NE_SHA256 = "efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05"
NE_NAME = "ne_10m_admin_1_states_provinces.zip"
NE_URLS = [
    f"https://data.source.coop/portolan-mirrors/noaa-digital-coast-lidar/vendor/{NE_NAME[:-4]}-{NE_SHA256[:8]}.zip",
    f"https://data.source.coop/portolan-mirrors/noaa-eri/vendor/{NE_NAME[:-4]}-{NE_SHA256[:8]}.zip",
    f"https://naciscdn.org/naturalearth/10m/cultural/{NE_NAME}",
]
NE_ZIP = WORK / "sources" / "ne" / NE_NAME


def ne_zip():
    if NE_ZIP.exists() and hashlib.sha256(NE_ZIP.read_bytes()).hexdigest() == NE_SHA256:
        return NE_ZIP
    NE_ZIP.parent.mkdir(parents=True, exist_ok=True)
    part = NE_ZIP.with_suffix(".part")
    problems = []
    for url in NE_URLS:
        for attempt in range(3):
            try:
                with urllib.request.urlopen(url, timeout=300) as r:
                    part.write_bytes(r.read())
            except OSError as e:
                problems.append(f"{url}: {e!r}")
                time.sleep(5 * (attempt + 1))
                continue
            if hashlib.sha256(part.read_bytes()).hexdigest() == NE_SHA256:
                part.replace(NE_ZIP)
                return NE_ZIP
            problems.append(f"{url}: wrong sha256")
    sys.exit("no source gave the pinned Natural Earth zip:\n  " + "\n  ".join(problems))


class Places:
    def __init__(self):
        con = duckdb.connect()
        con.sql("INSTALL spatial; LOAD spatial;")
        rows = con.execute(
            f"""SELECT name, admin, ST_AsWKB(geom)
                FROM ST_Read('/vsizip/{ne_zip()}/{NE_NAME[:-4]}.shp')"""
        ).fetchall()
        self.names = [n if a == "United States of America" else a for n, a, _ in rows]
        self.geoms = shapely.from_wkb([bytes(w) for _, _, w in rows])
        self.tree = shapely.STRtree(self.geoms)

    def of(self, footprint) -> tuple[str, list[str], bool]:
        """(group name, divisions overlapped largest first, overlaps any)."""
        idx = self.tree.query(footprint, predicate="intersects")
        areas: dict[str, float] = {}
        for i in idx:
            a = shapely.area(shapely.intersection(self.geoms[i], footprint))
            if a > 0:
                areas[self.names[i]] = areas.get(self.names[i], 0.0) + a
        if areas:
            ranked = sorted(areas, key=lambda k: -areas[k])
            return ranked[0], ranked, True
        i = self.tree.query_nearest(footprint)[0]
        return self.names[i], [], False
