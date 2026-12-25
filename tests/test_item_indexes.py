#!/usr/bin/env python3
"""Every collection with items has an items.parquet, and every dataset item
has its tiles.parquet, with the row counts the JSON declares.

    python3 tests/test_item_indexes.py            # the build in publish_dir
    python3 tests/test_item_indexes.py --self-test

A collection's items are the items it links, directly or through its place
subcatalogs. Its `items` asset must be ./items.parquet with role
`collection-mirror`, the file must exist, and it must hold exactly one row
per item, with the same ids. A dataset item's `tiles` asset must exist and
hold `dav:tile_count` rows. The index collection, which has no items, is
exempt. --self-test builds a small tree with a missing items.parquet and
checks that the test fails on it.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from publish import load_config  # noqa: E402


def items_under(doc_path: Path) -> list[Path]:
    doc = json.loads(doc_path.read_text())
    out = []
    for link in doc.get("links", []):
        href = link["href"]
        if "://" in href:
            continue
        target = (doc_path.parent / href).resolve()
        if link["rel"] == "item":
            out.append(target)
        elif link["rel"] == "child" and target.name == "catalog.json":
            out += items_under(target)
    return out


def check_tree(base: Path) -> list[str]:
    errors = []
    collections = sorted(base.rglob("collection.json"))
    if not collections:
        return [f"no collections under {base}"]
    for c in collections:
        rel = c.relative_to(base)
        items = items_under(c)
        if not items:
            continue
        doc = json.loads(c.read_text())
        asset = doc.get("assets", {}).get("items")
        if not asset or asset.get("href") != "./items.parquet" or "collection-mirror" not in asset.get("roles", []):
            errors.append(f"{rel}: {len(items)} items but no ./items.parquet collection-mirror asset")
            continue
        f = c.parent / "items.parquet"
        if not f.exists():
            errors.append(f"{rel}: items.parquet is missing")
            continue
        ids = set(pq.read_table(f, columns=["id"]).column("id").to_pylist())
        want = {json.loads(i.read_text())["id"] for i in items}
        if ids != want:
            errors.append(f"{rel}: items.parquet ids differ from the linked items "
                          f"({len(ids - want)} extra, {len(want - ids)} missing)")
        if asset.get("table:row_count") not in (None, len(want)):
            errors.append(f"{rel}: table:row_count {asset['table:row_count']} but {len(want)} items")
        for i in items:
            item = json.loads(i.read_text())
            t = item["assets"].get("tiles")
            if not t:
                errors.append(f"{i.relative_to(base)}: no tiles asset")
                continue
            tf = (i.parent / t["href"]).resolve()
            if not tf.exists():
                errors.append(f"{i.relative_to(base)}: {t['href']} is missing")
                continue
            n = pq.ParquetFile(tf).metadata.num_rows
            if n != item["properties"]["dav:tile_count"] or n != t.get("table:row_count"):
                errors.append(f"{i.relative_to(base)}: tiles.parquet has {n} rows, the item says "
                              f"{item['properties']['dav:tile_count']}")
    return errors


def self_test() -> int:
    d = Path(tempfile.mkdtemp())
    try:
        (d / "y" / "dav-1").mkdir(parents=True)
        (d / "y" / "collection.json").write_text(json.dumps({
            "type": "Collection", "id": "y", "links": [{"rel": "item", "href": "./dav-1/dav-1.json"}],
            "assets": {"items": {"href": "./items.parquet", "roles": ["collection-mirror"]}}}))
        (d / "y" / "dav-1" / "dav-1.json").write_text(json.dumps({
            "id": "dav-1", "properties": {"dav:tile_count": 0}, "assets": {}}))
        errs = check_tree(d)
        ok = any("items.parquet is missing" in e for e in errs)
        print(("ok     " if ok else "error  ") + "a collection without its items.parquet fails")
        return 0 if ok else 1
    finally:
        shutil.rmtree(d)


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    if self_test():
        return 1
    base = ROOT / load_config()["publish_dir"]
    if not (base / "catalog.json").exists():
        print(f"error  no build at {base}; run the build first (README.md)")
        return 1
    errors = check_tree(base)
    for e in errors:
        print("error  " + e)
    n = len(list(base.rglob("collection.json")))
    print(f"{n} collections checked, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
