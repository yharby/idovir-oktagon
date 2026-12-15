# oktagon-components, notes for agents

## How to use this collection

- Join `part_id` to the item ids of oktagon-3d.
- Join `model_resource_id` to `resource_id` of oktagon-resources.
- Join `work_state_id` to `used_in.work_state_id` of oktagon-resources to list the sources each part cites.

```sql
-- Sources cited for each component, with the evidence type
SELECT c.part_id, r.ref_number, r.title_en, r.u.analogy_type, r.u.state_of_preservation
FROM 'oktagon-components/components.parquet' c
JOIN (SELECT *, unnest(used_in) AS u FROM 'oktagon-resources/resources.parquet') r
  ON r.u.work_state_id = c.work_state_id
WHERE r.u.is_source
ORDER BY c.part_id, r.ref_number;
```

## Caveats

- The root work state shows no model. The whole-building model is item `octagon` in oktagon-3d.
- Some variant names keep the spelling of the authors, for example `Coloumn` and `Casettes`.

## Provenance

This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the [IDOVIR project](https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. The tools in [yharby/idovir-oktagon](https://github.com/yharby/idovir-oktagon) read the public IDOVIR API (`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. There is no sync schedule. The `updated` field gives the date of the last build.

## License

The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links [Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with 7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. The `license` column of oktagon-resources gives the value for each resource. Ask the rights holders before you reuse the models outside research.
