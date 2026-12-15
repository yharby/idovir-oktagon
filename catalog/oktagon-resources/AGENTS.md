# oktagon-resources, notes for agents

## How to use this collection

- `used_in` is a list of structs. Each struct is one work state that uses the resource, with the IDOVIR evidence fields.
- `part_id` is set for model resources and matches the item ids of oktagon-3d.
- Filter on `file_available` before you fetch a URL.

## Caveats

- Six resources have the type `laserScanOfArchitecturalRemains`, but the files are images, not point clouds.
- The date columns hold upload or publication dates. IDOVIR stores no ancient dating for these resources.
- 49 of 59 rows have no `license`. Do not assume a license from the catalog-level value.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.
