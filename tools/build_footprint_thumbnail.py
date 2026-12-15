# /// script
# requires-python = ">=3.12"
# dependencies = ["pyarrow>=21", "shapely>=2.1", "matplotlib>=3.10"]
# ///
"""Draw the footprint thumbnail with the colours of the default style.

Portolan asks for a thumbnail made from the default styling. The default
style is styles/oktagon_footprints.json, so this script reads its fill and
line colours and draws the GeoParquet footprints with them.

    uv run tools/build_footprint_thumbnail.py
"""
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402
import shapely  # noqa: E402

BASE = Path(__file__).resolve().parent.parent / "catalog" / "oktagon-footprints"
style = json.loads((BASE / "styles" / "oktagon_footprints.json").read_text())
paint = {layer["id"]: layer["paint"] for layer in style["layers"]}

rows = pq.read_table(BASE / "oktagon_footprints.parquet", columns=["kind", "geometry"]).to_pylist()
fig, ax = plt.subplots(figsize=(4, 4), dpi=128)
for row in rows:
    geom = shapely.from_wkb(row["geometry"])
    polys = geom.geoms if hasattr(geom, "geoms") else [geom]
    for poly in polys:
        x, y = poly.exterior.xy
        if row["kind"] == "building":
            ax.fill(x, y, color=paint["building"]["fill-color"], alpha=paint["building"]["fill-opacity"], lw=0)
        else:
            ax.plot(x, y, color=paint["components"]["line-color"], lw=paint["components"]["line-width"] * 0.5)
ax.set_aspect("equal")
ax.axis("off")
fig.savefig(BASE / "thumbnail.png", transparent=True, bbox_inches="tight", pad_inches=0.05)
print(BASE / "thumbnail.png")
