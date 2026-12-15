# Octagon of Ephesus, 3D reconstruction models

The 3D reconstruction of the Octagon, a Roman tomb monument on the Curetes Street in Ephesus, as documented in IDOVIR. One item for the whole building, one for each reconstructed component, and one for an earlier upload of the bull frieze. Each model is published at three levels of detail, and the collection holds the same geometry in each candidate cloud-native 3D format.

## Items

Each item is one model. `idovir:kind` says what the model is:

- `building` is the whole Octagon, IDOVIR resource 66 (`Oktagon2026_1.glb`). No IDOVIR work state shows it.
- `component` is one part of the reconstruction tree, for example the columns or the roof.
- `unassigned` is an earlier upload of the bull frieze, resource 34. No work state uses it.

Each model item has three GLB levels of detail (`lod0`, `lod1`, `lod2`), a thumbnail, and links to the IDOVIR originals.

One more item, `oktagon-cityparquet`, is the STAC item that the DuckDB cityjson extension writes into the CityParquet package.
The build adds the links and fields that a Portolan item needs. Its assets are the four Parquet files of the package.
The `evidence-*` assets point to the photos, drawings, and publications that the work state cites.

## Placement

IDOVIR stores the models in a local frame with no georeference. The build places every model at one anchor:

- longitude 27.341462, latitude 37.938736 (WGS84)
- ground height 17.23 m above EGM2008, from the Copernicus GLO-30 DSM (ellipsoidal height 54.52 m)
- EPSG:32635 easting 530004.418, northing 4199072.657
- glTF axes, east is +x, north is -z, up is +y, units are metres
- heading 0. IDOVIR records no rotation, so the true orientation of the monument is not known.

The item bboxes come from this placement. Treat them as approximate to a few metres.
Their heights are ellipsoidal (WGS 84), as GeoJSON requires, so the ground is at 54.52 m in a bbox.

## Formats

The collection-level assets hold the same geometry in each candidate cloud-native 3D format.
`docs/format-comparison.md` in the repository compares them.

## Assets

| Asset | Title | Media type | Size |
|---|---|---|---|
| `tileset` | 3D Tiles 1.1 tileset, whole building | `application/json` | 4.8 KB |
| `tileset-components` | 3D Tiles 1.1 tileset, components | `application/json` | 67.9 KB |
| `tileset-unassigned` | 3D Tiles 1.1 tileset, earlier bull frieze upload | `application/json` | 4.8 KB |
| `tileset-schema` | 3D Tiles metadata schema | `application/json` | 5.3 KB |
| `cityjson` | CityJSON 2.0 | `application/city+json` | 277.2 MB |
| `cityjsonseq` | CityJSONSeq | `application/city+json-seq` | 274.1 MB |
| `flatcitybuf` | FlatCityBuf | `application/octet-stream` | 231.1 MB |
| `mesh-geoparquet` | Triangle mesh as GeoParquet | `application/vnd.apache.parquet` | 75.3 MB |
| `copc-sample` | Synthetic point cloud sample (COPC) | `application/vnd.laszip+copc` | 24.9 MB |
| `style-textured` | Model textures (3D Tiles style) | `application/json` | 21 B |
| `thumbnail` | Thumbnail | `image/png` | 195.8 KB |

The data files are not in the git repository and are not hosted yet, because the models have no license. To make them, clone the repository and run the build in the repository README.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## Extent

- Bounding box (WGS84) 27.34139625, 37.93868431 to 27.34152679, 37.9387877
- Time 2026-04-25T09:23:46.068Z to 2026-06-09T10:25:10.249Z. These are IDOVIR record dates.
