"""Fetch the per-dataset metadata the catalog is built from.

Sources, all in the upstream bucket and read anonymously:

- laz/index.html, NOAA's table of every lidar dataset: year, name, source
  agency, ISO metadata and InPort links, geoid folder, Data Access Viewer
  (DAV) link, KMZ extent, tile index, reports and the dataset ID.
- laz/<geoid>/<id>/<metadata>.xml, the ISO 19115-2 record the table links
  ("ISO Metadata"), for the abstract, citation, constraints and dates.
- laz/<geoid>/<id>/stac/collection.json, NOAA's STAC collection, where one
  exists (751 datasets on 2026-12-25), for the description, temporal extent
  and classification classes.

Writes work/sources/datasets.json (the parsed table) and caches the XML and
STAC files under work/sources/meta/, keyed on the listing ETag so a rerun
downloads only what changed.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import json
import re
import sys
from urllib.parse import unquote

import duckdb
import urllib3

from common import HTTPS, PREFIX, WORK, WORKERS

META = WORK / "sources" / "meta"
_http = urllib3.PoolManager(
    maxsize=WORKERS * 2,
    retries=urllib3.Retry(total=8, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504)),
)


def get(key: str) -> bytes:
    r = _http.request("GET", HTTPS + key)
    if r.status != 200:
        raise IOError(f"HTTP {r.status} for {key}")
    return r.data


def _text(cell: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()


def _links(cell: str) -> list[dict]:
    return [
        {"href": html.unescape(h), "title": _text(t)}
        for h, t in re.findall(r'<a href="([^"]+)"[^>]*>(.*?)</a>', cell, re.S)
    ]


def parse_index(raw: str) -> list[dict]:
    """Rows of the first table of laz/index.html (point cloud datasets)."""
    table = re.findall(r"<table.*?</table>", raw, re.S)[0]
    header = [_text(h) for h in re.findall(r"<th>(.*?)</th>", table, re.S)]
    expected = ["Year", "Dataset Name", "Source", "Metadata", "Geoid", "https", "DAV", "EPT",
                "Potree", "STAC", "footprint", "Tile Index", "Reports", "ID #"]
    if header != expected:
        raise SystemExit(f"laz/index.html columns changed: {header}")
    out = []
    for row in re.findall(r"<tr>(<td>.*?)</tr>", table, re.S):
        c = re.findall(r"<td>(.*?)</td>", row, re.S)
        if len(c) != len(expected):
            raise SystemExit(f"laz/index.html row with {len(c)} cells: {row[:200]}")
        out.append(
            {
                "year": _text(c[0]),
                "name": re.sub(r"\s+", " ", _text(c[1])),
                "source": _text(c[2]),
                "metadata": _links(c[3]),
                "geoid": _text(c[4]),
                "bulk": _links(c[5]),
                "dav": _links(c[6]),
                "ept": _links(c[7]),
                "footprint": _links(c[10]),
                "tile_index": _links(c[11]),
                "reports": _links(c[12]),
                "id": _text(c[13]),
            }
        )
    return out


def bucket_key(href: str) -> str | None:
    if href.startswith(HTTPS):
        return unquote(href[len(HTTPS):])
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listing", default=str(WORK / "sources" / "listing.parquet"))
    args = ap.parse_args()

    META.mkdir(parents=True, exist_ok=True)
    raw = get(PREFIX + "index.html").decode("utf-8")
    (WORK / "sources" / "laz_index.html").write_text(raw)
    rows = parse_index(raw)
    (WORK / "sources" / "datasets.json").write_text(json.dumps(rows, indent=1))

    con = duckdb.connect()
    etags = dict(
        con.execute(
            f"""SELECT key, etag FROM read_parquet('{args.listing}')
                WHERE key LIKE '%/stac/collection.json' OR key LIKE '%.xml'
                   OR regexp_matches(key, '^laz/[^/]+/[^/]+/index\\.html$')"""
        ).fetchall()
    )
    copc_datasets = [
        tuple(x)
        for x in con.execute(
            f"""SELECT DISTINCT split_part(key,'/',2), split_part(key,'/',3)
                FROM read_parquet('{args.listing}') WHERE key LIKE '%.copc.laz'"""
        ).fetchall()
    ]
    root_xml = {}
    for (k,) in con.execute(
        f"""SELECT key FROM read_parquet('{args.listing}')
            WHERE regexp_matches(key, '^laz/[^/]+/[^/]+/[^/]*metadata[^/]*\\.xml$')
              AND key NOT LIKE '%forHumans%'"""
    ).fetchall():
        root_xml.setdefault(tuple(k.split("/")[1:3]), []).append(k)
    by_id = {}
    for r in rows:
        by_id.setdefault(r["id"], []).append(r)
    wanted = []
    for g, d in copc_datasets:
        wanted.append(f"{PREFIX}{g}/{d}/stac/collection.json")
        # metadata.load() falls back to these when the table row names no
        # XML in the dataset's own folder; fetch them for every dataset.
        wanted += root_xml.get((g, d), [])
        if d not in by_id:
            wanted.append(f"{PREFIX}{g}/{d}/index.html")
    for r in rows:
        for link in r["metadata"]:
            k = bucket_key(link["href"])
            if k and k.endswith(".xml"):
                wanted.append(k)
    todo = []
    for k in sorted(set(wanted)):
        if k not in etags:
            continue  # absent upstream; datasets without STAC are expected
        dest = META / k.replace("/", "__")
        tag = dest.with_suffix(dest.suffix + ".etag")
        if dest.exists() and tag.exists() and tag.read_text() == etags[k]:
            continue
        todo.append((k, dest, tag))

    def fetch(t):
        k, dest, tag = t
        dest.write_bytes(get(k))
        tag.write_text(etags[k])

    with cf.ThreadPoolExecutor(WORKERS) as ex:
        list(ex.map(fetch, todo))
    print(f"{len(rows)} table rows; fetched {len(todo)} metadata files", file=sys.stderr)


if __name__ == "__main__":
    main()
