#!/usr/bin/env bash
# Run every build step after tools/fetch_idovir.py, in order.
# Each step reads the output of the step before it.
#
# Run from the repository root:  bash tools/build_all.sh
set -euo pipefail
cd "$(dirname "$0")/.."

step() { echo "=== $1 $(date +%H:%M:%S)"; }
step parts;        uv run -q tools/build_parts.py
step lods;         bash tools/build_lods.sh
step thumbnails;   bash tools/build_thumbnails.sh
step paradata;     uv run -q tools/build_paradata.py
step 3dtiles;      uv run -q tools/build_3dtiles.py
step cityjson;     uv run -q tools/build_cityjson.py
step geoparquet;   uv run -q tools/build_geoparquet.py
step footprint-thumbnail; uv run -q tools/build_footprint_thumbnail.py
step stac;         uv run -q tools/build_stac.py
step done
