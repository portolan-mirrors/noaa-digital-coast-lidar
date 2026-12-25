#!/usr/bin/env bash
# Render each collection's thumbnail with the portolan-thumbnails skill and
# copy it to catalog/<path>/thumbnail.png, which git tracks.
#
#   tools/thumbnails.sh [collection-dir ...]
#
# Run after tools/build_catalog.py, tools/build_visuals.py and
# tools/finalize.py: the render reads each collection's default style and
# footprints.pmtiles in work/build/catalog/. Needs chiitiler on $PORT
# (default 13641) and the skill at $SKILL. FRAME_<label> overrides the frame
# of one collection (label: index or the year). Every image must still be
# looked at (the skill's Gate 2) before it is committed. Run
# tools/build_catalog.py and tools/finalize.py again after, so the
# thumbnails are registered with their checksums.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORKDIR="${NDCL_WORK:-$ROOT/work}"
SKILL="${SKILL:-$HOME/.claude/plugins/cache/portolan-skills/portolan/0.6.0/skills/portolan-thumbnails}"
export PORT="${PORT:-13641}"
export WORK="${THUMB_WORK:-$WORKDIR/build/thumbs}"
OUT="$WORKDIR/build/catalog"
PY="${PY:-python3}"

if [ "$#" -gt 0 ]; then dirs=("$@"); else
  mapfile -t dirs < <(find "$OUT" -name footprints.pmtiles -printf '%h\n' | sort)
fi
for dir in "${dirs[@]}"; do
  rel="${dir#"$OUT"/}"
  label=$(basename "$dir")
  # The thumbnail asset must exist for read_collection.py to name the output.
  $PY - "$dir" <<'PY'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1]) / "collection.json"
d = json.loads(p.read_text())
d["assets"].setdefault("thumbnail", {"href": "./thumbnail.png", "type": "image/png", "roles": ["thumbnail"]})
p.write_text(json.dumps(d, indent=2) + "\n")
PY
  override="FRAME_${label}"
  if [ -n "${!override:-}" ]; then
    frame="${!override}"
  else
    # Where most of the datasets are (tools/thumb_bbox.py), made 3:2.
    bbox=$(NDCL_WORK="$WORKDIR" $PY "$ROOT/tools/thumb_bbox.py" "$label")
    frame=$($PY "$SKILL/scripts/frame.py" --bbox "$bbox" --size 1024 --max-context 99 | $PY -c "import json,sys; print(json.load(sys.stdin)['bbox'])")
  fi
  echo "$rel frame $frame"
  bash "$SKILL/scripts/render_one.sh" "$dir" "$frame" png 1024
  mkdir -p "$ROOT/catalog/$rel"
  cp "$dir/thumbnail.png" "$ROOT/catalog/$rel/thumbnail.png"
done
