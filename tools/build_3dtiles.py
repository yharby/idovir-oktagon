# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "numpy>=2.1",
#   "scipy>=1.14",
#   "pyproj>=3.7",
# ]
# ///
"""Build a 3D Tiles 1.1 tileset for the Oktagon models.

The script writes these files under catalog/oktagon-3d/3dtiles/:

  tileset.json     the whole building. LOD2 -> LOD1 -> LOD0, REPLACE refinement.
  components.json  the 13 components. Each component has its own LOD chain.
  unassigned.json  the earlier upload that IDOVIR does not link to a node.
  schema.json      the 3D Tiles 1.1 metadata schema. The three tilesets use it.

The tile content is the published Draco GLB files in catalog/oktagon-3d/<id>/.
The tilesets point to them with relative URIs. The script does not copy them.

The script reads three inputs:

  staging/parts.json                the part registry
  tools/placement.json              the one placement for every format
  staging/mesh/<id>_lod{0,1,2}.glb  the uncompressed meshes, for error measures

Run it from the repository root:  uv run tools/build_3dtiles.py
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
from pyproj import Geod, Transformer
from scipy.spatial import cKDTree

ROOT = Path(__file__).resolve().parent.parent
PROJECT_ID = "cmnlpavw901h7k27vp7suhcnw"
API = ROOT / "sources" / "idovir" / PROJECT_ID / "api"
PUBLISHED = ROOT / "catalog" / "oktagon-3d"
OUT = PUBLISHED / "3dtiles"
MESH = ROOT / "staging" / "mesh"
REPORTS = ROOT / "staging" / "reports"
LODS = (2, 1, 0)

# The surface sampler puts about one point per SAMPLE_SPACING_M square.
# MAX_SAMPLES limits the memory for the largest mesh.
SAMPLE_SPACING_M = 0.01
MAX_SAMPLES = 4_000_000
SEED = 20261215

# WGS 84 ellipsoid constants.
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)

# glTF is y-up. 3D Tiles 1.1 rotates glTF content to z-up before it applies
# the tile transforms. The rotation maps glTF (x, y, z) to tile (x, -z, y).
# Source: 3D Tiles 1.1, section "glTF transforms" (y-up to z-up).
Y_UP_TO_Z_UP = np.array(
    [
        [1.0, 0.0, 0.0],
        [0.0, 0.0, -1.0],
        [0.0, 1.0, 0.0],
    ]
)

# IDOVIR plausibility values. The names are short identifiers. The
# description of each enum value holds the label from rating_groups.json.
RATING_NAMES = {
    0: "HYPOTHETICAL",
    1: "LITTLE",
    2: "SOME",
    3: "MUCH",
    4: "COMPLETE",
}
RATING_GROUPS = ("geometry", "surface", "coloring")


# --------------------------------------------------------------------------
# Geodesy
# --------------------------------------------------------------------------


def geodetic_to_ecef(lon_deg: float, lat_deg: float, h: float) -> np.ndarray:
    """Return the ECEF position of a WGS 84 geodetic point, in metres."""
    lon = math.radians(lon_deg)
    lat = math.radians(lat_deg)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * math.sin(lat) ** 2)
    return np.array(
        [
            (n + h) * math.cos(lat) * math.cos(lon),
            (n + h) * math.cos(lat) * math.sin(lon),
            (n * (1.0 - WGS84_E2) + h) * math.sin(lat),
        ]
    )


def enu_to_ecef_matrix(lon_deg: float, lat_deg: float, h: float) -> np.ndarray:
    """Return the 4x4 matrix that maps local east-north-up to ECEF."""
    lon = math.radians(lon_deg)
    lat = math.radians(lat_deg)
    east = np.array([-math.sin(lon), math.cos(lon), 0.0])
    north = np.array(
        [
            -math.sin(lat) * math.cos(lon),
            -math.sin(lat) * math.sin(lon),
            math.cos(lat),
        ]
    )
    up = np.array(
        [
            math.cos(lat) * math.cos(lon),
            math.cos(lat) * math.sin(lon),
            math.sin(lat),
        ]
    )
    m = np.eye(4)
    m[:3, 0] = east
    m[:3, 1] = north
    m[:3, 2] = up
    m[:3, 3] = geodetic_to_ecef(lon_deg, lat_deg, h)
    return m


def check_placement(placement: dict, enu: np.ndarray) -> dict:
    """Map test points from glTF space to ECEF and back to geodetic.

    The function uses PROJ as an independent check of the matrix. It stops
    the build when a test point lands more than 1 mm from its expected place.
    """
    anchor = placement["anchor"]
    h0 = placement["ground"]["ellipsoidal_height_m"]
    to_geodetic = Transformer.from_crs("EPSG:4978", "EPSG:4979", always_xy=True)
    to_ecef = Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)
    geod = Geod(ellps="WGS84")
    tests = {
        "origin": [0.0, 0.0, 0.0],
        "up_10m": [0.0, 10.0, 0.0],
        "north_10m": [0.0, 0.0, -10.0],
        "east_10m": [10.0, 0.0, 0.0],
    }
    out: dict = {}
    proj_anchor = np.array(to_ecef.transform(anchor["lon"], anchor["lat"], h0))
    own_anchor = enu[:3, 3]
    out["anchor_ecef_m"] = [round(float(v), 4) for v in own_anchor]
    out["anchor_ecef_vs_proj_m"] = round(
        float(np.linalg.norm(own_anchor - proj_anchor)), 6
    )
    if out["anchor_ecef_vs_proj_m"] > 0.001:
        sys.exit(f"Anchor ECEF differs from PROJ by {out['anchor_ecef_vs_proj_m']} m")
    for name, gltf_point in tests.items():
        tile_point = Y_UP_TO_Z_UP @ np.array(gltf_point)
        ecef = enu @ np.append(tile_point, 1.0)
        lon, lat, h = to_geodetic.transform(*ecef[:3])
        # The geodesic from the anchor gives the horizontal offset. North has
        # azimuth 0 degrees and east has azimuth 90 degrees.
        az, _, dist = geod.inv(anchor["lon"], anchor["lat"], lon, lat)
        out[name] = {
            "gltf_xyz": gltf_point,
            "ecef_m": [round(float(v), 4) for v in ecef[:3]],
            "lon": round(lon, 9),
            "lat": round(lat, 9),
            "ellipsoidal_height_m": round(h, 4),
            "horizontal_distance_m": round(dist, 4),
            "azimuth_deg": round(az % 360.0, 4) if dist > 0.001 else None,
            "height_above_anchor_m": round(h - h0, 4),
        }
    up = out["up_10m"]
    if abs(up["height_above_anchor_m"] - 10.0) > 0.001:
        sys.exit("A point 10 m up in glTF space is not 10 m above the anchor")
    north = out["north_10m"]
    if (
        abs(north["horizontal_distance_m"] - 10.0) > 0.001
        or min(north["azimuth_deg"], 360 - north["azimuth_deg"]) > 0.01
    ):
        sys.exit("glTF -z does not point north")
    east = out["east_10m"]
    if (
        abs(east["horizontal_distance_m"] - 10.0) > 0.001
        or abs(east["azimuth_deg"] - 90.0) > 0.01
    ):
        sys.exit("glTF +x does not point east")
    return out


# --------------------------------------------------------------------------
# GLB reading
# --------------------------------------------------------------------------


def read_glb(path: Path) -> tuple[dict, bytes]:
    """Return the JSON chunk and the BIN chunk of a GLB file."""
    data = path.read_bytes()
    magic, version, _ = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2:
        sys.exit(f"{path} is not a glTF 2.0 binary")
    json_len, _ = struct.unpack_from("<II", data, 12)
    gltf = json.loads(data[20 : 20 + json_len])
    rest = 20 + json_len
    binary = b""
    if rest < len(data):
        bin_len, _ = struct.unpack_from("<II", data, rest)
        binary = data[rest + 8 : rest + 8 + bin_len]
    return gltf, binary


def node_matrix(node: dict) -> np.ndarray:
    """Return the local 4x4 matrix of a glTF node."""
    if "matrix" in node:
        return np.array(node["matrix"], dtype=float).reshape(4, 4).T
    t = np.array(node.get("translation", [0.0, 0.0, 0.0]))
    x, y, z, w = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = np.array(node.get("scale", [1.0, 1.0, 1.0]))
    r = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    m = np.eye(4)
    m[:3, :3] = r * s
    m[:3, 3] = t
    return m


def mesh_instances(gltf: dict):
    """Yield (mesh index, world matrix) for each mesh in the default scene."""
    scene = gltf["scenes"][gltf.get("scene", 0)]
    stack = [(i, np.eye(4)) for i in scene["nodes"]]
    while stack:
        index, parent = stack.pop()
        node = gltf["nodes"][index]
        world = parent @ node_matrix(node)
        if "mesh" in node:
            yield node["mesh"], world
        stack.extend((c, world) for c in node.get("children", []))


COMPONENT_DTYPES = {
    5120: "i1",
    5121: "u1",
    5122: "<i2",
    5123: "<u2",
    5125: "<u4",
    5126: "<f4",
}
TYPE_SIZES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_accessor(gltf: dict, binary: bytes, index: int) -> np.ndarray:
    """Return the data of an uncompressed accessor as a 2D array."""
    acc = gltf["accessors"][index]
    view = gltf["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(COMPONENT_DTYPES[acc["componentType"]])
    width = TYPE_SIZES[acc["type"]]
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = view.get("byteStride", dtype.itemsize * width)
    raw = np.frombuffer(
        binary,
        dtype=np.uint8,
        count=stride * (acc["count"] - 1) + dtype.itemsize * width,
        offset=start,
    )
    arr = np.lib.stride_tricks.as_strided(
        raw.view(np.uint8),
        shape=(acc["count"], width * dtype.itemsize),
        strides=(stride, 1),
    )
    return np.ascontiguousarray(arr).view(dtype).reshape(acc["count"], width)


def content_bounds(gltf: dict) -> tuple[np.ndarray, np.ndarray]:
    """Return the min and max corner of all POSITION accessors in tile space.

    The function reads the accessor min and max. glTF requires them for
    POSITION, and they stay valid when Draco compresses the data. The function
    transforms the 8 corners of each accessor box by the node world matrix.
    Then it applies the y-up to z-up rotation.
    """
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for mesh_index, world in mesh_instances(gltf):
        for prim in gltf["meshes"][mesh_index]["primitives"]:
            acc = gltf["accessors"][prim["attributes"]["POSITION"]]
            a, b = np.array(acc["min"]), np.array(acc["max"])
            corners = np.array(
                [
                    [x, y, z, 1.0]
                    for x in (a[0], b[0])
                    for y in (a[1], b[1])
                    for z in (a[2], b[2])
                ]
            )
            pts = (world @ corners.T).T[:, :3] @ Y_UP_TO_Z_UP.T
            lo = np.minimum(lo, pts.min(axis=0))
            hi = np.maximum(hi, pts.max(axis=0))
    return lo, hi


def triangle_count(gltf: dict) -> int:
    """Count the triangles of all mode 4 primitives in the default scene."""
    total = 0
    for mesh_index, _ in mesh_instances(gltf):
        for prim in gltf["meshes"][mesh_index]["primitives"]:
            if prim.get("mode", 4) != 4:
                continue
            if "indices" in prim:
                total += gltf["accessors"][prim["indices"]]["count"] // 3
            else:
                total += gltf["accessors"][prim["attributes"]["POSITION"]]["count"] // 3
    return total


def triangles(path: Path) -> np.ndarray:
    """Return all mode 4 triangles of an uncompressed GLB as an (n, 3, 3) array.

    The line primitives (the "_edges" meshes) have no surface. The function
    skips them.
    """
    gltf, binary = read_glb(path)
    if "KHR_draco_mesh_compression" in gltf.get("extensionsUsed", []):
        sys.exit(
            f"{path} is Draco-compressed. The error measure needs the staging GLB."
        )
    out = []
    for mesh_index, world in mesh_instances(gltf):
        for prim in gltf["meshes"][mesh_index]["primitives"]:
            if prim.get("mode", 4) != 4:
                continue
            pos = read_accessor(gltf, binary, prim["attributes"]["POSITION"]).astype(
                np.float64
            )
            pos = (np.c_[pos, np.ones(len(pos))] @ world.T)[:, :3]
            if "indices" in prim:
                idx = (
                    read_accessor(gltf, binary, prim["indices"])
                    .reshape(-1)
                    .astype(np.int64)
                )
            else:
                idx = np.arange(len(pos))
            out.append(pos[idx.reshape(-1, 3)])
    return np.concatenate(out) if out else np.zeros((0, 3, 3))


# --------------------------------------------------------------------------
# Geometric error
# --------------------------------------------------------------------------


def sample_surface(
    tris: np.ndarray, rng: np.random.Generator
) -> tuple[np.ndarray, float]:
    """Return points on the mesh surface and the mean spacing between them.

    The points are the vertices plus random points. The random points have a
    uniform density per square metre of surface.
    """
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    area = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    total = float(area.sum())
    n = int(min(MAX_SAMPLES, max(10_000, total / SAMPLE_SPACING_M**2)))
    pick = rng.choice(len(tris), size=n, p=area / total)
    u = rng.random(n)
    v = rng.random(n)
    flip = u + v > 1.0
    u[flip] = 1.0 - u[flip]
    v[flip] = 1.0 - v[flip]
    pts = tris[pick, 0] + u[:, None] * e1[pick] + v[:, None] * e2[pick]
    verts = np.unique(tris.reshape(-1, 3), axis=0)
    cloud = np.concatenate([verts, pts])
    return cloud, math.sqrt(total / len(cloud))


def surface_distance(
    fine: np.ndarray, coarse: np.ndarray, rng: np.random.Generator
) -> dict:
    """Return an estimate of the Hausdorff distance between two meshes.

    The function samples both surfaces. Then it finds, for each sample on one
    mesh, the nearest sample on the other mesh. It does this in both
    directions. The estimate is high by about one sample spacing at most.
    """
    a, spacing_a = sample_surface(fine, rng)
    b, spacing_b = sample_surface(coarse, rng)
    d_ab, _ = cKDTree(b).query(a, workers=-1)
    d_ba, _ = cKDTree(a).query(b, workers=-1)
    both = np.concatenate([d_ab, d_ba])
    return {
        "hausdorff_m": round(float(both.max()), 4),
        "p99_m": round(float(np.percentile(both, 99)), 4),
        "mean_m": round(float(both.mean()), 4),
        "coarse_to_fine_max_m": round(float(d_ba.max()), 4),
        "fine_to_coarse_max_m": round(float(d_ab.max()), 4),
        "sample_spacing_m": round(max(spacing_a, spacing_b), 4),
        "samples": int(len(a) + len(b)),
    }


# --------------------------------------------------------------------------
# Tileset assembly
# --------------------------------------------------------------------------


def box(lo: np.ndarray, hi: np.ndarray, pad: float = 0.0) -> list[float]:
    """Return a 3D Tiles box (center and 3 half axes) for an axis-aligned box.

    The function rounds the values to 0.1 mm. It rounds each half axis up and
    adds 0.1 mm, so the rounded box always encloses the exact box. Use pad to
    grow the box more. A tile box must enclose its content box and the boxes of
    its children.
    """
    c = np.round((lo + hi) / 2.0, 4)
    h = np.maximum(np.abs(hi - c), np.abs(c - lo)) + pad
    h = np.ceil(h * 1e4) / 1e4 + 1e-4
    vals = [c[0], c[1], c[2], h[0], 0, 0, 0, h[1], 0, 0, 0, h[2]]
    return [round(float(v), 4) for v in vals]


def ratings(variant_id: str | None) -> dict:
    """Return the plausibility rating per group for one IDOVIR variant."""
    if not variant_id:
        return {}
    path = API / "evaluation_variant" / f"{variant_id}.json"
    if not path.exists():
        return {}
    out = {}
    for ev in json.loads(path.read_text())["evaluations"]:
        group = ev["group"]["id"].split("_", 1)[1]
        items = ev["evalItems"]
        # The tileset holds one value per group. Skip a group with no single value.
        if group in RATING_GROUPS and len(items) == 1:
            out[f"rating_{group}"] = RATING_NAMES[items[0]["ratingValue"]]
    return out


def build_schema() -> dict:
    """Return the 3D Tiles 1.1 metadata schema."""
    groups = json.loads((API / "rating_groups.json").read_text())
    labels = {r["value"]: r["label"]["en"] for r in groups[0]["evaluationRatings"]}
    for g in groups[1:]:
        other = {r["value"]: r["label"]["en"] for r in g["evaluationRatings"]}
        if other != labels:
            sys.exit(
                "The IDOVIR rating groups use different scales. One enum does not fit."
            )
    rating_prop = {
        "type": "ENUM",
        "enumType": "plausibility",
    }

    def s(desc: str, required: bool = False) -> dict:
        return {"type": "STRING", "description": desc, "required": required}

    return {
        "id": "idovir_oktagon",
        "name": "IDOVIR Oktagon 3D Tiles metadata",
        "description": "IDOVIR identifiers, levels of detail, and plausibility ratings for the Oktagon models.",
        "version": "0.1.0",
        "enums": {
            "plausibility": {
                "description": "IDOVIR plausibility scale. The same scale applies to each rating group.",
                "valueType": "UINT8",
                "values": [
                    {"name": RATING_NAMES[v], "value": v, "description": labels[v]}
                    for v in sorted(RATING_NAMES)
                ],
            },
            "part_kind": {
                "description": "The role of a model in the IDOVIR project.",
                "values": [
                    {
                        "name": "BUILDING",
                        "value": 0,
                        "description": "The complete building model",
                    },
                    {
                        "name": "COMPONENT",
                        "value": 1,
                        "description": "A component node under the building",
                    },
                    {
                        "name": "UNASSIGNED",
                        "value": 2,
                        "description": "A model that IDOVIR does not link to a node",
                    },
                ],
            },
        },
        "classes": {
            "project": {
                "description": "The IDOVIR project and the placement of its models.",
                "properties": {
                    "project_id": s("IDOVIR project id", True),
                    "project_title": {
                        **s("IDOVIR project title", True),
                        "semantic": "NAME",
                    },
                    "crs": {
                        **s("Geocentric CRS of the tileset", True),
                        "semantic": "TILESET_CRS_GEOCENTRIC",
                    },
                    "anchor_lon": {
                        "type": "SCALAR",
                        "componentType": "FLOAT64",
                        "description": "Anchor longitude, WGS 84 degrees",
                        "required": True,
                    },
                    "anchor_lat": {
                        "type": "SCALAR",
                        "componentType": "FLOAT64",
                        "description": "Anchor latitude, WGS 84 degrees",
                        "required": True,
                    },
                    "anchor_ellipsoidal_height": {
                        "type": "SCALAR",
                        "componentType": "FLOAT64",
                        "description": "Height of the model base (glTF y = 0) above the WGS 84 ellipsoid, metres",
                        "required": True,
                    },
                    "placement_caveat": s("Known limits of the placement"),
                },
            },
            "model_lod": {
                "description": "One level of detail of one IDOVIR model.",
                "properties": {
                    "part_id": {
                        **s("Part id in staging/parts.json and in the catalog", True),
                        "semantic": "ID",
                    },
                    "title": {**s("Part title from IDOVIR", True), "semantic": "NAME"},
                    "kind": {"type": "ENUM", "enumType": "part_kind", "required": True},
                    "node_id": s("IDOVIR node id"),
                    "variant_id": s("IDOVIR variant id"),
                    "work_state_id": s("IDOVIR work state id"),
                    "resource_id": s("IDOVIR resource id of the model file", True),
                    "lod": {
                        "type": "SCALAR",
                        "componentType": "UINT8",
                        "required": True,
                        "description": "Level of detail. 0 is the full mesh. 1 keeps about 25 percent of the triangles. 2 keeps about 5 percent.",
                    },
                    "triangle_count": {
                        "type": "SCALAR",
                        "componentType": "UINT32",
                        "required": True,
                        "description": "Number of triangles in the content",
                    },
                    "hausdorff_to_lod0": {
                        "type": "SCALAR",
                        "componentType": "FLOAT32",
                        "required": True,
                        "description": "Estimated Hausdorff distance from this level to LOD0, metres",
                    },
                    "rating_geometry": {
                        **rating_prop,
                        "description": "IDOVIR plausibility of the geometry",
                    },
                    "rating_surface": {
                        **rating_prop,
                        "description": "IDOVIR plausibility of the surface structure",
                    },
                    "rating_coloring": {
                        **rating_prop,
                        "description": "IDOVIR plausibility of the coloring",
                    },
                },
            },
        },
    }


def part_chain(part: dict, facts: dict) -> dict:
    """Return the LOD2 -> LOD1 -> LOD0 tile chain for one part."""
    pid = part["id"]
    f = facts[pid]
    lo = np.min([f["lods"][n]["lo"] for n in LODS], axis=0)
    hi = np.max([f["lods"][n]["hi"] for n in LODS], axis=0)
    # The 1 mm pad keeps each content box inside the tile box.
    tile_box = box(lo, hi, pad=0.001)
    child = None
    for n in reversed(LODS):
        lod = f["lods"][n]
        props = {
            "part_id": pid,
            "title": part["title"].strip(),
            "kind": part["kind"].upper(),
            "resource_id": part["resource_id"],
            "lod": n,
            "triangle_count": lod["triangles"],
            "hausdorff_to_lod0": lod["hausdorff_to_lod0"],
        }
        for key in ("node_id", "variant_id", "work_state_id"):
            if part.get(key):
                props[key] = part[key]
        props.update(ratings(part.get("variant_id")))
        tile = {
            "boundingVolume": {"box": tile_box},
            "geometricError": lod["geometric_error"],
            "refine": "REPLACE",
            "content": {
                # The content sits next to the part item, one folder up.
                "uri": f"../{pid}/{pid}_lod{n}.glb",
                "boundingVolume": {
                    "box": box(np.array(lod["lo"]), np.array(lod["hi"]))
                },
                "metadata": {"class": "model_lod", "properties": props},
            },
        }
        if child is not None:
            tile["children"] = [child]
        child = tile
    return child


def tileset_doc(
    root: dict, geometric_error: float, placement: dict, enu: np.ndarray
) -> dict:
    """Wrap a root tile in a tileset with the ENU transform and project metadata."""
    root = {
        "transform": [
            round(float(v), 6) if abs(v) > 1 else float(v) for v in enu.T.reshape(-1)
        ],
        **root,
    }
    return {
        "asset": {
            "version": "1.1",
            "generator": "idovir-oktagon tools/build_3dtiles.py",
        },
        "schemaUri": "schema.json",
        "metadata": {
            "class": "project",
            "properties": {
                "project_id": PROJECT_ID,
                "project_title": "Oktagon",
                # The root transform maps the local ENU frame to WGS 84 ECEF.
                "crs": "EPSG:4978",
                "anchor_lon": placement["anchor"]["lon"],
                "anchor_lat": placement["anchor"]["lat"],
                "anchor_ellipsoidal_height": placement["ground"][
                    "ellipsoidal_height_m"
                ],
                "placement_caveat": placement["ground"]["caveat"]
                + " Heading is assumed 0. "
                + placement["axes"]["$comment"],
            },
        },
        "geometricError": geometric_error,
        "root": root,
    }


def tool_version(cmd: list[str]) -> str:
    """Return the first output line of a version command."""
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"unavailable: {exc}"
    lines = [
        ln
        for ln in (res.stdout + res.stderr).splitlines()
        if ln and not ln.startswith(("npm warn", "objc"))
    ]
    return lines[-1].strip() if lines else "unknown"


def main() -> None:
    placement = json.loads((ROOT / "tools" / "placement.json").read_text())
    parts = json.loads((ROOT / "staging" / "parts.json").read_text())["parts"]
    anchor = placement["anchor"]
    h0 = placement["ground"]["ellipsoidal_height_m"]
    if placement["axes"]["heading_deg"] != 0 or placement["axes"]["north"] != "-z":
        sys.exit("This script supports heading 0 with north = -z only")

    enu = enu_to_ecef_matrix(anchor["lon"], anchor["lat"], h0)
    checks = check_placement(placement, enu)
    print(
        f"anchor ECEF {checks['anchor_ecef_m']}, PROJ difference {checks['anchor_ecef_vs_proj_m']} m"
    )

    rng = np.random.default_rng(SEED)
    facts: dict = {}
    for part in parts:
        pid = part["id"]
        entry: dict = {"lods": {}}
        lod0_tris = triangles(MESH / f"{pid}_lod0.glb")
        for n in LODS:
            gltf, _ = read_glb(PUBLISHED / pid / f"{pid}_lod{n}.glb")
            lo, hi = content_bounds(gltf)
            lod = {
                "lo": lo.tolist(),
                "hi": hi.tolist(),
                "triangles": triangle_count(gltf),
                "bytes": (PUBLISHED / pid / f"{pid}_lod{n}.glb").stat().st_size,
            }
            if n == 0:
                lod["error"] = None
                lod["hausdorff_to_lod0"] = 0.0
            else:
                lod["error"] = surface_distance(
                    lod0_tris, triangles(MESH / f"{pid}_lod{n}.glb"), rng
                )
                lod["hausdorff_to_lod0"] = lod["error"]["hausdorff_m"]
            entry["lods"][n] = lod
        # The geometric error of a tile is the error that a client accepts when
        # it draws this tile and not its children. LOD0 is the reference, so
        # its error is 0. LOD1 and LOD2 use the estimated Hausdorff distance to
        # LOD0. The value must not get smaller toward the root.
        entry["lods"][0]["geometric_error"] = 0.0
        e1 = entry["lods"][1]["hausdorff_to_lod0"]
        e2 = max(entry["lods"][2]["hausdorff_to_lod0"], e1)
        entry["lods"][1]["geometric_error"] = round(e1, 3)
        entry["lods"][2]["geometric_error"] = round(e2, 3)
        lo = np.min([entry["lods"][n]["lo"] for n in LODS], axis=0)
        hi = np.max([entry["lods"][n]["hi"] for n in LODS], axis=0)
        entry["lo"], entry["hi"] = lo.tolist(), hi.tolist()
        entry["diagonal_m"] = round(float(np.linalg.norm(hi - lo)), 3)
        facts[pid] = entry
        print(
            f"{pid}: diag {entry['diagonal_m']} m, "
            f"GE lod2 {entry['lods'][2]['geometric_error']} lod1 {entry['lods'][1]['geometric_error']}, "
            f"tris {[entry['lods'][n]['triangles'] for n in LODS]}"
        )

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "schema.json").write_text(json.dumps(build_schema(), indent=2) + "\n")

    by_kind: dict[str, list[dict]] = {}
    for part in parts:
        by_kind.setdefault(part["kind"], []).append(part)

    # tileset.json: the whole building. The tileset geometric error is the
    # error when the client draws nothing. The box diagonal is that error.
    building = by_kind["building"][0]
    root = part_chain(building, facts)
    building_ge = facts[building["id"]]["diagonal_m"]
    docs = {"tileset.json": tileset_doc(root, building_ge, placement, enu)}

    # components.json and unassigned.json: a root tile with no content and
    # ADD refinement. Each child is one part chain. The root box encloses all
    # children. The root error is the diagonal of the root box.
    for kind, name in (
        ("component", "components.json"),
        ("unassigned", "unassigned.json"),
    ):
        group = by_kind.get(kind, [])
        if not group:
            continue
        lo = np.min([facts[p["id"]]["lo"] for p in group], axis=0)
        hi = np.max([facts[p["id"]]["hi"] for p in group], axis=0)
        ge = round(float(np.linalg.norm(hi - lo)), 3)
        if len(group) == 1:
            root = part_chain(group[0], facts)
        else:
            root = {
                "boundingVolume": {"box": box(lo, hi, pad=0.002)},
                "geometricError": ge,
                "refine": "ADD",
                "children": [part_chain(p, facts) for p in group],
            }
        docs[name] = tileset_doc(root, ge, placement, enu)

    for name, doc in docs.items():
        (OUT / name).write_text(json.dumps(doc, indent=2) + "\n")
        print(f"wrote {OUT.relative_to(ROOT) / name}")

    write_facts(facts, checks, docs, parts)


def write_facts(facts: dict, checks: dict, docs: dict, parts: list[dict]) -> None:
    """Write the measured facts to staging/reports/3dtiles.json.

    The validator result is added later by the validation step in the report.
    The script keeps an existing "validator" entry.
    """
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / "3dtiles.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    tilesets = {name: (OUT / name).stat().st_size for name in docs}
    tilesets["schema.json"] = (OUT / "schema.json").stat().st_size
    per_lod = {
        f"lod{n}": sum(f["lods"][n]["bytes"] for f in facts.values()) for n in LODS
    }
    tris_per_lod = {
        f"lod{n}": sum(f["lods"][n]["triangles"] for f in facts.values()) for n in LODS
    }
    report = {
        "generated_by": "tools/build_3dtiles.py",
        "tool_versions": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "node": tool_version(["node", "--version"]),
            "3d-tiles-validator": tool_version(
                ["npx", "-y", "3d-tiles-validator@latest", "--version"]
            ),
            "3d-tiles-tools": "0.5.4 (npm view 3d-tiles-tools version; the CLI --version prints unknown)",
            "gltf-transform": "4.5.1 (GLB generator field and tools/build_lods.sh)",
            "cesium_viewer": "1.148.1 (npm view cesium version)",
        },
        "placement_check": checks,
        "files": {
            "tileset_json_files": len(docs),
            "tileset_json_bytes": tilesets,
            "content_files": sum(len(f["lods"]) for f in facts.values()),
            "content_bytes_total": sum(per_lod.values()),
            "content_bytes_per_lod": per_lod,
            "triangles_per_lod": tris_per_lod,
            "content_location": "catalog/oktagon-3d/<id>/<id>_lod<n>.glb, referenced as ../<id>/<id>_lod<n>.glb",
        },
        "geometric_error_method": (
            "LOD0 = 0. LOD1 and LOD2 = estimated symmetric Hausdorff distance to LOD0, from"
            " uniform surface samples and nearest-neighbour search (scipy cKDTree), both directions."
            " LOD2 is at least LOD1. Tileset and group roots = bounding box diagonal."
        ),
        "parts": {
            pid: {
                "diagonal_m": f["diagonal_m"],
                "box_min_tile_frame_m": [round(v, 4) for v in f["lo"]],
                "box_max_tile_frame_m": [round(v, 4) for v in f["hi"]],
                "kind": next(p["kind"] for p in parts if p["id"] == pid),
                "lods": {
                    f"lod{n}": {
                        "bytes": f["lods"][n]["bytes"],
                        "triangles": f["lods"][n]["triangles"],
                        "geometric_error_m": f["lods"][n]["geometric_error"],
                        "error_measure": f["lods"][n]["error"],
                    }
                    for n in LODS
                },
            }
            for pid, f in facts.items()
        },
        "tileset_geometric_error_m": {
            name: doc["geometricError"] for name, doc in docs.items()
        },
    }
    if "validator" in old:
        report["validator"] = old["validator"]
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
