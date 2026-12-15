# Format comparison for the Oktagon catalog

This proof of concept stores one virtual reconstruction, the Octagon of Ephesus from
IDOVIR, in every cloud-native 3D format that a Portolan catalog could carry. All formats
come from the same 15 models and the same three levels of detail. The numbers below come
from `staging/reports/*.json` and from checks on the built files, on 2026-12-15.
The `.md` files in `staging/reports/` are notes from the first build and have older numbers.

The short answer is this. Publish GLB levels of detail in a 3D Tiles 1.1 tileset as the
primary format. Add the CityJSON family when the model has city object semantics. Keep
GeoParquet as an analysis copy only. Use COPC only for real point clouds.

## The input

| Measure | Value |
|---|---:|
| Models | 15 (1 building, 13 components, 1 earlier upload) |
| Triangles at full detail (lod0) | 3,327,652 before Draco, 3,260,645 after |
| Source GLB, uncompressed | 257.5 MB |
| Levels of detail | lod0 (full), lod1 (about 25 percent), lod2 (about 5 percent) |
| Decimation floor | A mesh object with fewer than 1,000 triangles keeps all of them |

## Results by format

| Format | Size | Validator | Partial read of one part | Keeps textures | Keeps the part tree |
|---|---:|---|---|---|---|
| GLB with Draco, 3 levels | 57.3 MB (lod0 46.0, lod1 8.8, lod2 2.4) | glTF validator inside 3d-tiles-validator, 0 errors | Yes, one file per part and level | Yes | Through the STAC items |
| 3D Tiles 1.1 (3 tilesets) | 4 small JSON files plus the GLBs | 3d-tiles-validator 0.6.1, 0 errors, 0 warnings | Yes, one tile per part and level | Yes | Yes, through tile metadata |
| CityJSON 2.0 | 277.2 MB (47.6 MB gzip) | cjval 0.10.0, valid | No, one file | Yes | Yes |
| CityJSONSeq | 274.1 MB | cjval 0.10.0, valid | No, 2 features only | Yes | Yes |
| FlatCityBuf | 231.1 MB (38.1 MB gzip) | Round trip to CityJSON is identical, except null attributes | Reads 93 percent of the file | Yes | Yes |
| CityParquet v0.1.0-draft | 126.0 MB in 4 Parquet files | `cityparquet_validate` in the DuckDB extension | No, the feature is one row | Yes | Yes |
| GeoParquet 2.0, mesh as MULTIPOLYGON Z | 75.3 MB, 968 rows | All 968 rows fail `ST_IsValid` | Yes, by row group | No | Only as columns |
| GeoParquet 2.0, footprints | 0.3 MB, 15 rows | Valid | Yes | Not needed | Only as columns |
| PMTiles of the footprints | 51 KB, z14 to z22 | Valid | Yes | Not needed | No |
| COPC, synthetic sample | 24.9 MB, 4,000,000 points | PDAL 2.10.2 reads it | Yes, by octree node | Colour per point | No |

## What each format is good for

### GLB and 3D Tiles 1.1

These are the only formats that let a client fetch one part at one level of detail.
The tileset JSON is small, and each tile points to one GLB. CesiumJS and other 3D Tiles
clients stream it without a server.

The build measures `geometricError` as the symmetric Hausdorff distance to lod0, from surface
samples. The building has a lod2 error of 0.153 m and a lod1 error of 0.044 m. Parts that
keep all their triangles still show an error of about 0.02 m. That value is the sample
spacing, not a real difference.

Limits found in this test.

- No media type exists for a tileset. The catalog uses `application/json`.
- STAC has no way to say that three tilesets are alternative views of the same model.
- The tileset repeats metadata that the STAC items also hold.
- No standard method gives `geometricError`. Each producer picks its own measure.
- Draco compression with gltf-transform 4.5.1 drops 67,007 of the lod0 triangles, which is 2.0 percent.
  The CityJSON family and GeoParquet come from the GLBs before compression, so they hold more triangles than the tiles.
- 3TZ packaging silently drops a GLB that the tileset reaches with `../`.
- A CesiumJS style cannot read content metadata on glTF content without `EXT_mesh_features`.
  So a style cannot colour parts by their IDOVIR plausibility rating. CesiumJS calls the
  style with an undefined feature in this case.

### CityJSON, CityJSONSeq, FlatCityBuf, and CityParquet

These formats keep the CityGML semantics, the part tree, textures, materials, and all
attributes in one file. They suit city models with many small buildings. They do not suit
one detailed monument.

- CityJSONSeq requires a building and all its parts in one feature. So the file has 2 features.
- A FlatCityBuf query for one part reads 215 MB of the 231 MB file over HTTP.
  A test file with one feature per part reads 26.4 MB, which is 11 percent.
  That test file breaks the CityJSON part tree, so the catalog does not publish it.
- These files are 4 to 5 times the size of the Draco GLBs, because they store the mesh without compression.
- The level of detail labels 1.2, 3.1, 3.2, and 3.3 are a convention of this build.
  No client can read the simplification ratio from them.
- cjval and the `fcb` tool reject the compound CRS UTM 35N plus EGM2008.
  So the files state EPSG:32635, and an attribute gives the height datum as text.
- cjval 0.10.0 reports duplicate vertices where none exist. It joins x, y, and z with no separator.
- CityParquet is a folder, not one file. Its writer puts a STAC 1.0.0 item inside it.
  The catalog upgrades that item to a Portolan item of `oktagon-3d`, and the DuckDB extension still reads the package.
  The writer uses the CityGML class `GenericOccupiedSpace`, which the stac-city3d v0.2.0 schema rejects.
  The writer also lists attributes as strings, where the schema takes objects.
  The build fixes both in the item.

### GeoParquet

GeoParquet works for footprints and for analysis with SQL. It does not work as a model format.

- The Simple Features model has no closed solid. A closed mesh overlaps itself in 2D,
  so every mesh row fails `ST_IsValid`.
- PolyhedralSurface and TIN are outside GeoParquet, and DuckDB rejects them.
- UVs, normals, and textures are lost.
- The levels of detail overlap in space. The spatial order check passes with an efficiency of 0.669.
  But the order mixes parts, so the friez part spreads over 19 of 31 row groups, and the building over all 31.
- DuckDB rejects the compound CRS EPSG:32635+3855. GDAL writes `geometry_types` as `["Unknown"]` for this data.

### COPC

COPC is the right format for a laser scan or a photogrammetry point cloud. IDOVIR has
neither for this building. The sample in this catalog comes from the lod0 surface, and
the LAS synthetic flag marks every point. Do not cite it as a measurement.

## Gaps in the Portolan spec

The spec has no rule for these cases. The list starts with the gap that blocks the most clients.

1. **Media types.** Give a type for a 3D Tiles tileset and for FlatCityBuf. Say how to
   describe a format that is a folder, such as CityParquet.
2. **Vertical CRS.** Require the vertical datum of 3D data. The STAC `bbox` uses ellipsoidal
   heights, and the data here uses EGM2008. The difference at this site is 37.29 m.
3. **Placement.** Say how an item gives the anchor point and heading of a model in a local frame.
   An offset in UTM is wrong by the grid convergence, which is about 0.21 degrees here.
4. **Levels of detail.** Define how an item lists its levels and the error of each level.
5. **Alternative views.** Give a link relation for two assets or tilesets that show the same object in different ways.
6. **Spatial order.** Relax the spatial order rule for files that store overlapping levels of detail.
7. **Dates before the common era.** STAC `datetime` cannot hold a date before year 0.
   The catalog puts the inception and demolition in EDTF properties.
8. **Licence of 3D models.** Many heritage models have no licence. The spec needs a rule
   for a catalog that can describe data but cannot host it.

## Extensions

No new STAC extension is needed for this proof of concept. The catalog uses File, Table,
Projection, Processing, and Web Map Links. The CityParquet item also uses stac-city3d v0.2.0.
The Portolan extension registry does not pin stac-city3d yet.
