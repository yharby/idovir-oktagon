# oktagon-3d, notes for agents

## How to use this collection

- Read `collection.json`, then the item JSON for the model you need. Item ids match `part_id` in oktagon-components and oktagon-resources.
- Use `lod2` for a preview, `lod1` for a viewer, and `lod0` for analysis. All three are Draco-compressed GLB, Y-up, metres.
- To place a GLB on the globe, apply the anchor in the README. The 3D Tiles tileset already holds that transform.
- The GLB files from IDOVIR (`source-glb`) reference external JPEG textures. A loader must fetch them from the same folder in the bucket.
- The `idovir:plausibility` property holds the IDOVIR rating of the variant, 0 to 4, for geometry, surface, and coloring.

## Caveats

- The heading is unknown. Do not use the model to measure orientation.
- `datetime` is the date of the IDOVIR work state, not the date of the monument. The monument dates to the late 1st century BCE. STAC cannot express a BCE date, so `idovir:inception_edtf` on the building item holds the IDOVIR value.
- IDOVIR has 15 models. The decimation drops thin line geometry, so `lod1` and `lod2` can lose small details. A mesh object with fewer than 1,000 triangles is not decimated.
- The CityJSON family stores the parts in one CityJSON feature with the building, as CityJSONSeq requires. A FlatCityBuf query for one part therefore reads most of the file.
- The CityJSON, FlatCityBuf, and CityParquet files use EPSG:32635 without a vertical CRS, because the validators reject the compound CRS URL. Heights are EGM2008. The `height_reference` attribute says so.
- The CityParquet writer lists the CityGML 3.0 class `GenericOccupiedSpace` in `city3d:co_types`. The stac-city3d v0.2.0 schema takes CityJSON class names only, so the build writes `GenericCityObject`. The `generics` Parquet file keeps the writer's value.
- `mesh-geoparquet` stores triangles as MULTIPOLYGON Z. All 968 rows fail DuckDB `ST_IsValid`, because a closed mesh overlaps itself in 2D. Use it for analysis, not as a model.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.
