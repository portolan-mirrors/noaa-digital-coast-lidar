"""Per-dataset metadata, merged from NOAA's own sources.

For each dataset that has .copc.laz files, in order of precedence:

1. The row of laz/index.html with the same ID (name, year, source agency,
   links to ISO and InPort metadata, DAV, KMZ extent, tile index, reports).
2. The ISO 19115-2 XML record (title, abstract, purpose, time period, use
   and access constraints, citation).
3. NOAA's STAC collection (laz/<geoid>/<id>/stac/collection.json), where one
   exists, for the classification classes.

Nothing is invented: a field that no source gives stays empty.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from html import unescape
from pathlib import Path

from common import HTTPS, PREFIX, WORK

META = WORK / "sources" / "meta"
G = "{http://www.isotc211.org/2005/gmd}"
GML = "{http://www.opengis.net/gml/3.2}"


def _txt(e) -> str | None:
    if e is None:
        return None
    s = re.sub(r"\s+", " ", "".join(e.itertext())).strip()
    return s or None


def _para(e) -> str | None:
    """Text with paragraph breaks kept (blank lines in the XML)."""
    if e is None:
        return None
    raw = "".join(e.itertext()).replace("\r", "")
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", raw)]
    s = "\n\n".join(p for p in paras if p)
    return s or None


_DYNAMIC = re.compile(
    r"^This data set was compiled dynamically\. It will be removed 10 days after \S+ from the NOAA system\.\s*"
)


def parse_iso(path: Path) -> dict:
    root = ET.parse(path).getroot()
    ident = root.find(G + "identificationInfo")
    ii = ident[0] if ident is not None and len(ident) else None
    out: dict = {}
    if ii is None:
        return out
    cit = ii.find(G + "citation/" + G + "CI_Citation")
    if cit is not None:
        out["title"] = _txt(cit.find(G + "title"))
    out["abstract"] = _para(ii.find(G + "abstract"))
    out["purpose"] = _para(ii.find(G + "purpose"))
    begins = [e.text for e in ii.iter(GML + "beginPosition") if e.text]
    ends = [e.text for e in ii.iter(GML + "endPosition") if e.text]
    instants = [e.text for e in ii.iter(GML + "timePosition") if e.text]
    out["time_begin"] = min(begins + instants) if begins or instants else None
    out["time_end"] = max(ends + instants) if ends or instants else None
    constraints = {}
    for e in root.iter(G + "otherConstraints"):
        t = _txt(e)
        if not t:
            continue
        t = _DYNAMIC.sub("", t)
        m = re.match(r"^(Cite As|Access Constraints|Use Constraints|Distribution Liability):\s*(.*)$", t, re.S)
        if m:
            constraints.setdefault(m.group(1), m.group(2).strip())
    out["constraints"] = constraints
    lim = [_txt(e) for e in root.iter(G + "useLimitation")]
    out["use_limitation"] = next((x for x in lim if x and len(x) > 40), None)
    return out


def _bucket_key(href: str) -> str | None:
    return href[len(HTTPS):] if href.startswith(HTTPS) else None


def _meta_file(key: str) -> Path:
    return META / key.replace("/", "__")


def _index_title(path: Path) -> str | None:
    if not path.exists():
        return None
    m = re.search(r"<title>(.*?)</title>", path.read_text(errors="replace"), re.S)
    return re.sub(r"\s+", " ", unescape(m.group(1))).strip() if m else None


def load(copc_datasets, root_files, stac_collections) -> dict:
    """{(geoid, id): record} for every dataset with COPC files.

    ``root_files`` maps (geoid, id) to the keys directly under the dataset
    prefix; ``stac_collections`` is the set of stac/collection.json keys.
    """
    table = json.loads((WORK / "sources" / "datasets.json").read_text())
    by_id: dict[str, list] = {}
    for r in table:
        by_id.setdefault(r["id"], []).append(r)
    out = {}
    for g, d in copc_datasets:
        rows = by_id.get(d, [])
        # One ID can have a row per geoid folder (2019 LA CPRA is listed for
        # geoid12b and geoid18). Take the row for this folder when there is one.
        row = next((r for r in rows if r["geoid"] == g), rows[0] if rows else None)
        rec = {"geoid": g, "id": d, "prefix": f"{PREFIX}{g}/{d}/", "in_table": row is not None}
        iso_key = None
        if row:
            rec.update(
                name=row["name"],
                year_label=row["year"],
                source=row["source"] or None,
                inport=next((x["href"] for x in row["metadata"] if "inport" in x["href"]), None),
                # One NOAA link ends in a second "#", not a valid IRI.
                dav=row["dav"][0]["href"].rstrip("#") if row["dav"] else None,
                kmz=[x["href"] for x in row["footprint"]],
                tile_index=[x["href"] for x in row["tile_index"]],
                reports=row["reports"],
                ept=bool(row["ept"]),
            )
            iso_key = next(
                (_bucket_key(x["href"]) for x in row["metadata"] if x["href"].endswith(".xml")), None
            )
        rest = root_files.get((g, d), [])
        if not iso_key or iso_key not in rest:
            cands = sorted(
                k for k in rest
                if "metadata" in k[len(rec["prefix"]):] and k.endswith(".xml")
                and "forHumans" not in k
                and "forHumans" not in k
            )
            iso_key = cands[0] if cands else None
        rec["iso_key"] = iso_key
        if iso_key and not _meta_file(iso_key).exists():
            raise SystemExit(f"{g}/{d}: ISO record {iso_key} is not cached; run tools/fetch_metadata.py")
        iso = parse_iso(_meta_file(iso_key)) if iso_key else {}
        rec["iso"] = iso
        if not rec.get("name"):
            rec["name"] = iso.get("title") or _index_title(_meta_file(rec["prefix"] + "index.html"))
        stac_key = rec["prefix"] + "stac/collection.json"
        rec["stac_key"] = stac_key if stac_key in stac_collections else None
        if rec["stac_key"] and _meta_file(stac_key).exists():
            stac = json.loads(_meta_file(stac_key).read_text())
            rec["stac_title"] = stac.get("title")
            rec["classes"] = stac.get("classification:classes")
            rec["stac_license"] = stac.get("license")
        # Files NOAA keeps beside the tiles, linked in place.
        rec["gpkg"] = sorted(k for k in rest if k.endswith(".gpkg"))
        rec["urllist"] = sorted(k for k in rest if k.rsplit("/", 1)[1].startswith("urllist") and k.endswith(".txt"))
        out[(g, d)] = rec
    return out
