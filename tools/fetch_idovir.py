# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.28"]
# ///
"""Fetch one IDOVIR project, every API record and every media file, into sources/.

The IDOVIR public API serves public projects without a login. This script walks
the project tree (subprojects, nodes, variants, work states, resources) and the
project-level records (evaluation, ratings, findings, terminology), then
downloads each media file the API names.

IDOVIR replaces a file that has no legal clearance with a placeholder image.
This script records the metadata of such a resource and does not try to get
the file.

    uv run tools/fetch_idovir.py cmnlpavw901h7k27vp7suhcnw
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

import httpx

API = "https://api.idovir.com"
BUCKET = "https://bucket.idovir.com"
ROOT = Path(__file__).resolve().parent.parent
HEADERS = {"User-Agent": "portolan-idovir-poc/0.1"}
PLACEHOLDER_PREFIX = "assets/"


def get(client: httpx.Client, path: str, log: dict) -> object | None:
    resp = client.get(API + path)
    log[path] = resp.status_code
    if resp.status_code != 200:
        return None
    return resp.json()


def save(out: Path, name: str, doc: object) -> None:
    target = out / f"{name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


def media_paths(media: dict | None) -> set[str]:
    """Every bucket path that one media record names."""
    if not media:
        return set()
    keys = ("path", "originalPath", "thumbnailPathLg", "thumbnailPathMd",
            "iiifManifestPath", "iiifGeoreferencePath", "videoManifestPath")
    paths = {media[k] for k in keys if media.get(k)}
    model = media.get("model3d") or {}
    if model.get("gltfPath"):
        paths.add(model["gltfPath"])
    for view in model.get("views") or []:
        for k in ("thumbnailPathLg", "path"):
            if view.get(k):
                paths.add(view[k])
    return {p for p in paths if not p.startswith(PLACEHOLDER_PREFIX)}


def walk_media(doc: object, found: dict[str, dict]) -> None:
    """Collect every media record nested anywhere in an API response."""
    if isinstance(doc, dict):
        if "mimeType" in doc and "path" in doc and "id" in doc:
            found[doc["id"]] = doc
        for value in doc.values():
            walk_media(value, found)
    elif isinstance(doc, list):
        for value in doc:
            walk_media(value, found)


def fetch_file(client: httpx.Client, out: Path, rel: str) -> bytes | None:
    """Download one bucket file once. Return its bytes, or None on failure."""
    target = out / "media" / rel
    if not target.exists():
        resp = client.get(f"{BUCKET}/{rel}")
        if resp.status_code != 200:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(resp.content)
    return target.read_bytes()


def glb_image_uris(glb: bytes | None) -> list[str]:
    """The external image files a GLB names, read from its JSON chunk."""
    if not glb or glb[:4] != b"glTF":
        return []
    (length,) = struct.unpack("<I", glb[12:16])
    doc = json.loads(glb[20:20 + length])
    return [img["uri"] for img in doc.get("images", []) if img.get("uri")
            and not img["uri"].startswith("data:")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project_id")
    parser.add_argument("--no-media", action="store_true")
    args = parser.parse_args()

    pid = args.project_id
    out = ROOT / "sources" / "idovir" / pid
    api_dir = out / "api"
    log: dict[str, int] = {}

    with httpx.Client(headers=HEADERS, timeout=120, follow_redirects=True) as client:
        project = get(client, f"/projects/{pid}", log)
        if project is None:
            sys.exit(f"project {pid} is not readable without a login")
        save(api_dir, "project", project)

        project_level = {
            "geolocation": f"/projects/{pid}/geolocation",
            "resources": f"/projects/{pid}/resources",
            "resource_tags": f"/projects/{pid}/resourceTags",
            "resource_authors": f"/projects/{pid}/resourceAuthors",
            "overview_resources": f"/projects/{pid}/overview/resources",
            "overview_resources_grouped": f"/projects/{pid}/overview/resources/grouped",
            "findings": f"/projects/{pid}/findings",
            "custom_labels": f"/projects/{pid}/customLabels",
            "custom_cards": f"/projects/{pid}/customCards",
            "building_objects": f"/projects/{pid}/buildingObjects",
            "building_architects": f"/projects/{pid}/buildingArchitects",
            "institutions": f"/projects/{pid}/institutions",
            "rating_groups": f"/projects/{pid}/ratingGroups",
            "evaluation_variants": f"/projects/{pid}/evaluation/variants",
            "evaluation_nodes": f"/projects/{pid}/evaluation/nodes",
            "evaluation_sources": f"/projects/{pid}/evaluation/sources",
            "light_tables": f"/projects/{pid}/lightTables",
            "comments": f"/projects/{pid}/comments",
            "collection": f"/projects/{pid}/collection",
        }
        global_level = {
            "source_types": "/sourceTypes",
            "terminology_source_tree": "/terminology/source/tree",
            "terminology_source_attributes": "/terminology/source/attributes",
            "terminology_source_terms": "/terminology/source/terms",
        }
        for name, path in (project_level | global_level).items():
            doc = get(client, path, log)
            if doc is not None:
                save(api_dir, name, doc)

        for group in get(client, f"/projects/{pid}/ratingGroups", log) or []:
            gid = group["id"]
            doc = get(client, f"/projects/{pid}/ratingGroups/{gid}/evaluationRatings", log)
            if doc is not None:
                save(api_dir, f"rating_groups/{gid}", doc)

        subprojects = get(client, f"/projects/{pid}/subprojects", log) or []
        save(api_dir, "subprojects", subprojects)
        for sub in subprojects:
            sid = sub["id"]
            sdir = f"subprojects/{sid}"
            for name in ("areas", "timesteps", "geolocation", "buildingObjects"):
                doc = get(client, f"/projects/{pid}/subprojects/{sid}/{name}", log)
                if doc is not None:
                    save(api_dir, f"{sdir}/{name}", doc)
            nodes = get(client, f"/projects/{pid}/subprojects/{sid}/nodes", log) or []
            save(api_dir, f"{sdir}/nodes", nodes)
            for node in nodes:
                nid = node["id"]
                npath = f"/projects/{pid}/subprojects/{sid}/nodes/{nid}"
                ram = get(client, f"{npath}/ram", log)
                if ram is not None:
                    save(api_dir, f"{sdir}/nodes/{nid}/ram", ram)
                variants = get(client, f"{npath}/variants", log) or []
                save(api_dir, f"{sdir}/nodes/{nid}/variants", variants)
                for variant in variants:
                    vid = variant["id"]
                    ev = get(client, f"/projects/{pid}/evaluation/variants/{vid}", log)
                    if ev is not None:
                        save(api_dir, f"evaluation_variant/{vid}", ev)
                    states = get(client, f"{npath}/variants/{vid}/workStates", log) or []
                    save(api_dir, f"{sdir}/nodes/{nid}/variants/{vid}/workStates", states)
                    for state in states:
                        wid = state["id"]
                        res = get(client, f"{npath}/variants/{vid}/workStates/{wid}/resources", log)
                        if res is not None:
                            save(api_dir, f"{sdir}/nodes/{nid}/variants/{vid}/workStates/{wid}/resources", res)

        # Every media record the API returned, wherever it was nested.
        media: dict[str, dict] = {}
        for path in api_dir.rglob("*.json"):
            walk_media(json.loads(path.read_text()), media)
        save(api_dir, "media_index", media)
        save(out, "fetch_log", log)

        if args.no_media:
            return
        manifest = {}
        for record in media.values():
            paths = sorted(media_paths(record))
            # A GLB that IDOVIR converts keeps its textures as separate files
            # beside it. Read each GLB's JSON chunk and add the files it names.
            for rel in list(paths):
                if rel.endswith(".glb"):
                    glb = fetch_file(client, out, rel)
                    paths += [str(Path(rel).parent / uri) for uri in glb_image_uris(glb)]
            for rel in paths:
                target = out / "media" / rel
                if not target.exists():
                    resp = client.get(f"{BUCKET}/{rel}")
                    if resp.status_code != 200:
                        manifest[rel] = {"status": resp.status_code}
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(resp.content)
                data = target.read_bytes()
                manifest[rel] = {
                    "status": 200,
                    "media_id": record["id"],
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
        save(out, "media_manifest", manifest)
        ok = sum(1 for v in manifest.values() if v["status"] == 200)
        print(f"api calls {len(log)}, media records {len(media)}, files {ok}/{len(manifest)}")


if __name__ == "__main__":
    main()
