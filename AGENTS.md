# idovir-oktagon agent notes

This repository is a git-backed Portolan catalog of one IDOVIR project, the
Octagon in Ephesus. It is a proof of concept for 3D data in the Portolan
specification. Read `docs/format-comparison.md` before you change a format.

## The build

The tools run in this order. Each one reads the output of the one before it.

1. `uv run tools/fetch_idovir.py` reads the public IDOVIR API and bucket into `sources/`.
2. `uv run tools/build_parts.py` lists the 15 models in `staging/parts.json`.
3. `bash tools/build_lods.sh` writes three GLB levels of detail per model.
4. `bash tools/build_thumbnails.sh` renders the PNG thumbnails with Blender.
5. `uv run tools/build_paradata.py` writes the two Parquet tables.
6. The format tools write the 3D Tiles, CityJSON, FlatCityBuf, CityParquet, GeoParquet, and COPC files.
7. `uv run tools/build_stac.py` writes the STAC JSON, `README.md`, and `AGENTS.md` for every collection.

Run `tools/build_stac.py` last. It measures each file for `file:size` and
`file:checksum`, and it adds an asset only when the file exists. Do not edit
the STAC JSON or the collection docs by hand. Edit `tools/build_stac.py`.

## Data never enters git

The 3D models in IDOVIR carry no license. Never commit a GLB, a Parquet file,
a PNG render, or any other derived file. `.gitignore` keeps them out. The
STAC JSON describes them with relative hrefs, so a local build resolves.
In CI, `CI_LIGHT=1` exempts their suffixes from `tests/test_links.py`.

The data files sit inside `catalog/`, which differs from the template. The
template keeps data in a separate `data_dir`. This catalog keeps it beside the
metadata so that the relative hrefs resolve and `rashid --data` can check the
bytes. `tools/publish.py` uploads everything inside `catalog/`, so the data
publishes with the metadata when hosting starts.

## Hosting

`catalog.publish.yaml` keeps the template sentinels. `tools/publish.py`
refuses to upload while they stay. Do not replace them before the rights
holders agree to a license.

## Placement

`tools/placement.json` is the one source for the anchor, the ground height,
the projected coordinates, and the axis convention. Every tool reads it. The
heading is not known. Do not invent one.

## The conformance allow-list

`ACCEPTED` in `tests/test_conformance.py` ships empty. Never add an entry
without a matching row in `docs/conformance.md` that gives the rule, where it
fires, why it is accepted, and the issue that tracks its removal.

## Published agent guides

Every claim in a `catalog/**/AGENTS.md` is quoted from a source or measured
from the data. An invented join key or column name produces a confident wrong
answer that nothing downstream catches.

## Gates

```bash
uv venv --python 3.13 .venv && uv pip install --python .venv 'rashid>=0.5.2,<0.6.0'
PATH="$PWD/.venv/bin:$PATH" python3 tests/run_all.py
PATH="$PWD/.venv/bin:$PATH" CI_LIGHT=1 python3 tests/run_all.py
.venv/bin/rashid check catalog/ --schema --extensions
```
