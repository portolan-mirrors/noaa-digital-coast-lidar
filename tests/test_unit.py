#!/usr/bin/env python3
"""Offline checks of the build's parsers and helpers.

- tools/copc_header.py reads a synthetic COPC 1.0 header and refuses a
  plain LAS 1.4 file and a LAS 1.2 file.
- tools/tiles.py maps adjusted GPS time to UTC, writes MD5 multihashes only
  for single-part ETags, and lists the PDRF 6, 7 and 8 dimensions.
- tools/geoparquet.py's Hilbert order visits neighbouring cells in turn.
- tools/sync.py's digests move when a key, ETag or size moves, and its diff
  names added, changed and removed folders.
- tools/docs.py makes upstream text inert and writes claim checks that
  refuse text that could close the comment.

Run: python3 tests/test_unit.py
"""
from __future__ import annotations

import struct
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok     " if ok else "error  ") + what)
    if not ok:
        FAILS.append(what)


# --- COPC header ---------------------------------------------------------

def synthetic(version=(1, 4), first_vlr=b"copc", fmt=6, wkt=b'COMPD_CS["test"]') -> bytes:
    """A LAS header, the COPC info VLR and a WKT VLR, as a COPC writer lays
    them out (offsets from the LAS 1.4 specification, table 3)."""
    h = bytearray(375)
    h[0:4] = b"LASF"
    struct.pack_into("<H", h, 6, 0x11)                  # global encoding: adjusted GPS time, WKT
    h[24], h[25] = version
    h[26:26 + 4] = b"TEST"
    struct.pack_into("<HH", h, 90, 245, 2021)           # creation day of year, year
    struct.pack_into("<H", h, 94, 375)
    copc_vlr = 54 + 160
    wkt_vlr = 54 + len(wkt)
    struct.pack_into("<II", h, 96, 375 + copc_vlr + wkt_vlr, 2)
    struct.pack_into("<BH", h, 104, fmt | 0xC0, 30)     # bits 6 and 7 set, as LAZ writers do
    struct.pack_into("<3d", h, 131, 0.01, 0.01, 0.01)
    struct.pack_into("<3d", h, 155, 0.0, 0.0, 0.0)
    struct.pack_into("<6d", h, 179, 551000.0, 550500.0, 2582000.0, 2581500.0, 2.4, -36.2)
    struct.pack_into("<QI", h, 235, 0, 0)
    struct.pack_into("<Q", h, 247, 4904874)

    def vlr(uid: bytes, rid: int, body: bytes) -> bytes:
        head = bytearray(54)
        head[2:2 + len(uid)] = uid
        struct.pack_into("<HH", head, 18, rid, len(body))
        return bytes(head) + body

    info = struct.pack("<5dQQdd", 550750.0, 2581750.0, 0.0, 250.0, 3.9, 1000, 400, 3.0e8, 3.1e8)
    info += bytes(160 - len(info))
    return bytes(h) + vlr(first_vlr, 1, info) + vlr(b"LASF_Projection", 2112, wkt)


import copc_header as C  # noqa: E402

hdr, need = C.parse(synthetic())
check(need == 0 and hdr is not None, "a COPC header parses from its prefix")
check(hdr.point_format == 6 and hdr.point_count == 4904874, "point format and count")
check(hdr.minimum == (550500.0, 2581500.0, -36.2) and hdr.maximum == (551000.0, 2582000.0, 2.4),
      "bounds come from the max/min pairs in header order")
check(hdr.spacing == 3.9 and hdr.gpstime_min == 3.0e8, "spacing and GPS range from the COPC info VLR")
check(hdr.adjusted_gps_time, "global encoding bit 0 reads as adjusted GPS time")
check(hdr.wkt == 'COMPD_CS["test"]', "the WKT VLR is read")
check([v[0] for v in hdr.vlrs] == ["copc", "LASF_Projection"], "the VLR list is kept")
for bad, why in ((synthetic(first_vlr=b"LASF_Spec"), "a LAS 1.4 file without the COPC VLR"),
                 (synthetic(version=(1, 2)), "a LAS 1.2 file"),
                 (synthetic(fmt=3), "point format 3"),
                 (b"PK\x03\x04" + bytes(800), "a file that is not LAS")):
    try:
        C.parse(bad)
        check(False, f"{why} is refused")
    except C.NotCopc:
        check(True, f"{why} is refused")
short = synthetic()[:600]
try:
    h2, n2 = C.parse(short)
    check(h2 is None and n2 > 600, "a prefix that ends before the points asks for more bytes")
except C.NotCopc:
    check(False, "a prefix that ends before the points asks for more bytes")

# --- tiles helpers -------------------------------------------------------

import tiles as T  # noqa: E402

# Adjusted standard GPS time 0 is 1980-01-06 + 1e9 s, less 18 leap seconds
# in 2011 (the leap-second table).
utc = T.gps_to_utc(0.0)
check(abs((utc - datetime(2011, 9, 14, 1, 46, 25, tzinfo=timezone.utc)).total_seconds()) < 1,
      f"adjusted GPS time 0 is 2011-09-14T01:46:25Z (got {utc.isoformat()})")
check(T.md5_multihash("0123456789abcdef0123456789abcdef") == "d50110" + "0123456789abcdef0123456789abcdef",
      "a single-part ETag becomes an MD5 multihash")
check(T.md5_multihash("f85889cee99953f330e9895ddcc9c1c1-4") is None, "a multipart ETag gives no checksum")
names = [d["name"] for d in T.pc_schemas(6)]
check("X" in names and "GpsTime" in names and "Red" not in names, "PDRF 6 has no colour")
check("Red" in [d["name"] for d in T.pc_schemas(7)], "PDRF 7 adds RGB")
check("Infrared" in [d["name"] for d in T.pc_schemas(8)], "PDRF 8 adds near-infrared")

# --- Hilbert order -------------------------------------------------------

import numpy as np  # noqa: E402

import geoparquet as G  # noqa: E402

n = 16
xs, ys = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5)
order = G.hilbert_order(xs.ravel(), ys.ravel(), (0, 0, n, n), bits=4)
pts = np.stack([xs.ravel()[order], ys.ravel()[order]], axis=1)
steps = np.abs(np.diff(pts, axis=0)).sum(axis=1)
check(len(set(order.tolist())) == n * n, "the Hilbert order is a permutation")
check(bool(np.all(steps == 1)), "each step of the Hilbert order moves to a neighbouring cell")

# --- sync digests --------------------------------------------------------

import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

import sync as S  # noqa: E402


def listing(rows) -> Path:
    d = Path(tempfile.mkdtemp())
    p = d / "listing.parquet"
    pq.write_table(pa.table({"key": [r[0] for r in rows], "size": [r[2] for r in rows],
                             "etag": [r[1] for r in rows]}), p)
    return p


base = [("laz/index.html", "a", 1), ("laz/geoid18/1/x.copc.laz", "e1", 10), ("laz/geoid18/2/y.copc.laz", "e2", 20)]
d0 = S.digests(listing(base))
check(set(d0) == {"_root", "geoid18/1", "geoid18/2"}, "one digest per dataset folder plus the root files")
d1 = S.digests(listing([base[0], ("laz/geoid18/1/x.copc.laz", "e1b", 10), base[2],
                        ("laz/egm08/3/z.copc.laz", "e3", 5)]))
diff = S.diff(d0, d1)
check(diff == {"added": ["egm08/3"], "removed": [], "changed": ["geoid18/1"]},
      f"a replaced tile changes its folder and a new folder is added ({diff})")
check(S.diff(d0, S.digests(listing(base[:2]))) == {"added": [], "removed": ["geoid18/2"], "changed": []},
      "a folder that went away is reported removed")

# --- docs helpers --------------------------------------------------------

import docs as D  # noqa: E402

check(D.md("a [link](x) | `code`") == "a \\[link\\](x) \\| \\`code\\`", "upstream text is made inert")
try:
    D.lit("x -- y")
    check(False, "a value that could close the claim-check comment is refused")
except SystemExit:
    check(True, "a value that could close the claim-check comment is refused")
cc = D.claim_check("t", {"k": "k"}, {"n": "count(*)"}, [("a", 1)])
check(cc.startswith("<!-- claim check:") and cc.endswith("-->"), "a claim check is one HTML comment")

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    raise SystemExit(1)
print("all unit checks passed")
