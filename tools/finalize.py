"""Last build step: register the visual assets and write sizes and checksums.

- Adds to each collection that has footprints.pmtiles: the PMTiles as a
  `visual` asset (beside its `rel: pmtiles` link), one `style` asset per
  file in styles/ (the default one also `default`), and the thumbnail.
- Writes `file:size` and `file:checksum` (sha256 multihash) on every asset
  whose href is relative, from the bytes in the tree. Assets in NOAA's
  bucket keep the values the build gave them.

Run after tools/build_catalog.py, tools/build_visuals.py and the
thumbnails. Rerunning it changes nothing.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import site_config as cfg
from common import WORK

OUT = WORK / "build" / "catalog"
STYLES = WORK / "build" / "visuals" / "styles.json"


def thumb_frame_text(doc) -> str:
    """What the thumbnail frame shows, by the rule tools/thumb_bbox.py applies."""
    a = doc["assets"]
    n = (a.get("items") or a.get("datasets") or {}).get("table:row_count") or 0
    if n >= cfg.THUMB_PERCENTILE_MIN:
        return ("framed to where most of the collection's datasets lie (the 10th to 90th percentile "
                "of dataset centres); outlying datasets, such as those in Alaska or the Pacific "
                "islands, may fall outside the image.")
    return "framed to every dataset in the collection."


def sha256_multihash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "1220" + h.hexdigest()


def register_visuals(path: Path, doc: dict, styles: dict) -> None:
    cdir = path.parent
    if not (cdir / "footprints.pmtiles").exists():
        return
    label = "index" if cdir.name == "index" else cdir.name
    assets = doc["assets"]
    assets["footprints"] = {
        "href": "./footprints.pmtiles", "type": cfg.PMTILES_TYPE, "roles": ["visual"],
        "title": "Dataset and tile footprints (PMTiles)",
        "description": "Vector tiles with three layers: `datasets`, the dataset footprints (zoom 0 to 14); "
                       "`tiles`, the COPC tile footprints (zoom 9 to 14); and `dataset_centres`, one point "
                       "per dataset (zoom 0 to 7), so small datasets stay visible at low zoom.",
    }
    for st in styles.get(label, {}).get("styles", []):
        assets[f"style-{st['id']}"] = {
            "href": f"./styles/{st['id']}.json", "type": cfg.STYLE_TYPE,
            "roles": ["style", "default"] if st["default"] else ["style"],
            "title": st["title"], "description": st["description"],
        }
    if (cdir / "thumbnail.png").exists():
        default = next((s for s in styles.get(label, {}).get("styles", []) if s["default"]), None)
        assets["thumbnail"] = {
            "href": "./thumbnail.png", "type": "image/png", "roles": ["thumbnail"],
            "title": "Footprint map",
            "description": f"The default style ({default['title'].lower() if default else 'footprints'}) "
                           "over a basemap, " + thumb_frame_text(doc),
        }


def main():
    styles = json.loads(STYLES.read_text()) if STYLES.exists() else {}
    n = 0
    for path in sorted(OUT.rglob("*.json")):
        if "styles" in path.parts:
            continue
        doc = json.loads(path.read_text())
        if doc.get("type") not in ("Collection", "Feature"):
            continue
        if doc["type"] == "Collection":
            register_visuals(path, doc, styles)
        for key, a in doc.get("assets", {}).items():
            href = a["href"]
            if "://" in href:
                continue
            f = (path.parent / href).resolve()
            if not f.exists():
                sys.exit(f"{path}: asset {key} points at missing {href}")
            a["file:size"] = f.stat().st_size
            a["file:checksum"] = sha256_multihash(f)
        if doc["type"] == "Collection" and "file" not in json.dumps(doc.get("stac_extensions")):
            doc.setdefault("stac_extensions", []).append(cfg.FILE_EXT)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        n += 1
    print(f"finalized {n} documents", file=sys.stderr)


if __name__ == "__main__":
    main()
