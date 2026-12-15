# Octagon of Ephesus, IDOVIR reconstruction

The Octagon is a Roman tomb monument on the Curetes Street in Ephesus. Its marble base still stands.
The authors date the column capitals and the entablature to the late 1st century BCE.
[IDOVIR](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw) documents a 3D reconstruction of the monument by 7reasons GmbH, with the sources and the argument for each part.

This catalog holds that reconstruction in cloud-native formats. It is a proof of concept for adding 3D data to the
[Portolan specification](https://github.com/portolan-sdi/portolan-spec).

## What is here

| Collection | What it holds | Data |
|---|---|---|
| [`oktagon-3d`](./oktagon-3d/README.md) | Octagon of Ephesus, 3D reconstruction models | 16 items, `tileset`, `tileset-components`, `tileset-unassigned`, `cityjson`, `cityjsonseq`, `flatcitybuf`, `mesh-geoparquet`, `copc-sample` |
| [`oktagon-footprints`](./oktagon-footprints/README.md) | Octagon of Ephesus, 2D footprints of the 3D models | `data` |
| [`oktagon-components`](./oktagon-components/README.md) | Octagon of Ephesus, reconstruction components | `data` |
| [`oktagon-resources`](./oktagon-resources/README.md) | Octagon of Ephesus, IDOVIR resources | `data` |

The 3D models are at three levels of detail, in GLB and in each candidate cloud-native 3D format.
The two tables hold the IDOVIR paradata: the reconstruction tree, the authors' arguments, the plausibility ratings, and the sources.

The data files are not in the git repository and are not hosted yet, because the models have no license. To make them, clone the repository and run the build in the repository README.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## Access

Build the catalog, then query the tables from the `catalog/` directory with DuckDB:

```sql
SELECT part_id, variant_name, source_count, rating_geometry_value
FROM 'oktagon-components/components.parquet'
ORDER BY depth, part_id;
```
