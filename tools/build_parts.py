# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Build the parts registry that every converter reads.

One row per 3D model: the building as a whole, and each component that a
reconstruction work state shows. The registry joins the IDOVIR tree (node,
variant, work state) to the GLB that IDOVIR converted and to the original
upload. Converters read staging/parts.json and never walk the API dump.

    uv run tools/build_parts.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PID = "cmnlpavw901h7k27vp7suhcnw"
SRC = ROOT / "sources" / "idovir" / PID
BUCKET = "https://bucket.idovir.com"


def slug(text: str) -> str:
    text = re.sub(r"^7R\s+", "", text.strip())
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def text(value: dict | None) -> str | None:
    if not value:
        return None
    return value.get("en") or value.get("de") or None


def main() -> None:
    api = SRC / "api"
    project = json.loads((api / "project.json").read_text())
    resources = {r["id"]: r for r in json.loads((api / "resources.json").read_text())}
    parts = []
    root_node = None

    for sub_dir in sorted((api / "subprojects").iterdir()):
        nodes = json.loads((sub_dir / "nodes.json").read_text())
        for node in nodes:
            if node.get("parentId") is None:
                root_node = node["id"]
            nid = node["id"]
            variants = json.loads((sub_dir / "nodes" / nid / "variants.json").read_text())
            for variant in variants:
                vid = variant["id"]
                state_dir = sub_dir / "nodes" / nid / "variants" / vid / "workStates"
                for state_file in sorted(state_dir.glob("*/resources.json")):
                    wid = state_file.parent.name
                    for link in json.loads(state_file.read_text()):
                        if link["isSource"]:
                            continue
                        res = link["resource"]
                        media = res.get("media") or {}
                        model = media.get("model3d")
                        if not model:
                            continue
                        parts.append({
                            "id": slug(text(variant["name"]) or res["id"]),
                            "title": text(variant["name"]),
                            "kind": "component",
                            "node_id": nid,
                            "parent_node_id": node.get("parentId"),
                            "variant_id": vid,
                            "work_state_id": wid,
                            "resource_id": res["id"],
                            "resource_ref": res["refNumber"],
                            "media_id": media["id"],
                            "glb_path": model["gltfPath"],
                            "original_path": media.get("originalPath"),
                            "original_format": model.get("originalFormat"),
                            "scale_factor": model.get("scaleFactor"),
                            "render_path": media.get("path"),
                        })

    # A model that no work state shows is a project resource. The one titled
    # "Octagon" is the whole building. Any other is an earlier upload that a
    # later model replaced in the tree, so it keeps its own resource title.
    used = {p["resource_id"] for p in parts}
    for res in sorted(resources.values(), key=lambda r: r["refNumber"]):
        media = res.get("media") or {}
        model = media.get("model3d")
        if model and res["id"] not in used:
            title = text(res.get("title")) or res["id"]
            whole = title.strip().lower() == "octagon"
            entry = {
                "id": "octagon" if whole else f"{slug(title)}-ref{res['refNumber']}",
                "title": "Octagon, complete reconstruction" if whole else title,
                "kind": "building" if whole else "unassigned",
                "node_id": root_node if whole else None,
                "parent_node_id": None,
                "variant_id": None,
                "work_state_id": None,
                "resource_id": res["id"],
                "resource_ref": res["refNumber"],
                "media_id": media["id"],
                "glb_path": model["gltfPath"],
                "original_path": media.get("originalPath"),
                "original_format": model.get("originalFormat"),
                "scale_factor": model.get("scaleFactor"),
                "render_path": media.get("path"),
            }
            if whole:
                parts.insert(0, entry)
            else:
                parts.append(entry)

    ids = [p["id"] for p in parts]
    assert len(ids) == len(set(ids)), f"duplicate part ids: {ids}"
    for p in parts:
        p["glb_local"] = str((SRC / "media" / p["glb_path"]).relative_to(ROOT))
        p["glb_url"] = f"{BUCKET}/{p['glb_path']}"
        p["original_url"] = f"{BUCKET}/{p['original_path']}" if p["original_path"] else None
        assert (ROOT / p["glb_local"]).exists(), p["glb_local"]

    out = ROOT / "staging" / "parts.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "project_id": PID,
        "project_title": text(project["name"]),
        "parts": parts,
    }, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(parts)} parts -> {out.relative_to(ROOT)}")
    for p in parts:
        print(f"  {p['kind']:9} {p['id']:20} {p['glb_path']}")


if __name__ == "__main__":
    main()
