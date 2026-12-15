# Octagon of Ephesus, 2D footprints of the 3D models

The ground footprint of each Octagon model, derived from its full mesh. It gives the 3D collection a 2D layer that any web map can draw.

## Contents

One row per model in oktagon-3d, with the 2D footprint of its full mesh and its height range.
The footprints inherit the placement of oktagon-3d, so they are approximate to a few metres.

## Assets

| Asset | Title | Media type | Size |
|---|---|---|---|
| `data` | Footprints (GeoParquet) | `application/vnd.apache.parquet` | 321.9 KB |
| `visual` | Footprints (PMTiles) | `application/vnd.pmtiles` | 50.7 KB |
| `style-default` | Footprints by kind | `application/vnd.mapbox.style+json` | 967 B |
| `thumbnail` | Thumbnail | `image/png` | 54.9 KB |

The data files are not in the git repository and are not hosted yet, because the models have no license. To make them, clone the repository and run the build in the repository README.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## Extent

- Bounding box (WGS84) 27.34139625, 37.93868431 to 27.34152679, 37.9387877
- Time 2026-04-25T09:23:46.068Z to 2026-06-09T10:25:10.249Z. These are IDOVIR record dates.
