# /// script
# requires-python = ">=3.12"
# dependencies = ["pyarrow>=21", "pyproj>=3.7", "shapely>=2.1"]
# ///
"""Write the STAC metadata, README.md, and AGENTS.md for every collection.

This script reads the files that the other tools wrote and describes them.
It adds an asset only when its file exists, and it measures each file for
file:size and file:checksum. Run it last:

    uv run tools/build_stac.py
"""
from __future__ import annotations

import hashlib
import json
import struct
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import shapely
from pyproj import Transformer

ROOT = Path(__file__).resolve().parent.parent
CAT = ROOT / "catalog"
PID = "cmnlpavw901h7k27vp7suhcnw"
API = ROOT / "sources" / "idovir" / PID / "api"
REPO = "https://github.com/yharby/idovir-oktagon"
PROJECT_URL = f"https://idovir.com/p/{PID}"
PORTOLAN = "https://schemas.portolan-sdi.org/portolan/v0.3.0/schema.json"
EXT = {
    "file": "https://stac-extensions.github.io/file/v2.1.0/schema.json",
    "table": "https://stac-extensions.github.io/table/v1.2.0/schema.json",
    "proj": "https://stac-extensions.github.io/projection/v2.0.0/schema.json",
    "processing": "https://stac-extensions.github.io/processing/v1.2.0/schema.json",
    "web-map-links": "https://stac-extensions.github.io/web-map-links/v1.3.0/schema.json",
}
GLB = "model/gltf-binary"
PARQUET = "application/vnd.apache.parquet"
LICENSE_LINK = {
    "rel": "license",
    "href": "https://rightsstatements.org/vocab/CNE/1.0/",
    "type": "text/html",
    "title": "Copyright Not Evaluated. IDOVIR shows no license for these models.",
}
PROVIDERS = [
    {
        "name": "7reasons GmbH",
        "description": "3D artists named as authors of the models in IDOVIR.",
        "url": "https://www.7reasons.net/",
        "roles": ["producer"],
    },
    {
        "name": "IDOVIR",
        "description": "Infrastructure for Documentation of Virtual Reconstructions. It stores the paradata and converts each upload to GLB.",
        "url": "https://idovir.com/",
        "roles": ["processor"],
    },
    {
        "name": "Portolan 3D proof of concept",
        "description": "Converted the IDOVIR models to the candidate cloud-native 3D formats.",
        "url": REPO,
        "roles": ["processor", "host"],
    },
]


# --- helpers -----------------------------------------------------------------

def checksum(path: Path) -> str:
    """sha2-256 multihash: code 0x12, length 0x20, then the digest."""
    return "1220" + hashlib.sha256(path.read_bytes()).hexdigest()


def asset(path: Path, base: Path, **fields) -> dict:
    out = {"href": "./" + path.relative_to(base).as_posix(), **fields}
    out["file:size"] = path.stat().st_size
    out["file:checksum"] = checksum(path)
    return out


BUCKET = "https://bucket.idovir.com/"
MEDIA = json.loads((ROOT / "sources" / "idovir" / PID / "media_manifest.json").read_text())


def remote(href: str | None, **fields) -> dict | None:
    """An asset that points into the IDOVIR bucket.

    tools/fetch_idovir.py downloads every bucket file and records its size and
    sha256. Those values describe the bytes the href serves, so the asset can
    carry them.
    """
    if not href:
        return None
    out = {"href": href, **fields}
    rec = MEDIA.get(href.removeprefix(BUCKET)) if href.startswith(BUCKET) else None
    if rec and rec.get("status") == 200:
        out["file:size"] = rec["bytes"]
        out["file:checksum"] = "1220" + rec["sha256"]
    return out


def write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def text(value: dict | None) -> str | None:
    if not value:
        return None
    return (value.get("en") or value.get("de") or "").strip() or None


def load(rel: str):
    return json.loads((API / rel).read_text())


def glb_bounds(path: Path) -> tuple[list[float], list[float]]:
    """Min and max of every POSITION accessor in a GLB, in the model frame."""
    data = path.read_bytes()
    (length,) = struct.unpack("<I", data[12:16])
    doc = json.loads(data[20:20 + length])
    acc = [doc["accessors"][p["attributes"]["POSITION"]]
           for m in doc["meshes"] for p in m["primitives"]]
    lo = [min(a["min"][i] for a in acc) for i in range(3)]
    hi = [max(a["max"][i] for a in acc) for i in range(3)]
    return lo, hi


def glb_triangles(path: Path) -> int:
    data = path.read_bytes()
    (length,) = struct.unpack("<I", data[12:16])
    doc = json.loads(data[20:20 + length])
    total = 0
    for mesh in doc["meshes"]:
        for prim in mesh["primitives"]:
            if prim.get("mode", 4) == 4 and "indices" in prim:
                total += doc["accessors"][prim["indices"]]["count"] // 3
    return total


PLACE = json.loads((ROOT / "tools" / "placement.json").read_text())
# The glTF frame is an east-north-up frame on the WGS 84 ellipsoid at the
# anchor. tools/build_3dtiles.py and tools/build_geoparquet.py use the same
# frame. A plain offset on the UTM grid would turn the model by the grid
# convergence (about 0.21 degrees here).
_A = PLACE["anchor"]
ENU_TO_LLH = Transformer.from_pipeline(
    "+proj=pipeline "
    f"+step +inv +proj=topocentric +ellps=WGS84 +lon_0={_A['lon']} +lat_0={_A['lat']} "
    f"+h_0={PLACE['ground']['ellipsoidal_height_m']} "
    "+step +inv +proj=cart +ellps=WGS84 "
    "+step +proj=unitconvert +xy_in=rad +xy_out=deg"
)
UTM_TO_WGS84 = Transformer.from_crs("EPSG:32635", "EPSG:4326", always_xy=True)


def model_bbox(lo: list[float], hi: list[float]) -> list[float]:
    """3D WGS84 bbox of a model box.

    STAC takes the bbox from GeoJSON, and RFC 7946 section 4 gives the third
    coordinate as height above the WGS 84 ellipsoid. So the heights here are
    ellipsoidal, not EGM2008.
    """
    # glTF +x is east, -z is north, +y is up (tools/placement.json).
    corners = [(x, -z, y) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    lons, lats, hs = ENU_TO_LLH.transform(*zip(*corners))
    return [round(min(lons), 8), round(min(lats), 8), round(min(hs), 3),
            round(max(lons), 8), round(max(lats), 8), round(max(hs), 3)]


def bbox_polygon(b: list[float]) -> dict:
    w, s, e, n = b[0], b[1], b[3], b[4]
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def footprints() -> dict[str, dict]:
    """part_id -> GeoJSON footprint in WGS84, from the footprint GeoParquet."""
    path = CAT / "oktagon-footprints" / "oktagon_footprints.parquet"
    if not path.exists():
        return {}
    meta = json.loads(pq.read_schema(path).metadata[b"geo"])
    col = meta["primary_column"]
    # tools/build_geoparquet.py writes the footprints in EPSG:32635.
    crs = meta["columns"][col]["crs"]
    if crs.get("id", {}).get("code") != 32635:
        raise SystemExit(f"unexpected footprint CRS: {crs.get('id')}")
    out = {}
    for row in pq.read_table(path, columns=["part_id", col]).to_pylist():
        # A relief part has a footprint with tens of thousands of vertices. An
        # item geometry is for search, so a 5 cm tolerance is enough. The
        # GeoParquet keeps the full footprint.
        utm = shapely.simplify(shapely.from_wkb(row[col]), 0.05, preserve_topology=True)
        geom = shapely.transform(utm,
                                 lambda xy: np.column_stack(UTM_TO_WGS84.transform(xy[:, 0], xy[:, 1])))
        geom = shapely.make_valid(shapely.transform(geom, lambda xy: np.round(xy, 8)),
                                 method="structure", keep_collapsed=False)
        out[row["part_id"]] = json.loads(shapely.to_geojson(geom))
    return out


def doc_links() -> list[dict]:
    return [
        {"rel": "describedby", "href": "./README.md", "type": "text/markdown", "title": "Human-readable documentation"},
        {"rel": "agents", "href": "./AGENTS.md", "type": "text/markdown", "title": "Guidance for AI agents"},
    ]


def via() -> dict:
    return {"rel": "via", "href": PROJECT_URL, "type": "text/html", "title": "Octagon project in IDOVIR"}


def table_columns(path: Path, descriptions: dict[str, str]) -> list[dict]:
    schema = pq.read_schema(path)
    cols = []
    for field in schema:
        col = {"name": field.name, "type": str(field.type)}
        if field.name in descriptions:
            col["description"] = descriptions[field.name]
        cols.append(col)
    return cols


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --- the 3D collection -------------------------------------------------------

# Collection-level 3D assets. Each converter writes one of these files. The
# script adds an asset only when the file exists.
COLLECTION_3D_ASSETS = [
    ("tileset", "3dtiles/tileset.json", "application/json", ["data", "visual"],
     "3D Tiles 1.1 tileset, whole building",
     "OGC 3D Tiles 1.1 tileset of the whole building. It refines from level of detail 2 to 0 and points to the item GLB files, so it copies no geometry. No IANA media type exists for a tileset, so the type is plain JSON."),
    ("tileset-components", "3dtiles/components.json", "application/json", ["data", "visual"],
     "3D Tiles 1.1 tileset, components",
     "The 13 components as separate tiles, each with three levels of detail. Load it instead of the building tileset, not with it, because both cover the same place."),
    ("tileset-unassigned", "3dtiles/unassigned.json", "application/json", ["data", "visual"],
     "3D Tiles 1.1 tileset, earlier bull frieze upload",
     "The earlier upload of the bull frieze (IDOVIR resource 34). It covers the same place as the bull frieze component."),
    ("tileset-schema", "3dtiles/schema.json", "application/json", ["metadata"],
     "3D Tiles metadata schema",
     "The 3D Tiles 1.1 metadata schema that the three tilesets share. It holds the IDOVIR ids and the plausibility scale."),
    ("cityjson", "oktagon.city.json", "application/city+json", ["data"],
     "CityJSON 2.0",
     "The building and its parts as CityJSON 2.0 objects in EPSG:32635, with geometry at several levels of detail and the IDOVIR paradata as attributes."),
    ("cityjsonseq", "oktagon.city.jsonl", "application/city+json-seq", ["data"],
     "CityJSONSeq",
     "The CityJSON content as a CityJSON Text Sequence, one feature per line."),
    ("flatcitybuf", "oktagon.fcb", "application/octet-stream", ["data"],
     "FlatCityBuf",
     "The CityJSON content as FlatCityBuf, with a spatial index and an attribute index for HTTP range reads. No media type is registered for FlatCityBuf."),
    ("mesh-geoparquet", "oktagon_mesh.parquet", PARQUET, ["data"],
     "Triangle mesh as GeoParquet",
     "Every model at every level of detail as MULTIPOLYGON Z triangles in EPSG:32635 with EGM2008 heights. Textures are not kept."),
    ("copc-sample", "oktagon_sample.copc.laz", "application/vnd.laszip+copc", ["data"],
     "Synthetic point cloud sample (COPC)",
     "Points sampled from the surface of the full building mesh. This is a synthetic sample made to test the COPC path, not a laser scan."),
]


def evaluation(variant_id: str | None) -> dict:
    if not variant_id:
        return {}
    path = API / "evaluation_variant" / f"{variant_id}.json"
    if not path.exists():
        return {}
    out = {}
    for group in json.loads(path.read_text()).get("evaluations", []):
        key = group["group"]["id"].removeprefix(f"{PID}_")
        items = group.get("evalItems") or []
        if items:
            item = max(items, key=lambda i: i.get("count", 0))
            out[key] = {"value": item.get("ratingValue"), "label": text(item.get("label"))}
    return out


def work_state(part: dict) -> dict | None:
    if not part.get("work_state_id"):
        return None
    for path in API.glob(f"subprojects/*/nodes/{part['node_id']}/variants/{part['variant_id']}/workStates.json"):
        for state in json.loads(path.read_text()):
            if state["id"] == part["work_state_id"]:
                return state
    return None


def evidence(part: dict, resources: dict[str, dict]) -> list[dict]:
    """The source resources that the part's work state cites."""
    if not part.get("work_state_id"):
        return []
    out = []
    for res in resources.values():
        for use in res["used_in"]:
            if use["work_state_id"] == part["work_state_id"] and use["is_source"]:
                out.append(res)
    return sorted(out, key=lambda r: r["ref_number"])


# A 3D Tiles style (3D Tiles Styling language). CesiumJS evaluates a style on
# glTF content with no feature IDs without a feature (Model.applyColorAndShow
# in @cesium/engine 26.7.0), so an expression cannot read content metadata.
# The default style therefore draws each model with its own textures. The
# folder is not "styles/", because tools/publish.py serves JSON there as a
# MapLibre style.
TILES_STYLE = {"show": "true"}


def build_3d(parts: list[dict], resources: dict[str, dict], project: dict, buildings: list[dict]) -> dict:
    base = CAT / "oktagon-3d"
    write_json(base / "styles-3dtiles" / "textured.json", TILES_STYLE)
    shapes = footprints()
    items, boxes, dates = [], [], []
    for part in parts:
        pid = part["id"]
        idir = base / pid
        lo, hi = glb_bounds(ROOT / f"staging/mesh/{pid}_lod0.glb")
        bbox = model_bbox(lo, hi)
        boxes.append(bbox)
        res = resources[part["resource_id"]]
        state = work_state(part)
        when = (state or {}).get("date") or res["created_at"]
        dates.append(when)
        props = {
            "title": part["title"],
            "description": text((state or {}).get("argumentation")) or res["description_en"] or part["title"],
            "datetime": when,
            "created": res["created_at"],
            "updated": res["updated_at"],
            "proj:code": "EPSG:32635",
            "idovir:kind": part["kind"],
            "idovir:node_id": part["node_id"],
            "idovir:variant_id": part["variant_id"],
            "idovir:work_state_id": part["work_state_id"],
            "idovir:resource_id": part["resource_id"],
            "idovir:ref_number": part["resource_ref"],
            "idovir:original_format": part["original_format"],
            "idovir:plausibility": evaluation(part["variant_id"]),
        }
        if part["kind"] == "building" and buildings:
            props["idovir:inception_edtf"] = buildings[0].get("inceptionEdtfDate")
            props["idovir:demolition_edtf"] = next(
                (b["demolitionEdtfDate"] for b in buildings if b.get("demolitionEdtfDate")), None)
        props = {k: v for k, v in props.items() if v not in (None, {}, [])}

        assets = {}
        for n, (label, roles) in enumerate([("full mesh", ["data"]),
                                             ("about 25 percent of the triangles", ["data"]),
                                             ("about 5 percent of the triangles", ["data", "visual"])]):
            f = idir / f"{pid}_lod{n}.glb"
            if f.exists():
                assets[f"lod{n}"] = asset(
                    f, idir, type=GLB, roles=roles, title=f"GLB, level of detail {n}",
                    description=f"Level of detail {n}, {label} ({glb_triangles(ROOT / f'staging/mesh/{pid}_lod{n}.glb'):,} triangles). Draco-compressed, Y-up, metres, origin at the anchor in tools/placement.json.")
        if (idir / "thumbnail.png").exists():
            assets["thumbnail"] = asset(idir / "thumbnail.png", idir, type="image/png", roles=["thumbnail"],
                                        title="Thumbnail", description="Workbench render of level of detail 1.")
        src_glb = remote(part["glb_url"], type=GLB, roles=["source"], title="GLB from IDOVIR",
                         description="The GLB that IDOVIR converted from the upload. Its textures are separate files beside it.")
        src_zip = remote(res["original_url"], type="application/zip", roles=["source"], title="Original upload",
                         description=f"The file the authors uploaded to IDOVIR ({part['original_format']} with textures, zipped).")
        render = remote(res["web_url"], type="image/jpeg", roles=["overview"], title="IDOVIR render",
                        description="The render that IDOVIR shows for this model.")
        for key, value in (("source-glb", src_glb), ("source-upload", src_zip), ("idovir-render", render)):
            if value:
                assets[key] = value
        for ev in evidence(part, resources):
            href = ev["web_url"]
            if not href:
                continue
            assets[f"evidence-{ev['ref_number']}"] = remote(
                href, type=ev["mime_type"] or "application/octet-stream",
                roles=["metadata"],
                title=f"Evidence {ev['ref_number']}, {ev['title_en'] or ev['source_type'] or 'untitled'}",
                description=f"A source that the reconstruction cites ({ev['source_type'] or 'type not set'}). Stored in IDOVIR.",
            )

        geometry = shapes.get(pid) or bbox_polygon(bbox)
        item = {
            "type": "Feature",
            "stac_version": "1.1.0",
            "stac_extensions": [EXT["file"], EXT["proj"]],
            "id": pid,
            "geometry": geometry,
            "bbox": bbox,
            "properties": props,
            "links": [
                {"rel": "root", "href": "../../catalog.json", "type": "application/json"},
                {"rel": "parent", "href": "../collection.json", "type": "application/json"},
                {"rel": "collection", "href": "../collection.json", "type": "application/json"},
                {"rel": "via", "href": PROJECT_URL, "type": "text/html", "title": "Octagon project in IDOVIR"},
            ],
            "assets": assets,
            "collection": "oktagon-3d",
        }
        write_json(idir / f"{pid}.json", item)
        items.append(item)

    ext = [min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
           max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes)]
    building = next(i for i in items if i["id"] == "octagon")
    pkg_item = adopt_cityparquet(base, ext, building["geometry"], building["properties"]["datetime"])
    item_links = [{"rel": "item", "href": f"./{i['id']}/{i['id']}.json", "type": "application/geo+json",
                   "title": i["properties"]["title"]} for i in items]
    if pkg_item:
        item_links.append({"rel": "item", "href": "./oktagon.cityparquet/metadata.json",
                           "type": "application/geo+json", "title": pkg_item["properties"]["title"]})
    coll_assets = {}
    for key, rel, mtype, roles, title, desc in COLLECTION_3D_ASSETS:
        f = base / rel
        if f.is_file():
            coll_assets[key] = asset(f, base, type=mtype, roles=roles, title=title, description=desc)
    if "mesh-geoparquet" in coll_assets:
        coll_assets["mesh-geoparquet"]["table:columns"] = table_columns(base / "oktagon_mesh.parquet", MESH_COLUMNS)
    if "tileset" in coll_assets:
        coll_assets["style-textured"] = asset(
            base / "styles-3dtiles" / "textured.json", base, type="application/json",
            roles=["style", "default"], title="Model textures (3D Tiles style)",
            description="A 3D Tiles Styling document for the tilesets. It shows every model with its own materials and textures.")
    coll_assets["thumbnail"] = asset(base / "thumbnail.png", base, type="image/png", roles=["thumbnail"],
                                     title="Thumbnail", description="Workbench render of the whole building at level of detail 1.")
    coll = {
        "type": "Collection",
        "stac_version": "1.1.0",
        "stac_extensions": [PORTOLAN, EXT["file"], EXT["proj"], EXT["table"]],
        "id": "oktagon-3d",
        "title": "Octagon of Ephesus, 3D reconstruction models",
        "description": (
            "The 3D reconstruction of the Octagon, a Roman tomb monument on the Curetes Street in Ephesus, "
            "as documented in IDOVIR. One item for the whole building, one for each reconstructed component, "
            "and one for an earlier upload of the bull frieze. Each model is published at three levels of detail, "
            "and the collection holds the same geometry in each candidate cloud-native 3D format."
        ),
        "license": "other",
        "keywords": ["3d", "reconstruction", "cultural heritage", "ephesus", "paradata", "idovir"],
        "providers": PROVIDERS,
        "extent": {
            "spatial": {"bbox": [ext]},
            "temporal": {"interval": [[min(dates), max(dates)]]},
        },
        "summaries": {"idovir:kind": sorted({p["kind"] for p in parts})},
        "assets": coll_assets,
        "links": [
            {"rel": "root", "href": "../catalog.json", "type": "application/json"},
            {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
            *item_links,
            via(), LICENSE_LINK, *doc_links(),
        ],
        "updated": now(),
    }
    write_json(base / "collection.json", coll)
    return coll


IDOVIR_ID_COLUMNS = {
    "part_id": "The model item id in collection oktagon-3d.",
    "title": "Title of the model.",
    "kind": "building, component, or unassigned. See idovir:kind in oktagon-3d.",
    "idovir_project_id": "IDOVIR project id.",
    "idovir_node_id": "IDOVIR node id of the part. Null for a model that no node shows.",
    "idovir_parent_node_id": "IDOVIR id of the parent node.",
    "idovir_variant_id": "IDOVIR variant id.",
    "idovir_work_state_id": "IDOVIR work state id. Joins to components.work_state_id.",
    "idovir_resource_id": "IDOVIR resource id of the model. Joins to resources.resource_id.",
    "idovir_media_id": "IDOVIR media id of the model file.",
    "idovir_resource_ref": "Reference number of the model resource in the IDOVIR project.",
}
MESH_COLUMNS = {
    **IDOVIR_ID_COLUMNS,
    "lod": "Level of detail, 0 (full mesh) to 2. The same levels as the item GLB assets.",
    "primitive": "Name of the glTF mesh primitive that the triangles come from.",
    "material": "Name of the glTF material of the primitive.",
    "textured": "True when the material has a base colour texture. The texture is not in this file.",
    "base_color": "glTF base colour factor of the material, RGBA from 0 to 1.",
    "chunk": "Index of the chunk in the primitive. A chunk holds at most 5,000 triangles.",
    "triangle_count": "Number of triangles in the row.",
    "geometry": "The triangles as MULTIPOLYGON Z, one polygon per triangle. EPSG:32635 with EGM2008 heights.",
    "bbox": "Bounding box of the row in EPSG:32635, with zmin and zmax. The GeoParquet covering column.",
}
FOOTPRINT_COLUMNS = {
    **IDOVIR_ID_COLUMNS,
    "z_min": "Lowest point of the full mesh, metres above EGM2008.",
    "z_max": "Highest point of the full mesh, metres above EGM2008.",
    "height": "z_max minus z_min, in metres.",
    "area_m2": "Area of the footprint in square metres, in EPSG:32635.",
    "source_lod": "Level of detail the footprint comes from. 0 for every row.",
    "geometry": "Union of the full-mesh triangles projected to the ground, in EPSG:32635.",
    "bbox": "Bounding box of the footprint in EPSG:32635. The GeoParquet covering column.",
}


# --- the CityParquet package item ---------------------------------------------

CITYPARQUET_LOD = {"1_2": "the extruded footprint block (CityJSON LOD 1.2)",
                   "3_1": "level of detail 2, about 5 percent of the triangles (CityJSON LOD 3.1)",
                   "3_2": "level of detail 1, about 25 percent of the triangles (CityJSON LOD 3.2)",
                   "3_3": "level of detail 0, the full mesh (CityJSON LOD 3.3)"}


def cityparquet_column(name: str) -> str | None:
    fixed = {
        "id": "CityJSON city object id. Equals the item id in oktagon-3d.",
        "feature_id": "Id of the CityJSONFeature that holds the object.",
        "object_type": "CityGML 3.0 class of the object.",
        "parents": "Ids of the parent objects.",
        "children": "Ids of the child objects.",
        "children_roles": "Roles of the child objects. Empty here.",
        "address": "Address of the object. Empty here.",
        "bbox": "Bounding box of the object in EPSG:32635 with EGM2008 heights.",
        "implicit_geometry": "Implicit geometry. Empty here.",
        "other": "CityJSON members with no column of their own, as JSON.",
        "argumentation": "The authors' argument for the part, from IDOVIR.",
        "height_reference": "The vertical datum of the coordinates, as text. No format field states it.",
        "source": "Where the object comes from.",
        "source_model_url": "URL of the GLB in the IDOVIR bucket.",
        "source_original_url": "URL of the original upload in the IDOVIR bucket.",
        "title": "Title of the model.",
        "variant_name": "IDOVIR variant name.",
        "work_state_name": "IDOVIR work state name.",
    }
    if name in fixed:
        return fixed[name]
    for prefix, what in (("geometry_properties_lod", "Geometry type and semantic surfaces for "),
                         ("geometry_lod", "WKB geometry of "), ("material_lod", "Material index per face for "),
                         ("texture_lod", "Texture index and UV per face for ")):
        if name.startswith(prefix):
            return what + CITYPARQUET_LOD[name.removeprefix(prefix)] + "."
    if name.startswith("rating_"):
        return "IDOVIR plausibility rating, " + name.removeprefix("rating_").replace("_", " ") + "."
    if name.startswith("idovir_"):
        return IDOVIR_ID_COLUMNS.get(name, "IDOVIR " + name.removeprefix("idovir_").replace("_", " ") + ".")
    return None


def adopt_cityparquet(base: Path, item_bbox: list[float], geometry: dict, when: str) -> dict | None:
    """Make the STAC item inside the CityParquet package a Portolan item.

    The DuckDB cityjson extension writes metadata.json, a STAC 1.0.0 item with
    no links, null geometry, and Projection v1.1.0. rashid walks the catalog
    tree, so an unlinked item fails the structural checks. This function keeps
    the city3d and cityparquet fields and adds what a Portolan item needs.
    """
    pkg = base / "oktagon.cityparquet"
    path = pkg / "metadata.json"
    if not path.exists():
        return None
    doc = json.loads(path.read_text())
    props = {k: v for k, v in doc["properties"].items() if k.startswith(("city3d:", "cityparquet:", "proj:"))}
    props.pop("proj:epsg", None)
    # The writer lists the CityGML 3.0 class GenericOccupiedSpace. The
    # stac-city3d v0.2.0 schema takes CityJSON class names only, and the
    # CityJSON class of this object is GenericCityObject.
    props["city3d:co_types"] = sorted({"GenericCityObject" if t == "GenericOccupiedSpace" else t
                                       for t in props.get("city3d:co_types", [])})
    # The writer lists attribute names as strings. stac-city3d v0.2.0 takes
    # objects with a name and a type, so the build reads the type from the
    # Parquet schema.
    arrow_types = {f.name: str(f.type) for f in pq.read_schema(pkg / "building.parquet")}

    def city3d_type(arrow: str) -> str:
        if arrow.startswith(("int", "uint", "float", "double", "decimal")):
            return "Number"
        if arrow == "bool":
            return "Boolean"
        if arrow.startswith(("date", "timestamp")):
            return "Date"
        if arrow.startswith(("list", "large_list")):
            return "Array"
        if arrow.startswith(("struct", "map")):
            return "Object"
        return "String"

    props["city3d:attributes"] = [
        a if isinstance(a, dict) else {
            "name": a, "type": city3d_type(arrow_types.get(a, "string")),
            **({"description": d} if (d := cityparquet_column(a)) else {}),
        }
        for a in props.get("city3d:attributes", [])
    ]
    descriptions = {
        "building.parquet": ("CityParquet, building objects", ["data"],
                             "One row per city object, the Building and its 13 BuildingParts. One geometry column per level of detail, with textures and materials."),
        "generics.parquet": ("CityParquet, generic objects", ["data"],
                             "The earlier bull frieze upload, which has no place in the building hierarchy."),
        "materials.parquet": ("CityParquet, materials", ["metadata"], "The material table that the object files refer to."),
        "textures.parquet": ("CityParquet, textures", ["metadata"],
                             "The texture table that the object files refer to. The JPEG files are in ../cityjson-appearance/."),
    }
    assets = {}
    for name, (title, roles, desc) in descriptions.items():
        f = pkg / name
        a = asset(f, pkg, type=PARQUET, roles=roles, title=title, description=desc)
        if "data" in roles:
            a["table:columns"] = [
                {"name": c["name"], "type": c["type"], **({"description": d} if (d := cityparquet_column(c["name"])) else {})}
                for c in table_columns(f, {})
            ]
        assets[name.removesuffix(".parquet")] = a
    item = {
        "type": "Feature",
        "stac_version": "1.1.0",
        "stac_extensions": [doc_ext for doc_ext in doc["stac_extensions"] if "city3d" in doc_ext]
        + [EXT["proj"], EXT["file"], EXT["table"]],
        "id": "oktagon-cityparquet",
        "geometry": geometry,
        "bbox": item_bbox,
        "properties": {
            "title": "Octagon of Ephesus as CityParquet",
            "description": "The CityJSON content as a CityParquet v0.1.0-draft package from the DuckDB cityjson extension v0.5.0. The extension wrote this item, and tools/build_stac.py added the fields a Portolan item needs.",
            "datetime": when,
            "proj:code": "EPSG:32635",
            **props,
        },
        "links": [
            {"rel": "root", "href": "../../catalog.json", "type": "application/json"},
            {"rel": "parent", "href": "../collection.json", "type": "application/json"},
            {"rel": "collection", "href": "../collection.json", "type": "application/json"},
            via(),
        ],
        "assets": assets,
        "collection": "oktagon-3d",
    }
    write_json(path, item)
    return item


# --- the footprint collection ------------------------------------------------

def build_footprints(ext3d: list[float], dates: list) -> dict | None:
    base = CAT / "oktagon-footprints"
    data = base / "oktagon_footprints.parquet"
    if not data.exists():
        return None
    assets = {"data": asset(data, base, type=PARQUET, roles=["data"], title="Footprints (GeoParquet)",
                            description="One 2D footprint per model in EPSG:32635, the union of its full-mesh triangles projected to the ground. z_min and z_max are EGM2008 heights.")}
    for key, rel, mtype, roles, title, desc in [
        ("visual", "oktagon_footprints.pmtiles", "application/vnd.pmtiles", ["visual"], "Footprints (PMTiles)",
         "Vector tiles of the footprints for web maps, zoom 14 to 22, layer oktagon_footprints."),
        ("style-default", "styles/oktagon_footprints.json", "application/vnd.mapbox.style+json", ["style", "default"],
         "Footprints by kind", "MapLibre GL style. It fills the whole building and outlines each component."),
        ("thumbnail", "thumbnail.png", "image/png", ["thumbnail"], "Thumbnail",
         "The footprints drawn with the default style."),
    ]:
        if (base / rel).exists():
            assets[key] = asset(base / rel, base, type=mtype, roles=roles, title=title, description=desc)
    coll = {
        "type": "Collection",
        "stac_version": "1.1.0",
        "stac_extensions": [PORTOLAN, EXT["file"], EXT["table"], EXT["web-map-links"]],
        "id": "oktagon-footprints",
        "title": "Octagon of Ephesus, 2D footprints of the 3D models",
        "description": "The ground footprint of each Octagon model, derived from its full mesh. It gives the 3D collection a 2D layer that any web map can draw.",
        "license": "other",
        "keywords": ["footprint", "reconstruction", "ephesus", "idovir"],
        "providers": PROVIDERS,
        "extent": {"spatial": {"bbox": [[ext3d[0], ext3d[1], ext3d[3], ext3d[4]]]},
                   "temporal": {"interval": [[min(dates), max(dates)]]}},
        "table:columns": table_columns(data, FOOTPRINT_COLUMNS),
        "table:row_count": pq.read_metadata(data).num_rows,
        "assets": assets,
        "links": [
            {"rel": "root", "href": "../catalog.json", "type": "application/json"},
            {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
            {"rel": "pmtiles", "href": "./oktagon_footprints.pmtiles", "type": "application/vnd.pmtiles",
             "title": "Footprints (PMTiles)", "pmtiles:layers": ["oktagon_footprints"]},
            via(), LICENSE_LINK, *doc_links(),
        ],
        "updated": now(),
    }
    write_json(base / "collection.json", coll)
    return coll


# --- the tabular collections -------------------------------------------------

COMPONENT_COLUMNS = {
    "node_id": "IDOVIR node id. A node is one part of the reconstruction tree. The root node is the whole building.",
    "parent_node_id": "IDOVIR id of the parent node. Null for the root node.",
    "depth": "Depth in the tree. 0 is the whole building, 1 is a component.",
    "is_default_variant": "True when this variant is the one IDOVIR shows by default for the node.",
    "variant_id": "IDOVIR variant id. A variant is one proposal for how a part looked.",
    "variant_name": "Variant name as the authors wrote it, for example 7R Coloumn.",
    "work_state_id": "IDOVIR work state id. A work state is one step of work on a variant.",
    "work_state_name": "Work state name.",
    "work_state_date": "Date the work state was saved in IDOVIR, ISO 8601.",
    "argumentation_en": "The authors' argument for this part, in English.",
    "argumentation_de": "The authors' argument for this part, in German, when given.",
    "source_count": "Number of sources the work state cites.",
    "part_id": "The model item id in collection oktagon-3d. Null when the work state shows no model.",
    "model_resource_id": "IDOVIR resource id of the model. Joins to resources.resource_id.",
}
for group in ("geometry", "surface", "coloring"):
    COMPONENT_COLUMNS[f"rating_{group}_value"] = f"IDOVIR plausibility rating for {group}, 0 (not handed down) to 4 (completely handed down)."
    COMPONENT_COLUMNS[f"rating_{group}_label"] = f"English label of the {group} rating."

RESOURCE_COLUMNS = {
    "resource_id": "IDOVIR resource id. Joins to components.model_resource_id.",
    "ref_number": "Reference number of the resource inside the IDOVIR project.",
    "title_en": "Title in English.",
    "title_de": "Title in German.",
    "description_en": "Description in English.",
    "description_de": "Description in German.",
    "edtf_date": "Date of the resource in EDTF, as IDOVIR stores it.",
    "min_date": "Earliest instant of edtf_date.",
    "max_date": "Latest instant of edtf_date.",
    "url": "External page for the resource, when given.",
    "copyright": "Copyright holder as recorded in IDOVIR.",
    "license": "License code as recorded in IDOVIR. Null for most resources.",
    "source_type": "IDOVIR source type, for example photograph or surveyDrawing.",
    "source_category": "IDOVIR source category.",
    "source_terms": "IDOVIR terminology terms assigned to the resource.",
    "tags": "IDOVIR tags, for example source or image.",
    "authors": "Names of the authors.",
    "legal_clearance": "IDOVIR legal clearance flag.",
    "file_available": "False when IDOVIR replaces the file with a legal-clearance placeholder.",
    "mime_type": "Media type of the stored file.",
    "byte_size": "Size of the original upload in bytes.",
    "web_url": "URL of the web version of the file in the IDOVIR bucket. Null when the file is not available.",
    "original_url": "URL of the original upload in the IDOVIR bucket. Null when the file is not available.",
    "thumbnail_url": "URL of the large thumbnail in the IDOVIR bucket.",
    "glb_url": "URL of the GLB that IDOVIR converted, for model resources.",
    "model_original_format": "Format of the uploaded model, for example obj.",
    "part_id": "The model item id in collection oktagon-3d, for model resources.",
    "archive": "Archive that holds the original, when given.",
    "doi": "DOI of the resource, when given.",
    "signature": "Archive signature or shelf mark, when given.",
    "publication": "Bibliographic reference of the publication that holds the resource, when given.",
    "notes": "Free-text notes from the authors.",
    "is_public": "IDOVIR public flag. True for every row, because the anonymous API returns only public resources.",
    "width": "Width of the stored image in pixels, for images.",
    "height": "Height of the stored image in pixels, for images.",
    "created_at": "Date the resource was added to IDOVIR, ISO 8601.",
    "updated_at": "Date the resource record last changed in IDOVIR, ISO 8601.",
    "used_in": "The work states that use the resource, with the IDOVIR evidence fields (analogy type, state of preservation, level of detail, chronological position).",
}


def build_table(name: str, title: str, description: str, columns: dict, ext3d: list[float], dates: list) -> dict:
    base = CAT / f"oktagon-{name}"
    data = base / f"{name}.parquet"
    coll = {
        "type": "Collection",
        "stac_version": "1.1.0",
        "stac_extensions": [PORTOLAN, EXT["file"], EXT["table"]],
        "id": f"oktagon-{name}",
        "title": title,
        "description": description,
        "license": "other",
        "keywords": ["paradata", "reconstruction", "ephesus", "idovir", "tabular"],
        "providers": PROVIDERS,
        "extent": {"spatial": {"bbox": [[ext3d[0], ext3d[1], ext3d[3], ext3d[4]]]},
                   "temporal": {"interval": [[min(dates), max(dates)]]}},
        "table:columns": table_columns(data, columns),
        "table:row_count": pq.read_metadata(data).num_rows,
        "assets": {"data": asset(data, base, type=PARQUET, roles=["data"], title=f"{title} (Parquet)",
                                 description=description)},
        "links": [
            {"rel": "root", "href": "../catalog.json", "type": "application/json"},
            {"rel": "parent", "href": "../catalog.json", "type": "application/json"},
            via(), LICENSE_LINK, *doc_links(),
        ],
        "updated": now(),
    }
    write_json(base / "collection.json", coll)
    return coll


# --- the root catalog --------------------------------------------------------

def build_root(collections: list[dict]) -> None:
    path = CAT / "catalog.json"
    doc = json.loads(path.read_text())
    doc["stac_extensions"] = [PORTOLAN]
    doc["id"] = "idovir-oktagon"
    doc["title"] = "Octagon of Ephesus, IDOVIR reconstruction"
    doc["description"] = (
        "A git-backed Portolan catalog of one IDOVIR reconstruction project, the Octagon in Ephesus. "
        "It holds the 3D models at three levels of detail in each candidate cloud-native 3D format, their "
        "footprints, and the IDOVIR paradata. It is a proof of concept for adding 3D to the Portolan specification."
    )
    keep = [l for l in doc["links"] if l["rel"] in ("root", "describedby", "agents")]
    doc["links"] = keep + [
        {"rel": "child", "href": f"./{c['id']}/collection.json", "type": "application/json", "title": c["title"]}
        for c in collections
    ] + [
        {"rel": "vcs", "href": REPO, "title": "Source repository"},
        {"rel": "issues", "href": f"{REPO}/issues", "title": "Issue tracker"},
        {"rel": "via", "href": PROJECT_URL, "type": "text/html", "title": "Octagon project in IDOVIR"},
    ]
    doc["updated"] = now()
    write_json(path, doc)


# --- README.md and AGENTS.md -------------------------------------------------

LICENSE_TEXT = (
    "The license is `other`. IDOVIR shows no license for the 3D models, so the catalog links "
    "[Copyright Not Evaluated](https://rightsstatements.org/vocab/CNE/1.0/). The rights stay with "
    "7reasons GmbH and the project authors. Ten source resources carry CC-BY-NC-ND in IDOVIR. "
    "The `license` column of oktagon-resources gives the value for each resource. "
    "Ask the rights holders before you reuse the models outside research."
)
PROVENANCE_TEXT = (
    f"This catalog is a mirror. The producer is 7reasons GmbH, who modelled the Octagon for the "
    f"[IDOVIR project]({PROJECT_URL}). IDOVIR stores the uploads, converts them to GLB, and holds the paradata. "
    f"The tools in [{REPO.removeprefix('https://github.com/')}]({REPO}) read the public IDOVIR API "
    "(`https://api.idovir.com`) and the IDOVIR file bucket, then derive every file here. "
    "There is no sync schedule. The `updated` field gives the date of the last build."
)
NO_DATA_TEXT = (
    "The data files are not in the git repository and are not hosted yet, because the models have no license. "
    "To make them, clone the repository and run the build in the repository README."
)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return str(n)


def asset_table(assets: dict) -> str:
    rows = ["| Asset | Title | Media type | Size |", "|---|---|---|---|"]
    for key, a in assets.items():
        size = human_size(a["file:size"]) if "file:size" in a else ""
        rows.append(f"| `{key}` | {a.get('title', '')} | `{a['type']}` | {size} |")
    return "\n".join(rows)


COLLECTION_NOTES = {
    "oktagon-3d": {
        "readme": """## Items

Each item is one model. `idovir:kind` says what the model is:

- `building` is the whole Octagon, IDOVIR resource 66 (`Oktagon2026_1.glb`). No IDOVIR work state shows it.
- `component` is one part of the reconstruction tree, for example the columns or the roof.
- `unassigned` is an earlier upload of the bull frieze, resource 34. No work state uses it.

Each model item has three GLB levels of detail (`lod0`, `lod1`, `lod2`), a thumbnail, and links to the IDOVIR originals.

One more item, `oktagon-cityparquet`, is the STAC item that the DuckDB cityjson extension writes into the CityParquet package.
The build adds the links and fields that a Portolan item needs. Its assets are the four Parquet files of the package.
The `evidence-*` assets point to the photos, drawings, and publications that the work state cites.

## Placement

IDOVIR stores the models in a local frame with no georeference. The build places every model at one anchor:

- longitude 27.341462, latitude 37.938736 (WGS84)
- ground height 17.23 m above EGM2008, from the Copernicus GLO-30 DSM (ellipsoidal height 54.52 m)
- EPSG:32635 easting 530004.418, northing 4199072.657
- glTF axes, east is +x, north is -z, up is +y, units are metres
- heading 0. IDOVIR records no rotation, so the true orientation of the monument is not known.

The item bboxes come from this placement. Treat them as approximate to a few metres.
Their heights are ellipsoidal (WGS 84), as GeoJSON requires, so the ground is at 54.52 m in a bbox.

## Formats

The collection-level assets hold the same geometry in each candidate cloud-native 3D format.
`docs/format-comparison.md` in the repository compares them.
""",
        "agents": """## How to use this collection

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
""",
    },
    "oktagon-footprints": {
        "readme": """## Contents

One row per model in oktagon-3d, with the 2D footprint of its full mesh and its height range.
The footprints inherit the placement of oktagon-3d, so they are approximate to a few metres.
""",
        "agents": """## How to use this collection

- Join `part_id` to the item ids of oktagon-3d.
- Use the PMTiles asset for a web map and the GeoParquet for analysis.
""",
    },
    "oktagon-components": {
        "readme": """## Contents

One row per IDOVIR work state. The root row (`depth` 0) is the whole building. The other rows are its components.
Each row holds the argument the authors wrote, the number of sources they cite, and the IDOVIR plausibility rating.

The rating scale comes from IDOVIR. 0 means the feature is not handed down and 4 means it is completely handed down.
""",
        "agents": """## How to use this collection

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
""",
    },
    "oktagon-resources": {
        "readme": """## Contents

One row per public resource in the IDOVIR project: photos, drawings, publications, renders, and 3D models.
The `*_url` columns point to the files in the IDOVIR bucket. The catalog links to them and does not copy them.

IDOVIR hides 12 resources behind a legal-clearance placeholder. For those rows `file_available` is false and the URL columns are null.
""",
        "agents": """## How to use this collection

- `used_in` is a list of structs. Each struct is one work state that uses the resource, with the IDOVIR evidence fields.
- `part_id` is set for model resources and matches the item ids of oktagon-3d.
- Filter on `file_available` before you fetch a URL.

## Caveats

- Six resources have the type `laserScanOfArchitecturalRemains`, but the files are images, not point clouds.
- The date columns hold upload or publication dates. IDOVIR stores no ancient dating for these resources.
- 49 of 59 rows have no `license`. Do not assume a license from the catalog-level value.
""",
    },
}


def write_docs(coll: dict) -> None:
    base = CAT / coll["id"]
    notes = COLLECTION_NOTES.get(coll["id"], {})
    b = coll["extent"]["spatial"]["bbox"][0]
    readme = f"""# {coll['title']}

{coll['description']}

{notes.get('readme', '')}
## Assets

{asset_table(coll['assets'])}

{NO_DATA_TEXT}

## License

{LICENSE_TEXT}

## Provenance

{PROVENANCE_TEXT}

## Extent

- Bounding box (WGS84) {b[0]}, {b[1]} to {b[-3] if len(b) == 6 else b[2]}, {b[-2] if len(b) == 6 else b[3]}
- Time {coll['extent']['temporal']['interval'][0][0]} to {coll['extent']['temporal']['interval'][0][1]}. These are IDOVIR record dates.
"""
    agents = f"""# {coll['id']}, notes for agents

{notes.get('agents', '')}
## Provenance

{PROVENANCE_TEXT}

## License

{LICENSE_TEXT}
"""
    (base / "README.md").write_text(readme.replace("\n\n\n", "\n\n"))
    (base / "AGENTS.md").write_text(agents.replace("\n\n\n", "\n\n"))


def write_root_docs(collections: list[dict]) -> None:
    rows = ["| Collection | What it holds | Data |", "|---|---|---|"]
    for c in collections:
        n_items = sum(1 for l in c["links"] if l["rel"] == "item")
        data = [k for k, a in c["assets"].items() if "data" in a["roles"]]
        what = f"{n_items} items, " if n_items else ""
        rows.append(f"| [`{c['id']}`](./{c['id']}/README.md) | {c['title']} | {what}{', '.join(f'`{d}`' for d in data) or 'item assets'} |")
    table = "\n".join(rows)
    readme = f"""# Octagon of Ephesus, IDOVIR reconstruction

The Octagon is a Roman tomb monument on the Curetes Street in Ephesus. Its marble base still stands.
The authors date the column capitals and the entablature to the late 1st century BCE.
[IDOVIR]({PROJECT_URL}) documents a 3D reconstruction of the monument by 7reasons GmbH, with the sources and the argument for each part.

This catalog holds that reconstruction in cloud-native formats. It is a proof of concept for adding 3D data to the
[Portolan specification](https://github.com/portolan-sdi/portolan-spec).

## What is here

{table}

The 3D models are at three levels of detail, in GLB and in each candidate cloud-native 3D format.
The two tables hold the IDOVIR paradata: the reconstruction tree, the authors' arguments, the plausibility ratings, and the sources.

{NO_DATA_TEXT}

## License

{LICENSE_TEXT}

## Provenance

{PROVENANCE_TEXT}

## Access

Build the catalog, then query the tables from the `catalog/` directory with DuckDB:

```sql
SELECT part_id, variant_name, source_count, rating_geometry_value
FROM 'oktagon-components/components.parquet'
ORDER BY depth, part_id;
```
"""
    agents = f"""# Octagon of Ephesus, notes for agents

Every claim in this file is quoted from IDOVIR or measured from the data.

## What this catalog holds

{table}

The catalog is not hosted. Read it from a local build. The repository is {REPO}.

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
"""
    (CAT / "README.md").write_text(readme)
    (CAT / "AGENTS.md").write_text(agents)


def main() -> None:
    parts = json.loads((ROOT / "staging" / "parts.json").read_text())["parts"]
    project = load("project.json")
    buildings = load("building_objects.json")
    resources = {r["resource_id"]: r for r in pq.read_table(CAT / "oktagon-resources" / "resources.parquet").to_pylist()}
    coll3d = build_3d(parts, resources, project, buildings)
    ext3d = coll3d["extent"]["spatial"]["bbox"][0]
    dates = coll3d["extent"]["temporal"]["interval"][0]
    out = [coll3d]
    fp = build_footprints(ext3d, dates)
    if fp:
        out.append(fp)
    out.append(build_table(
        "components", "Octagon of Ephesus, reconstruction components",
        "One row for each IDOVIR work state of the Octagon reconstruction: the part, the authors' argument, the number of cited sources, and the plausibility ratings for geometry, surface, and coloring.",
        COMPONENT_COLUMNS, ext3d, dates))
    out.append(build_table(
        "resources", "Octagon of Ephesus, IDOVIR resources",
        "One row for each resource in the IDOVIR project: photos, drawings, publications, renders, and models, with links to the files IDOVIR serves and the work states that cite them.",
        RESOURCE_COLUMNS, ext3d, dates))
    build_root(out)
    for c in out:
        write_docs(c)
    write_root_docs(out)
    for c in out:
        print(f"{c['id']:22} assets {len(c.get('assets', {})):2}  items {sum(1 for l in c['links'] if l['rel'] == 'item')}")


if __name__ == "__main__":
    main()
