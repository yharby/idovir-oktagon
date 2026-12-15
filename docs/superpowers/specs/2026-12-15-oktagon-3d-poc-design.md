# Oktagon 3D catalog POC design

## Intent

Publish one IDOVIR reconstruction project, the Octagon in Ephesus, as a
git-backed Portolan catalog. Use it to test which cloud-native 3D formats the
Portolan spec should name. The Portolan spec has rules for vector, raster,
tables, and point clouds. It has no rule for 3D models.

## Goals

- Keep every IDOVIR record and every resource of the project: 59 resources,
  15 models, the node and variant tree, the argumentation text, and the
  plausibility ratings.
- Convert the 15 models into each candidate format, with several levels of
  detail.
- Measure each format on the same data and record the result in
  `docs/format-comparison.md`.
- Validate the catalog with the latest `rashid`.

## Non-goals

- No bucket upload. The data stays local until IDOVIR or the authors grant a
  license.
- No mirror tool for all 91 public IDOVIR projects.

## Constraints

- No IDOVIR resource has a license. The repository is public, so it holds
  metadata and tools only. Data files stay gitignored.
- IDOVIR hides 12 resources behind a legal-clearance placeholder. The catalog
  keeps their metadata and never tries to get the file.
- IDOVIR stores one point per project and no heading. `tools/placement.json`
  holds the one placement that every converter uses.

## Approaches

| Approach | Trade-off | Decision |
|---|---|---|
| Catalog shape only (GLB and 3D Tiles) | Fast, but tests no new format | Rejected |
| Catalog plus format comparison | One more day, gives the spec evidence | Chosen |
| Mirror tool for all public projects | Premature before the format choice | Deferred |

## Layout

```
tools/fetch_idovir.py      API and media dump -> sources/idovir/<project>/
tools/build_parts.py       parts registry -> staging/parts.json
tools/placement.json       anchor, heights, CRS, axes
tools/build_3dtiles.py     LOD GLBs and a 3D Tiles 1.1 tileset
tools/build_cityjson.py    CityJSON, FlatCityBuf, CityParquet
tools/build_geoparquet.py  3D GeoParquet, 2D footprints, PMTiles, COPC sample
tools/build_paradata.py    tabular Parquet of the IDOVIR records
tools/build_stac.py        STAC JSON for every collection and item
catalog/                   the published catalog; data files are gitignored
```

## Collections

| Collection | Content | Formats |
|---|---|---|
| `oktagon-3d` | One item per model: the building, 13 components, one earlier upload | GLB LODs, 3D Tiles, CityJSON, FlatCityBuf, CityParquet, GeoParquet 3D, COPC sample |
| `oktagon-footprints` | 2D footprint per component | GeoParquet, PMTiles |
| `oktagon-components` | One row per IDOVIR work state, with the argument, the source count, and the ratings | Parquet |
| `oktagon-resources` | One row per IDOVIR resource, with the evidence fields of each use | Parquet |

The paradata is two collections, not one. The spec allows one data file in a
tabular collection, and the two tables have different grain. The sources are
not a separate collection. Each model item links the resources its work state
cites as `evidence-*` assets that point to `bucket.idovir.com`.

## Levels of detail

| LOD | Meaning |
|---|---|
| LOD0 | Full mesh as IDOVIR converted it |
| LOD1 | Mesh simplified to about 25 percent of the triangles |
| LOD2 | Mesh simplified to about 5 percent of the triangles |
| Block | Extruded 2D footprint, as in CityJSON LOD1 |

## Left to the builder

- The STAC media type for a 3D Tiles tileset. No IANA type exists.
  Builder's call: `application/json`, with the format in the asset title.
- How the catalog writes a date for a reconstruction of an ancient building.
  STAC dates follow RFC 3339 and stop at year 0000.
  Builder's call: `datetime` holds the IDOVIR record date. The building item
  carries the IDOVIR EDTF values in `idovir:inception_edtf` and
  `idovir:demolition_edtf`.
- Thumbnails. Builder's call: Blender Workbench renders of LOD1. Git does not
  keep them, because they show the unlicensed models.
- Hosting. Builder's call: none. `catalog.publish.yaml` keeps the template
  sentinels until the rights holders agree to a license.
