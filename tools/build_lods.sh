#!/usr/bin/env bash
# Build three levels of detail for every model in staging/parts.json.
#
# LOD0 is the full mesh. LOD1 keeps about 25 percent of the triangles and
# LOD2 about 5 percent. Each mesh object keeps at least MIN_TRIS triangles,
# so a low-poly part keeps its shape. Blender decimates them and gltf-transform shrinks the
# textures and applies Draco. The script writes two copies of each level:
#
#   staging/mesh/<id>_lod<n>.glb               uncompressed, read by converters
#   catalog/oktagon-3d/<id>/<id>_lod<n>.glb    Draco-compressed, published
#
# Run from the repository root:  bash tools/build_lods.sh
set -euo pipefail

MIN_TRIS=1000
GT="npx -y @gltf-transform/cli@4.5.1"
# npx reads stdin, which would swallow the rest of the parts list. Each call
# gets /dev/null instead.
gt() { $GT "$@" </dev/null >/dev/null; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p staging/mesh

# id <TAB> local GLB path
python3 -c '
import json
for p in json.load(open("staging/parts.json"))["parts"]:
    print(p["id"] + "\t" + p["glb_local"])
' | while IFS=$'\t' read -r id glb; do
  out="catalog/oktagon-3d/$id"
  mkdir -p "$out"
  raw="staging/mesh/${id}_lod0.glb"
  # Decode Draco once, and weld so the simplifier can collapse edges.
  gt copy "$glb" "$raw"
  gt weld "$raw" "$raw"
  # meshoptimizer stops at texture seams on these meshes, so Blender's
  # collapse decimation builds the coarse levels. See blender_decimate.py.
  # Lower levels also get smaller textures, since a viewer shows them far away.
  blender -b -P tools/blender_decimate.py -- "$raw" "staging/mesh/${id}_lod1.glb" 0.25 "$MIN_TRIS" </dev/null >/dev/null 2>&1
  gt resize "staging/mesh/${id}_lod1.glb" "staging/mesh/${id}_lod1.glb" --width 1024 --height 1024
  blender -b -P tools/blender_decimate.py -- "$raw" "staging/mesh/${id}_lod2.glb" 0.05 "$MIN_TRIS" </dev/null >/dev/null 2>&1
  gt resize "staging/mesh/${id}_lod2.glb" "staging/mesh/${id}_lod2.glb" --width 256 --height 256
  for n in 0 1 2; do
    gt draco "staging/mesh/${id}_lod${n}.glb" "$out/${id}_lod${n}.glb"
  done
  echo "$id done"
done
