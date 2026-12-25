"""Read and check the header of a COPC file from its first bytes.

A COPC file is a LAS 1.4 file with point data record format 6, 7 or 8 whose
first variable length record (VLR), at byte 375, is the COPC info record
(user id ``copc``, record id 1, 160 bytes). See the COPC 1.0 specification,
https://copc.io/copc-specification-1.0.pdf. This module parses the LAS 1.4
public header block, the COPC info VLR and the WKT coordinate system VLR
(user id ``LASF_Projection``, record id 2112) from a byte prefix, so the
mirror can check every linked file with one or two range requests and no
point decoding.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

HEADER_SIZE = 375
VLR_HEADER = 54
COPC_INFO_LEN = 160
# The first read. The header, the COPC info VLR and the WKT VLR fit in it
# for every file sampled; read_header asks for more when they do not.
FIRST_READ = 4096


class NotCopc(ValueError):
    """The bytes are not a COPC 1.0 file."""


@dataclass
class CopcHeader:
    version: str
    point_format: int
    point_record_length: int
    point_count: int
    scale: tuple[float, float, float]
    offset: tuple[float, float, float]
    minimum: tuple[float, float, float]
    maximum: tuple[float, float, float]
    global_encoding: int
    creation_year: int
    creation_doy: int
    offset_to_points: int
    vlr_count: int
    evlr_start: int
    evlr_count: int
    spacing: float
    gpstime_min: float
    gpstime_max: float
    system_id: str
    software: str
    wkt: str | None = None
    vlrs: list[tuple[str, int, int]] = field(default_factory=list)

    @property
    def adjusted_gps_time(self) -> bool:
        """Global encoding bit 0: GPS time is adjusted standard GPS time."""
        return bool(self.global_encoding & 1)


def _cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("ascii", "replace").strip()


def parse(prefix: bytes) -> tuple[CopcHeader | None, int]:
    """Parse a byte prefix of a COPC file.

    Returns ``(header, 0)`` when the prefix held everything, or
    ``(None, n)`` when the VLRs end past the prefix and ``n`` bytes are
    needed. Raises NotCopc when the bytes are not COPC 1.0.
    """
    if len(prefix) < HEADER_SIZE + VLR_HEADER + COPC_INFO_LEN:
        raise NotCopc(f"short read: {len(prefix)} bytes")
    if prefix[:4] != b"LASF":
        raise NotCopc("no LASF signature")
    major, minor = prefix[24], prefix[25]
    if (major, minor) != (1, 4):
        raise NotCopc(f"LAS {major}.{minor}, COPC needs LAS 1.4")
    (header_size,) = struct.unpack_from("<H", prefix, 94)
    if header_size != HEADER_SIZE:
        raise NotCopc(f"header size {header_size}, COPC needs 375")
    offset_to_points, vlr_count = struct.unpack_from("<II", prefix, 96)
    fmt_raw, rec_len = struct.unpack_from("<BH", prefix, 104)
    point_format = fmt_raw & 0x3F
    if point_format not in (6, 7, 8):
        raise NotCopc(f"point data record format {point_format}, COPC needs 6, 7 or 8")
    scale = struct.unpack_from("<3d", prefix, 131)
    offset = struct.unpack_from("<3d", prefix, 155)
    maxx, minx, maxy, miny, maxz, minz = struct.unpack_from("<6d", prefix, 179)
    evlr_start, evlr_count = struct.unpack_from("<QI", prefix, 235)
    (point_count,) = struct.unpack_from("<Q", prefix, 247)
    (global_encoding,) = struct.unpack_from("<H", prefix, 6)
    doy, year = struct.unpack_from("<HH", prefix, 90)

    user_id = _cstr(prefix[377:393])
    (record_id,) = struct.unpack_from("<H", prefix, 393)
    (rec_after,) = struct.unpack_from("<H", prefix, 395)
    if user_id != "copc" or record_id != 1 or rec_after != COPC_INFO_LEN:
        raise NotCopc(
            f"first VLR is {user_id!r}/{record_id} ({rec_after} bytes), not the COPC info VLR"
        )
    info = struct.unpack_from("<5dQQdd", prefix, HEADER_SIZE + VLR_HEADER)
    spacing, gps_min, gps_max = info[4], info[7], info[8]

    if offset_to_points > len(prefix):
        return None, offset_to_points

    wkt = None
    vlrs = []
    pos = HEADER_SIZE
    for _ in range(vlr_count):
        if pos + VLR_HEADER > len(prefix):
            raise NotCopc("VLRs run past the offset to point data")
        uid = _cstr(prefix[pos + 2:pos + 18])
        (rid,) = struct.unpack_from("<H", prefix, pos + 18)
        (length,) = struct.unpack_from("<H", prefix, pos + 20)
        vlrs.append((uid, rid, length))
        body = prefix[pos + VLR_HEADER:pos + VLR_HEADER + length]
        if uid == "LASF_Projection" and rid == 2112:
            wkt = body.split(b"\0", 1)[0].decode("utf-8", "replace").strip() or None
        pos += VLR_HEADER + length

    return CopcHeader(
        version=f"{major}.{minor}",
        point_format=point_format,
        point_record_length=rec_len,
        point_count=point_count,
        scale=scale,
        offset=offset,
        minimum=(minx, miny, minz),
        maximum=(maxx, maxy, maxz),
        global_encoding=global_encoding,
        creation_year=year,
        creation_doy=doy,
        offset_to_points=offset_to_points,
        vlr_count=vlr_count,
        evlr_start=evlr_start,
        evlr_count=evlr_count,
        spacing=spacing,
        gpstime_min=gps_min,
        gpstime_max=gps_max,
        system_id=_cstr(prefix[26:58]),
        software=_cstr(prefix[58:90]),
        wkt=wkt,
        vlrs=vlrs,
    ), 0


def parse_evlrs(raw: bytes) -> str | None:
    """The WKT from an EVLR block (60-byte EVLR headers), if one holds it."""
    pos = 0
    while pos + 60 <= len(raw):
        uid = _cstr(raw[pos + 2:pos + 18])
        (rid,) = struct.unpack_from("<H", raw, pos + 18)
        (length,) = struct.unpack_from("<Q", raw, pos + 20)
        body = raw[pos + 60:pos + 60 + length]
        if uid == "LASF_Projection" and rid == 2112:
            return body.split(b"\0", 1)[0].decode("utf-8", "replace").strip() or None
        pos += 60 + length
    return None


def read_header(get_range, size: int) -> CopcHeader:
    """Read a header with ``get_range(start, end_inclusive) -> bytes``."""
    prefix = get_range(0, min(FIRST_READ, size) - 1)
    header, need = parse(prefix)
    if header is None:
        prefix = get_range(0, need - 1)
        header, need = parse(prefix)
        if header is None:  # pragma: no cover - parse cannot ask twice
            raise NotCopc("VLRs could not be read")
    if header.wkt is None and header.evlr_count and 0 < header.evlr_start < size:
        header.wkt = parse_evlrs(get_range(header.evlr_start, size - 1))
    return header
