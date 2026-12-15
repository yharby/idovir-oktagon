# idovir-oktagon

A git-backed [Portolan](https://www.portolan-sdi.org/) catalog of one
[IDOVIR](https://idovir.com/) project, the
[Octagon in Ephesus](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). It is a
proof of concept for 3D data in the
[Portolan specification](https://github.com/portolan-sdi/portolan-spec).

IDOVIR (Infrastructure for Documentation of Virtual Reconstructions) stores
3D reconstructions of historic buildings with their paradata: the sources, the
argument for each part, and a plausibility rating. This repository takes one
project from the public IDOVIR API and writes it as a Portolan catalog. It
writes the models in each candidate cloud-native 3D format, so the formats can
be compared on the same data.

## What the catalog holds

| Collection | Content |
|---|---|
| `oktagon-3d` | 15 models: the whole building, 13 components, and one earlier upload. Each model has three GLB levels of detail. The collection also holds 3D Tiles 1.1, CityJSON 2.0, CityJSONSeq, FlatCityBuf, a 3D GeoParquet mesh, and a COPC sample. A 16th item describes the CityParquet package |
| `oktagon-footprints` | The 2D footprint of each model, in GeoParquet and PMTiles |
| `oktagon-components` | One row per IDOVIR work state, with the argument, the source count, and the ratings |
| `oktagon-resources` | One row per IDOVIR resource, with links to the files in the IDOVIR bucket |

`docs/format-comparison.md` compares the formats and lists what the Portolan
specification needs to add for 3D.

## The data is not in git

The 3D models in IDOVIR carry no license. This repository holds the metadata,
the documentation, and the tools. It does not hold the models, the derived
files, or the renders. `.gitignore` keeps them out, and the catalog is not
hosted. Build the data locally with the steps below.

## Build

You need [uv](https://docs.astral.sh/uv/), Node.js 22 or newer, and
[Blender](https://www.blender.org/) (tested with 5.3.1). The format tools also use
`fcb` (`cargo install fcb_cli`), `cjval` (`cargo install cjval --features build-binary`),
the DuckDB CLI with the `cityjson` community extension, GDAL, PDAL, and tippecanoe.
Each tool says what it needs at the top.

```bash
uv run tools/fetch_idovir.py      # IDOVIR API and files into sources/ (about 225 MB)
uv run tools/build_parts.py       # the 15 models into staging/parts.json
bash tools/build_lods.sh          # three GLB levels of detail per model
bash tools/build_thumbnails.sh    # PNG thumbnails of the models
uv run tools/build_paradata.py    # the two Parquet tables
uv run tools/build_3dtiles.py     # 3D Tiles 1.1
uv run tools/build_cityjson.py    # CityJSON, CityJSONSeq, FlatCityBuf, CityParquet
uv run tools/build_geoparquet.py  # 3D GeoParquet, footprints, PMTiles, COPC sample
uv run tools/build_footprint_thumbnail.py  # PNG thumbnail of the footprints
uv run tools/build_stac.py        # STAC JSON, README.md, and AGENTS.md
```

`bash tools/build_all.sh` runs every step after the fetch, in this order.

`tools/viewer/index.html` opens the 3D Tiles tileset in CesiumJS. Serve the
repository root over HTTP and open the viewer page.

## Placement

IDOVIR stores the models in a local frame with no georeference. The build
places them at one anchor on the Curetes Street. `tools/placement.json` holds
the anchor, the ground height from the Copernicus GLO-30 DSM, the UTM 35N
coordinates, and the axis convention. IDOVIR records no heading, so the build
uses heading 0. The positions are approximate to a few metres.

## Test

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv 'rashid>=0.5.2,<0.6.0'
npm install --global stac-node-validator@2.0.0
PATH="$PWD/.venv/bin:$PATH" python3 tests/run_all.py
```

| Gate | What it checks |
|---|---|
| `test_links.py` | Every relative link and asset href resolves |
| `test_publish.py` | Nothing outside `catalog/` can be uploaded |
| `test_upload_data.py` | Only staged files with an allowed suffix upload |
| `test_stac_valid.py` | Valid STAC 1.1.0 and declared extensions, via `stac-node-validator` |
| `test_conformance.py` | Portolan conformance, via `rashid` |

CI runs the same gates with `CI_LIGHT=1`, which skips the data files that git
does not hold.

## Credits

The 3D models are by 7reasons GmbH (M. Klein, N. Luznik Jancsary, and Juan
Torrejon), as IDOVIR records. The source evaluation is by Martin Steskal and
Gudrun Syhler-Aydin (OEAI/OEAW), as IDOVIR spells the names. The German
Research Foundation (DFG) funds IDOVIR.

This repository started from the
[Portolan catalog template](https://github.com/portolan-sdi/portolan-catalog-template).

## License

Apache-2.0 covers the tools and the metadata that this repository writes. The
models and the sources keep the rights of their authors. See
`catalog/README.md`.
