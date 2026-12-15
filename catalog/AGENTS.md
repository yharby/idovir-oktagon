# Octagon of Ephesus, notes for agents

Every claim in this file is quoted from IDOVIR or measured from the data.

## What this catalog holds

| Collection | What it holds | Data |
|---|---|---|
| [`oktagon-3d`](./oktagon-3d/README.md) | Octagon of Ephesus, 3D reconstruction models | 16 items, `tileset`, `tileset-components`, `tileset-unassigned`, `cityjson`, `cityjsonseq`, `flatcitybuf`, `mesh-geoparquet`, `copc-sample` |
| [`oktagon-footprints`](./oktagon-footprints/README.md) | Octagon of Ephesus, 2D footprints of the 3D models | `data` |
| [`oktagon-components`](./oktagon-components/README.md) | Octagon of Ephesus, reconstruction components | `data` |
| [`oktagon-resources`](./oktagon-resources/README.md) | Octagon of Ephesus, IDOVIR resources | `data` |

The catalog is not hosted. Read it from a local build. The repository is https://github.com/yharby/idovir-oktagon.

## Join keys

- `oktagon-3d` item `id` equals `part_id` in oktagon-components and oktagon-resources. It is unique in oktagon-3d.
- `components.model_resource_id` equals `resources.resource_id`. `resource_id` is unique.
- `components.work_state_id` equals `resources.used_in[].work_state_id`. One resource can appear in many work states.

## Quirks that produce silently wrong answers

- The models have no true heading. IDOVIR stores no rotation, so the build places every model with heading 0.
- STAC `datetime` values are IDOVIR record dates, not the age of the monument. STAC cannot express a BCE date.
- `laserScanOfArchitecturalRemains` resources are images, not point clouds.
- The COPC file in oktagon-3d is a synthetic sample from the mesh, not a laser scan.
- 12 resources are hidden behind the IDOVIR legal-clearance placeholder. Their URL columns are null.

## Structure

Assets and structural links resolve relative to the object that carries them.
Catalogs here carry no `self` link, so a client tracks its own location.
