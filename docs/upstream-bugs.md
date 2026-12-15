# Upstream bugs found by this proof of concept

Each repro was run on 2026-12-15 against the version named in the entry. A search found
no earlier issue for any of them, so each one is now filed upstream with a fix in a pull request.

| Bug | Issue | Fix |
|---|---|---|
| 1. cjval duplicate vertices | [cityjson/cjval#25](https://github.com/cityjson/cjval/issues/25) | [#26](https://github.com/cityjson/cjval/pull/26) |
| 2. CityParquet STAC item | [cityjson/duckdb-cityjson#33](https://github.com/cityjson/duckdb-cityjson/issues/33) | [#35](https://github.com/cityjson/duckdb-cityjson/pull/35) |
| 3. read_cityjson detection | [cityjson/duckdb-cityjson#34](https://github.com/cityjson/duckdb-cityjson/issues/34) | [#36](https://github.com/cityjson/duckdb-cityjson/pull/36) |
| 4. FlatCityBuf null attributes | [cityjson/flatcitybuf#89](https://github.com/cityjson/flatcitybuf/issues/89) | [#90](https://github.com/cityjson/flatcitybuf/pull/90) |
| 5. 3TZ drops content | [CesiumGS/3d-tiles-tools#221](https://github.com/CesiumGS/3d-tiles-tools/issues/221) | [#222](https://github.com/CesiumGS/3d-tiles-tools/pull/222) |
| CI_LIGHT link test in the template | [portolan-sdi/portolan-catalog-template#29](https://github.com/portolan-sdi/portolan-catalog-template/issues/29), an earlier issue with a comment from this repo | [#55](https://github.com/portolan-sdi/portolan-catalog-template/pull/55) |

The sections below are the first drafts. The filed text differs in small wording fixes.

## 1. cityjson/cjval: duplicate_vertices reports vertices that are not duplicates

Version: cjval 0.10.0, `main` at c85df3f.

`duplicate_vertices` in `src/lib.rs` (line 1368) builds the key with `format!("{}{}{}", x, y, z)`.
The key has no separator. So two different vertices can give the same key.

Repro:

```json
{"type":"CityJSON","version":"2.0","transform":{"scale":[1.0,1.0,1.0],"translate":[0.0,0.0,0.0]},
 "CityObjects":{"b1":{"type":"Building","geometry":[{"type":"MultiSurface","lod":"1","boundaries":[[[0,1,2]]]}]}},
 "vertices":[[1,23,4],[12,3,4],[5,6,7]]}
```

`cjval -r dup.city.json` reports `"Vertex (12, 3, 4) duplicated"`. The vertices `[1,23,4]`
and `[12,3,4]` both give the key `1234`. A fix is a key with a separator, or a tuple
`(i64, i64, i64)` as the key.

## 2. cityjson/duckdb-cityjson: the CityParquet metadata.json fails the stac-city3d v0.2.0 schema

Version: extension v0.5.0, `main` at df6f0e1.

`cityparquet_write` writes a STAC item that declares stac-city3d v0.2.0. Two properties
do not match that schema.

- `city3d:co_types` holds the CityGML 3.0 names that the package stores, for example
  `GenericOccupiedSpace` (`cityparquet_write.cpp` line 442). The schema takes the CityJSON
  names only, for example `GenericCityObject`. `cityparquet_package.cpp` line 108 already
  has the map back to the CityJSON name.
- `city3d:attributes` is a list of strings (line 1188). The schema takes a list of objects
  with `name` and `type`.

Repro: write a CityJSON file with one `GenericCityObject` that has attributes. Then run:

```sql
LOAD cityjson; CREATE SCHEMA city; PRAGMA cityparquet_init('city');
PRAGMA insert_cityjson('city', 'one.city.json');
SELECT * FROM cityparquet_write('city', 'min.cityparquet', crs => 'EPSG:32635', source_format => 'CityJSON');
```

`stac-node-validator min.cityparquet/metadata.json` reports
`/properties/city3d:co_types/0 must be equal to one of the allowed values`.
The `attributes` value is `['height', 'note']`.

## 3. cityjson/duckdb-cityjson: read_cityjson reads some CityJSON files as CityJSONSeq

Version: extension v0.5.0, `main` at df6f0e1.

`IsLikelyCityJSONSeqContent` in `reader_factory.cpp` looks at the first line only. It
returns true when that line has `"type"` and `"CityJSON"` and no `"CityObjects"`. A valid
CityJSON file can have that first line, when `CityObjects` starts on a later line.

Repro: a file whose first line is
`{"type":"CityJSON","version":"2.0","transform":{...},` and whose `CityObjects` is on line 2.
`SELECT count(*) FROM read_cityjson('min.city.json')` fails with
`First line must be CityJSON metadata: the file does not look like CityJSONSeq. Use read_cityjson for regular .city.json files.`
The message names the function that the user called. The same file on one line, or
indented with `json.dump(indent=2)`, reads correctly.

## 4. cityjson/flatcitybuf: ser and deser drop attributes with a null value

Version: fcb_cli 0.10.0.

CityJSON lets an attribute have the value `null`. A round trip through FlatCityBuf
removes the attribute.

Repro:

```
{"type":"CityJSON","version":"2.0","transform":{"scale":[0.001,0.001,0.001],"translate":[0.0,0.0,0.0]},"CityObjects":{},"vertices":[]}
{"type":"CityJSONFeature","id":"b1","CityObjects":{"b1":{"type":"Building","attributes":{"name":"x","note":null},"geometry":[{"type":"MultiSurface","lod":"1","boundaries":[[[0,1,2]]]}]}},"vertices":[[0,0,0],[1000,0,0],[0,1000,0]]}
```

`fcb ser n.city.jsonl n.fcb`, then `fcb deser n.fcb back.city.jsonl`. The attributes of
`b1` become `{"name": "x"}`. The key `note` is gone. A reader cannot tell "no value" from
"no attribute".

## 5. CesiumGS/3d-tiles-tools: convert to 3TZ drops content outside the tileset folder with no warning

Version: 3d-tiles-tools 0.5.4 (latest on npm).

A tileset can point to content with a relative URI such as `../models/a.glb`. CesiumJS
and 3d-tiles-validator resolve it. `convert` writes a 3TZ file without that content, exits
with code 0, and prints no warning.

Repro:

```
tiles/tileset.json   root content uri "../models/a.glb"
models/a.glb
```

`npx 3d-tiles-tools convert -i tileset.json -o ../out.3tz` in `tiles/`. The archive holds
`tileset.json` and `@3dtilesIndex1@` only. The validator then reports that the URI cannot
be resolved.

The tool should not follow `../` (see #184). It should report each content URI that it
cannot put in the package, or exit with an error.
