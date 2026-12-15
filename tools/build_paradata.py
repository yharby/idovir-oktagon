# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb>=1.4", "pyarrow>=21"]
# ///
"""Write the IDOVIR paradata of the Octagon as two Parquet tables.

Paradata is the record of how a reconstruction was made: which part rests on
which evidence, the argument for each choice, and how well each part is
documented. IDOVIR keeps it as a tree of nodes, variants, and work states.

- components.parquet has one row per work state, which is one reconstructed
  part with its argument and its plausibility ratings.
- resources.parquet has one row per IDOVIR resource (photo, drawing, PDF,
  model), with the work states that use it.

The two tables join on resource_id through resources.used_in.

    uv run tools/build_paradata.py
"""
from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
PID = "cmnlpavw901h7k27vp7suhcnw"
API = ROOT / "sources" / "idovir" / PID / "api"
BUCKET = "https://bucket.idovir.com"
PROJECT_URL = f"https://idovir.com/p/{PID}"
PLACEHOLDER = "assets/"


def load(rel: str):
    return json.loads((API / rel).read_text())


def lang(value: dict | None, code: str) -> str | None:
    if not value:
        return None
    return value.get(code) or None


def url(path: str | None) -> str | None:
    if not path or path.startswith(PLACEHOLDER):
        return None
    return f"{BUCKET}/{path}"


def ratings(variant_id: str) -> dict[str, object]:
    """Flatten the plausibility ratings of one variant to columns."""
    path = API / "evaluation_variant" / f"{variant_id}.json"
    out: dict[str, object] = {}
    if not path.exists():
        return out
    for group in json.loads(path.read_text()).get("evaluations", []):
        key = group["group"]["id"].removeprefix(f"{PID}_")
        items = group.get("evalItems") or []
        if not items:
            continue
        item = max(items, key=lambda i: i.get("count", 0))
        out[f"rating_{key}_value"] = item.get("ratingValue")
        out[f"rating_{key}_label"] = lang(item.get("label"), "en")
    return out


def write(table: pa.Table, name: str) -> Path:
    # The spec gives each tabular collection one Parquet file, so each table
    # is its own collection.
    target = ROOT / "catalog" / f"oktagon-{name}" / f"{name}.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, target, compression="zstd", row_group_size=100_000)
    return target


def main() -> None:
    parts = {p["resource_id"]: p for p in json.loads(
        (ROOT / "staging" / "parts.json").read_text())["parts"]}
    resources = {r["id"]: r for r in load("resources.json")}

    components: list[dict] = []
    used_in: dict[str, list[dict]] = {}
    for sub_dir in sorted((API / "subprojects").iterdir()):
        sid = sub_dir.name
        nodes = {n["id"]: n for n in load(f"subprojects/{sid}/nodes.json")}

        def depth(nid: str) -> int:
            parent = nodes[nid].get("parentId")
            return 0 if parent is None else 1 + depth(parent)

        for nid, node in nodes.items():
            for variant in load(f"subprojects/{sid}/nodes/{nid}/variants.json"):
                vid = variant["id"]
                states = load(f"subprojects/{sid}/nodes/{nid}/variants/{vid}/workStates.json")
                for state in states:
                    wid = state["id"]
                    links = load(f"subprojects/{sid}/nodes/{nid}/variants/{vid}/workStates/{wid}/resources.json")
                    model = next((parts[link["resource"]["id"]] for link in links
                                  if not link["isSource"] and link["resource"]["id"] in parts), None)
                    for link in links:
                        used_in.setdefault(link["resource"]["id"], []).append({
                            "node_id": nid,
                            "variant_id": vid,
                            "work_state_id": wid,
                            "is_source": link["isSource"],
                            "analogy_type": link.get("analogyType"),
                            "state_of_preservation": link.get("stateOfPreservation"),
                            "level_of_detail": link.get("levelOfDetail"),
                            "chronological_position": link.get("chronologicalPosition"),
                            "type_of_representation": link.get("typeOfRepresentation"),
                            "position_within_representation": link.get("positionWithinRepresentation"),
                        })
                    components.append({
                        "node_id": nid,
                        "parent_node_id": node.get("parentId"),
                        "depth": depth(nid),
                        "is_default_variant": node.get("defaultVariantId") == vid,
                        "variant_id": vid,
                        "variant_name": lang(variant.get("name"), "en"),
                        "work_state_id": wid,
                        "work_state_name": lang(state.get("name"), "en"),
                        "work_state_date": state.get("date"),
                        "argumentation_en": lang(state.get("argumentation"), "en"),
                        "argumentation_de": lang(state.get("argumentation"), "de"),
                        "source_count": sum(1 for link in links if link["isSource"]),
                        "part_id": model["id"] if model else None,
                        "model_resource_id": model["resource_id"] if model else None,
                        **ratings(vid),
                    })

    rating_cols = sorted({k for row in components for k in row if k.startswith("rating_")})
    for row in components:
        for col in rating_cols:
            row.setdefault(col, None)
    comp_table = pa.Table.from_pylist(sorted(components, key=lambda r: (r["depth"], r["variant_name"] or "")))

    rows = []
    used_in_type = pa.list_(pa.struct([
        ("node_id", pa.string()), ("variant_id", pa.string()), ("work_state_id", pa.string()),
        ("is_source", pa.bool_()), ("analogy_type", pa.string()),
        ("state_of_preservation", pa.string()), ("level_of_detail", pa.string()),
        ("chronological_position", pa.string()), ("type_of_representation", pa.string()),
        ("position_within_representation", pa.string()),
    ]))
    for res in sorted(resources.values(), key=lambda r: r["refNumber"]):
        media = res.get("media") or {}
        model = media.get("model3d") or {}
        cleared = not (media.get("path") or "").startswith(PLACEHOLDER)
        source_type = res.get("sourceType") or {}
        rows.append({
            "resource_id": res["id"],
            "ref_number": res["refNumber"],
            "title_en": lang(res.get("title"), "en"),
            "title_de": lang(res.get("title"), "de"),
            "description_en": lang(res.get("description"), "en"),
            "description_de": lang(res.get("description"), "de"),
            "edtf_date": res.get("edtfDate"),
            "min_date": res.get("minDate"),
            "max_date": res.get("maxDate"),
            "archive": res.get("archive"),
            "url": res.get("url"),
            "doi": res.get("doi"),
            "signature": res.get("signature"),
            "copyright": res.get("copyright"),
            "publication": res.get("publication"),
            "license": res.get("license") or None,
            "notes": res.get("notes"),
            "source_type": source_type.get("name"),
            "source_category": source_type.get("category"),
            "source_terms": [t["globalSourceTermId"] for t in res.get("sourceTerms") or []],
            "tags": [t["tagName"] for t in res.get("tags") or []],
            "authors": [(a.get("person") or {}).get("name") for a in res.get("authors") or []
                        if (a.get("person") or {}).get("name")],
            "is_public": res.get("isPublic"),
            "legal_clearance": res.get("legalClearance"),
            "file_available": cleared,
            "mime_type": media.get("mimeType"),
            "byte_size": media.get("byteSize"),
            "width": media.get("width"),
            "height": media.get("height"),
            "web_url": url(media.get("path")) if cleared else None,
            "original_url": url(media.get("originalPath")) if cleared else None,
            "thumbnail_url": url(media.get("thumbnailPathLg")) if cleared else None,
            "glb_url": url(model.get("gltfPath")),
            "model_original_format": model.get("originalFormat"),
            "part_id": parts[res["id"]]["id"] if res["id"] in parts else None,
            "used_in": used_in.get(res["id"], []),
            "created_at": res.get("createdAt"),
            "updated_at": res.get("updatedAt"),
        })
    schema = pa.Table.from_pylist(rows).schema
    schema = schema.set(schema.get_field_index("used_in"), pa.field("used_in", used_in_type))
    for name in ("source_terms", "tags", "authors"):
        schema = schema.set(schema.get_field_index(name), pa.field(name, pa.list_(pa.string())))
    res_table = pa.Table.from_pylist(rows, schema=schema)

    for table, name in ((comp_table, "components"), (res_table, "resources")):
        target = write(table, name)
        print(f"{target.relative_to(ROOT)}: {table.num_rows} rows, {table.num_columns} columns")


if __name__ == "__main__":
    main()
