#!/usr/bin/env bash
# Render a PNG thumbnail for the 3D collection and for each model item.
# The renders use the LOD1 mesh, which looks the same as LOD0 at this size.
#
# Run from the repository root after tools/build_lods.sh:
#   bash tools/build_thumbnails.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

render() { blender -b -P tools/blender_thumbnail.py -- "$1" "$2" "$3" </dev/null >/dev/null 2>&1; }

render staging/mesh/octagon_lod1.glb catalog/oktagon-3d/thumbnail.png 512
python3 -c '
import json
for p in json.load(open("staging/parts.json"))["parts"]:
    print(p["id"])
' | while read -r id; do
  render "staging/mesh/${id}_lod1.glb" "catalog/oktagon-3d/${id}/thumbnail.png" 256
  echo "$id"
done
