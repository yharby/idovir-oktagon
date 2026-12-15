# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "numpy>=2.1",
#   "pygltflib>=1.16",
#   "shapely>=2.0",
#   "orjson>=3.10",
#   "flatcitybuf>=0.4.2",
# ]
# ///
"""Build the CityJSON family of formats for the Oktagon catalog.

The script reads the LOD GLBs in staging/mesh/ and the IDOVIR records. It
writes these files to catalog/oktagon-3d/:

  oktagon.city.json        CityJSON 2.0, one Building with BuildingParts
  oktagon.city.jsonl       CityJSONSeq of the same model
  oktagon.fcb              FlatCityBuf, made from the CityJSONSeq by `fcb ser`
  oktagon.flat.fcb         FlatCityBuf with one feature per model (a test)
  oktagon.cityparquet/     CityParquet package, made by the DuckDB extension
  cityjson-appearance/     the texture images that the CityJSON files use

It also tests each file and writes the measured facts to
staging/reports/cityjson.json.

Run from the repository root:

  uv run tools/build_cityjson.py              build, test, and measure all
  uv run tools/build_cityjson.py --no-range   skip the HTTP range test

External tools: fcb (FlatCityBuf CLI), cjval, duckdb, and npx for the range
test. The script records the version of each tool.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import orjson
import pygltflib
import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.polygon import orient

ROOT = Path(__file__).resolve().parent.parent
PARTS = ROOT / "staging" / "parts.json"
PLACEMENT = ROOT / "tools" / "placement.json"
MESH_DIR = ROOT / "staging" / "mesh"
WORK_DIR = ROOT / "staging" / "cityjson"
REPORT_DIR = ROOT / "staging" / "reports"
OUT_DIR = ROOT / "catalog" / "oktagon-3d"
TEX_DIR_NAME = "cityjson-appearance"
FCB = shutil.which("fcb") or str(Path.home() / ".cargo" / "bin" / "fcb")
CJVAL = shutil.which("cjval") or str(Path.home() / ".cargo" / "bin" / "cjval")
DUCKDB = shutil.which("duckdb") or "duckdb"

PROJECT_URL = "https://idovir.com/p/cmnlpavw901h7k27vp7suhcnw"

# CityJSON 2.0 requires a URL that starts with
# https://www.opengis.net/def/crs/. cjval 0.10.0 and fcb 0.10.0 both reject the
# OGC compound form (crs-compound?1=...&2=...). EPSG has no single code for
# UTM 35N plus EGM2008 height. The file therefore names EPSG:32635 and states
# the vertical datum in the metadata title and in an attribute.
REFERENCE_SYSTEM = "https://www.opengis.net/def/crs/EPSG/0/32635"
HEIGHT_REFERENCE = "EGM2008 orthometric height (EPSG:3855), metres"

# Each source level gets one CityJSON lod string. The mapping uses the refined
# LODs of Biljecki, Ledoux and Stoter (2016). The report explains the choice.
LOD_BLOCK = "1.2"
LOD_FOR_LEVEL = {2: "3.1", 1: "3.2", 0: "3.3"}

TEXTURE_THEME = "idovir-texture"
MATERIAL_THEME = "idovir-material"

GLTF_DTYPES = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
GLTF_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
GLTF_WRAP = {10497: "wrap", 33648: "mirror", 33071: "clamp"}


# ---------------------------------------------------------------- glTF input


@dataclass
class Primitive:
    """One triangle primitive in real-world coordinates."""

    xyz: np.ndarray  # (n, 3) float64, easting, northing, height
    tris: np.ndarray  # (m, 3) int64, indices into xyz
    uv: np.ndarray | None  # (n, 2) float64, CityJSON convention
    material: str  # key into the global material table
    image: str | None  # key into the global texture table


@dataclass
class Appearance:
    """Global material and texture tables, shared by every output file."""

    materials: dict[str, dict] = field(default_factory=dict)
    textures: dict[str, dict] = field(default_factory=dict)

    def material_index(self, key: str) -> int:
        return list(self.materials).index(key)

    def texture_index(self, key: str) -> int:
        return list(self.textures).index(key)


def read_accessor(g: pygltflib.GLTF2, blob: bytes, index: int) -> np.ndarray:
    """Return one accessor as an (count, width) array."""
    acc = g.accessors[index]
    if acc.sparse is not None:
        raise ValueError("The script does not read sparse accessors.")
    view = g.bufferViews[acc.bufferView]
    dtype = np.dtype(GLTF_DTYPES[acc.componentType])
    width = GLTF_WIDTH[acc.type]
    offset = (view.byteOffset or 0) + (acc.byteOffset or 0)
    stride = view.byteStride or dtype.itemsize * width
    arr = np.ndarray(
        shape=(acc.count, width),
        dtype=dtype,
        buffer=blob,
        offset=offset,
        strides=(stride, dtype.itemsize),
    ).astype(np.float64 if dtype.kind == "f" else np.int64)
    if acc.normalized and dtype.kind != "f":
        arr = arr / float(np.iinfo(dtype).max)
    return arr


def node_matrix(node: pygltflib.Node) -> np.ndarray:
    """Return the local 4x4 matrix of a glTF node."""
    if node.matrix:
        return np.array(node.matrix, dtype=np.float64).reshape(4, 4).T
    t = np.eye(4)
    if node.translation:
        t[:3, 3] = node.translation
    r = np.eye(4)
    if node.rotation:
        x, y, z, w = node.rotation
        r[:3, :3] = [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    s = np.eye(4)
    if node.scale:
        s[0, 0], s[1, 1], s[2, 2] = node.scale
    return t @ r @ s


def load_glb(path: Path, placement: dict, app: Appearance, tex_dir: Path) -> list[Primitive]:
    """Read the triangle primitives of one GLB in real-world coordinates.

    The GLB frame has its origin at the anchor on the ground. glTF is Y-up,
    and -Z points north. The function skips line primitives (the "_edges"
    meshes) because CityJSON surfaces cannot hold them.
    """
    g = pygltflib.GLTF2().load(str(path))
    blob = g.binary_blob()
    proj = placement["projected"]
    e0, n0 = proj["anchor_easting"], proj["anchor_northing"]
    h0 = placement["ground"]["orthometric_height_m"]

    # Copy each embedded image once. The file name is the content hash, so
    # equal images in different GLBs become one CityJSON texture.
    image_keys: dict[int, str] = {}
    for i, img in enumerate(g.images):
        view = g.bufferViews[img.bufferView]
        start = view.byteOffset or 0
        data = blob[start : start + view.byteLength]
        digest = hashlib.sha256(data).hexdigest()[:16]
        ext = "png" if img.mimeType == "image/png" else "jpg"
        name = f"{digest}.{ext}"
        target = tex_dir / name
        if not target.exists():
            target.write_bytes(data)
        image_keys[i] = name

    prims: list[Primitive] = []

    def visit(node_index: int, parent: np.ndarray) -> None:
        node = g.nodes[node_index]
        world = parent @ node_matrix(node)
        if node.mesh is not None:
            for p in g.meshes[node.mesh].primitives:
                if p.mode not in (None, 4):
                    continue
                local = read_accessor(g, blob, p.attributes.POSITION)
                pos = (np.c_[local, np.ones(len(local))] @ world.T)[:, :3]
                xyz = np.c_[e0 + pos[:, 0], n0 - pos[:, 2], h0 + pos[:, 1]]
                if p.indices is not None:
                    tris = read_accessor(g, blob, p.indices).reshape(-1, 3)
                else:
                    tris = np.arange(len(local)).reshape(-1, 3)
                uv = None
                if p.attributes.TEXCOORD_0 is not None:
                    uv = read_accessor(g, blob, p.attributes.TEXCOORD_0)
                    # glTF puts v = 0 at the top of the image. CityGML and
                    # COLLADA put v = 0 at the bottom, so flip v.
                    uv = np.c_[uv[:, 0], 1.0 - uv[:, 1]]
                mat = g.materials[p.material] if p.material is not None else None
                mat_key = add_material(app, mat)
                image = None
                pbr = mat.pbrMetallicRoughness if mat else None
                if uv is not None and pbr and pbr.baseColorTexture is not None:
                    tex = g.textures[pbr.baseColorTexture.index]
                    image = image_keys[tex.source]
                    wrap = "wrap"
                    if tex.sampler is not None:
                        wrap = GLTF_WRAP.get(g.samplers[tex.sampler].wrapS or 10497, "wrap")
                    app.textures.setdefault(
                        image,
                        {
                            "type": "PNG" if image.endswith(".png") else "JPG",
                            "image": f"{TEX_DIR_NAME}/{image}",
                            "wrapMode": wrap,
                            "textureType": "specific",
                        },
                    )
                prims.append(Primitive(xyz, tris, uv, mat_key, image))
        for child in node.children or []:
            visit(child, world)

    scene = g.scenes[g.scene or 0]
    for root in scene.nodes:
        visit(root, np.eye(4))
    return prims


def add_material(app: Appearance, mat: pygltflib.Material | None) -> str:
    """Add one glTF material to the global table and return its key."""
    if mat is None:
        key, color, alpha = "default", [0.8, 0.8, 0.8], 1.0
    else:
        factor = mat.pbrMetallicRoughness.baseColorFactor or [1, 1, 1, 1]
        color, alpha = [round(float(c), 4) for c in factor[:3]], float(factor[3])
        key = f"{mat.name or 'material'}|{color}|{alpha}"
    if key not in app.materials:
        entry = {"name": key.split("|")[0], "diffuseColor": color}
        if alpha < 1.0:
            entry["transparency"] = round(1.0 - alpha, 4)
        app.materials[key] = entry
    return key


# ------------------------------------------------------------- geometry model


@dataclass
class Geom:
    """One CityJSON geometry before the vertex pool is built."""

    type: str
    lod: str
    xyz: np.ndarray  # (n, 3) float64
    tris: np.ndarray | None = None  # mesh: (m, 3)
    uv: np.ndarray | None = None  # mesh: (n, 2)
    tex: np.ndarray | None = None  # mesh: (m,) texture index or -1
    mat: np.ndarray | None = None  # mesh: (m,) material index
    surfaces: list | None = None  # block: nested lists of local indices


def mesh_geom(prims: list[Primitive], lod: str, app: Appearance) -> Geom:
    """Join the primitives of one GLB into one MultiSurface."""
    xyz, tris, uv, tex, mat = [], [], [], [], []
    base = 0
    for p in prims:
        xyz.append(p.xyz)
        tris.append(p.tris + base)
        uv.append(p.uv if p.uv is not None else np.full((len(p.xyz), 2), np.nan))
        t = app.texture_index(p.image) if p.image else -1
        tex.append(np.full(len(p.tris), t))
        mat.append(np.full(len(p.tris), app.material_index(p.material)))
        base += len(p.xyz)
    return Geom(
        type="MultiSurface",
        lod=lod,
        xyz=np.concatenate(xyz),
        tris=np.concatenate(tris),
        uv=np.concatenate(uv),
        tex=np.concatenate(tex),
        mat=np.concatenate(mat),
    )


def footprint(prims: list[Primitive]) -> Polygon | MultiPolygon:
    """Return the 2D footprint as the union of the projected triangles.

    The union closes slivers with a 5 cm buffer and drops holes and parts
    smaller than 0.05 square metres.
    """
    polys = []
    for p in prims:
        tri = p.xyz[p.tris][:, :, :2]
        area = 0.5 * np.abs(
            (tri[:, 1, 0] - tri[:, 0, 0]) * (tri[:, 2, 1] - tri[:, 0, 1])
            - (tri[:, 2, 0] - tri[:, 0, 0]) * (tri[:, 1, 1] - tri[:, 0, 1])
        )
        tri = tri[area > 1e-6]
        polys.append(shapely.polygons(np.concatenate([tri, tri[:, :1]], axis=1)))
    shape = shapely.union_all(np.concatenate(polys), grid_size=0.001)
    shape = shape.buffer(0.05, join_style="mitre").buffer(-0.05, join_style="mitre")
    shape = shape.simplify(0.02)
    parts = [shape] if isinstance(shape, Polygon) else list(getattr(shape, "geoms", []))
    clean = []
    for poly in parts:
        if poly.area < 0.05:
            continue
        holes = [r for r in poly.interiors if Polygon(r).area >= 0.05]
        clean.append(orient(Polygon(poly.exterior, holes), 1.0))
    return clean[0] if len(clean) == 1 else MultiPolygon(clean)


def block_geom(shape: Polygon | MultiPolygon, zmin: float, zmax: float) -> Geom:
    """Extrude a footprint from zmin to zmax.

    One polygon becomes a Solid with outward faces. Several polygons become a
    MultiSurface, because a Building cannot hold a MultiSolid.
    """
    verts: list[tuple[float, float, float]] = []

    def ring_ids(coords, z):
        ids = []
        for x, y in list(coords)[:-1]:
            verts.append((x, y, z))
            ids.append(len(verts) - 1)
        return ids

    surfaces = []
    polys = [shape] if isinstance(shape, Polygon) else list(shape.geoms)
    for poly in polys:
        rings = [poly.exterior] + list(poly.interiors)
        bottom = [ring_ids(r.coords, zmin) for r in rings]
        top = [ring_ids(r.coords, zmax) for r in rings]
        # The exterior ring is counter-clockwise from above. The bottom face
        # must point down, so it reverses every ring.
        surfaces.append([list(reversed(r)) for r in bottom])
        surfaces.append(top)
        for b, t in zip(bottom, top):
            k = len(b)
            for i in range(k):
                j = (i + 1) % k
                surfaces.append([[b[i], b[j], t[j], t[i]]])
    xyz = np.array(verts, dtype=np.float64)
    if len(polys) == 1:
        return Geom(type="Solid", lod=LOD_BLOCK, xyz=xyz, surfaces=[surfaces])
    return Geom(type="MultiSurface", lod=LOD_BLOCK, xyz=xyz, surfaces=surfaces)


# --------------------------------------------------------------- serializer


@dataclass
class CityObj:
    id: str
    type: str
    attributes: dict
    geoms: list[Geom]
    parents: list[str] = field(default_factory=list)
    children: list[str] = field(default_factory=list)


class Writer:
    """Turn city objects into CityJSON text without one Python object per number.

    The skeleton JSON holds short placeholders. The writer then streams the
    skeleton and puts the large preformatted arrays in place of each
    placeholder. This keeps memory use low for 4 million triangles.
    """

    def __init__(self, scale: float, translate: list[float]):
        self.scale = scale
        self.translate = np.array(translate)
        self.blocks: list[str] = []
        self.stats = {"vertices": 0, "uv_vertices": 0, "triangles": 0, "degenerate_dropped": 0}
        # Bytes of the boundary, texture and material arrays, per object and lod.
        self.geom_bytes: dict[str, dict[str, int]] = {}

    def ph(self, text: str) -> str:
        self.blocks.append(text)
        return f"@@P{len(self.blocks) - 1}@@"

    def encode(self, objs: list[CityObj], app: Appearance) -> tuple[dict, str, str | None]:
        """Return (CityObjects skeleton, vertices placeholder, uv placeholder)."""
        geoms = [g for o in objs for g in o.geoms]
        allxyz = np.concatenate([g.xyz for g in geoms])
        q = np.round((allxyz - self.translate) / self.scale).astype(np.int64)
        uniq, inv = np.unique(q, axis=0, return_inverse=True)
        inv = inv.reshape(-1)

        uv_parts = [g.uv for g in geoms if g.uv is not None]
        uv_inv = None
        uv_uniq = np.zeros((0, 2))
        if uv_parts:
            alluv = np.concatenate(uv_parts)
            alluv = np.where(np.isnan(alluv), 0.0, alluv)
            uq = np.round(alluv * 1e6).astype(np.int64)
            uv_uniq, uv_inv = np.unique(uq, axis=0, return_inverse=True)
            uv_inv = uv_inv.reshape(-1)

        # First pass. Map each geometry to the shared pools and drop the
        # triangles that have two equal vertices after quantisation.
        voff = uvoff = 0
        mapped: list[tuple] = []
        for g in geoms:
            ids = inv[voff : voff + len(g.xyz)]
            voff += len(g.xyz)
            if g.tris is not None:
                gt = ids[g.tris]
                uvi = uv_inv[uvoff : uvoff + len(g.xyz)][g.tris]
                uvoff += len(g.xyz)
                keep = (gt[:, 0] != gt[:, 1]) & (gt[:, 1] != gt[:, 2]) & (gt[:, 0] != gt[:, 2])
                self.stats["degenerate_dropped"] += int((~keep).sum())
                mapped.append(("mesh", gt[keep], uvi[keep], g.tex[keep], g.mat[keep]))
            else:
                mapped.append(("block", ids))

        # Second pass. Keep only the vertices and UVs that a surface uses, so
        # that cjval reports no unused vertex.
        used = np.unique(np.concatenate([m[1].reshape(-1) for m in mapped]))
        vnew = np.full(len(uniq), -1, dtype=np.int64)
        vnew[used] = np.arange(len(used))
        uniq = uniq[used]
        self.stats["vertices"] += len(uniq)
        if uv_parts:
            parts = [m[2][m[3] >= 0].reshape(-1) for m in mapped if m[0] == "mesh"]
            uv_used = np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)
            uvnew = np.full(len(uv_uniq), -1, dtype=np.int64)
            uvnew[uv_used] = np.arange(len(uv_used))
            uv_uniq = uv_uniq[uv_used]
            self.stats["uv_vertices"] += len(uv_uniq)

        owner = [o.id for o in objs for _ in o.geoms]
        skeleton: dict[str, dict] = {}
        geo_json: dict[int, dict] = {}
        for gi, (g, m) in enumerate(zip(geoms, mapped)):
            first_block = len(self.blocks)
            if m[0] == "mesh":
                _, gt, uvi, tex, mat = m
                gt = vnew[gt]
                uvi = np.where(tex[:, None] >= 0, uvnew[uvi], -1)
                self.stats["triangles"] += len(gt)
                gj = {
                    "type": g.type,
                    "lod": g.lod,
                    "boundaries": self.ph(
                        "[" + ",".join(f"[[{a},{b},{c}]]" for a, b, c in gt.tolist()) + "]"
                    ),
                    "material": {MATERIAL_THEME: {"values": self.ph(json.dumps(mat.tolist()))}},
                }
                if (tex >= 0).any():
                    rows = np.c_[tex, uvi].tolist()
                    gj["texture"] = {
                        TEXTURE_THEME: {
                            "values": self.ph(
                                "["
                                + ",".join(
                                    f"[[{t},{u0},{u1},{u2}]]" if t >= 0 else "[[null]]"
                                    for t, u0, u1, u2 in rows
                                )
                                + "]"
                            )
                        }
                    }
            else:
                remap = vnew[m[1]].tolist()

                def walk(x, remap=remap):
                    return [walk(y) for y in x] if isinstance(x, list) else remap[x]

                gj = {"type": g.type, "lod": g.lod, "boundaries": walk(g.surfaces)}
            nbytes = sum(len(b) for b in self.blocks[first_block:]) + len(json.dumps(gj))
            self.geom_bytes.setdefault(owner[gi], {})[g.lod] = nbytes
            geo_json[gi] = gj

        gi = 0
        for o in objs:
            co: dict = {"type": o.type, "attributes": o.attributes}
            if o.parents:
                co["parents"] = o.parents
            if o.children:
                co["children"] = o.children
            co["geometry"] = []
            for _ in o.geoms:
                co["geometry"].append(geo_json[gi])
                gi += 1
            ext = allxyz_ext([g.xyz for g in o.geoms])
            co["geographicalExtent"] = ext
            skeleton[o.id] = co

        vtext = self.ph(",".join(f"[{x},{y},{z}]" for x, y, z in uniq.tolist()).join("[]"))
        uvtext = None
        if uv_parts:
            uvtext = self.ph(
                ",".join(f"[{u / 1e6:.6f},{v / 1e6:.6f}]" for u, v in uv_uniq.tolist()).join("[]")
            )
        return skeleton, vtext, uvtext

    def write(self, fh, skeleton_obj: dict) -> None:
        """Stream one JSON value, with placeholders filled in."""
        text = json.dumps(skeleton_obj, ensure_ascii=False, separators=(",", ":"))
        for i, piece in enumerate(re.split(r'"@@P(\d+)@@"', text)):
            fh.write(self.blocks[int(piece)] if i % 2 else piece)
        self.blocks.clear()


def allxyz_ext(arrs: list[np.ndarray]) -> list[float]:
    a = np.concatenate(arrs)
    lo, hi = a.min(axis=0), a.max(axis=0)
    return [round(float(v), 3) for v in (*lo, *hi)]


def appearance_json(app: Appearance, uvtext: str | None) -> dict:
    out = {
        "materials": list(app.materials.values()),
        "textures": list(app.textures.values()),
        "default-theme-texture": TEXTURE_THEME,
        "default-theme-material": MATERIAL_THEME,
    }
    if uvtext:
        out["vertices-texture"] = uvtext
    return out


# ------------------------------------------------------------ IDOVIR records


def idovir_attributes(part: dict, api: Path) -> dict:
    """Collect the IDOVIR ids, the argumentation and the ratings of one part."""
    attrs = {
        "title": part["title"].strip(),
        "idovir_kind": part["kind"],
        "idovir_project_id": "cmnlpavw901h7k27vp7suhcnw",
        "idovir_node_id": part["node_id"],
        "idovir_parent_node_id": part["parent_node_id"],
        "idovir_variant_id": part["variant_id"],
        "idovir_work_state_id": part["work_state_id"],
        "idovir_resource_id": part["resource_id"],
        "idovir_resource_ref": part["resource_ref"],
        "idovir_media_id": part["media_id"],
        "source": PROJECT_URL,
        "source_model_url": part["glb_url"],
        "source_original_url": part["original_url"],
        "height_reference": HEIGHT_REFERENCE,
    }
    if part["work_state_id"]:
        for ws_file in api.glob(f"subprojects/*/nodes/{part['node_id']}/variants/*/workStates.json"):
            for ws in json.loads(ws_file.read_text()):
                if ws["id"] == part["work_state_id"]:
                    attrs["argumentation"] = (ws.get("argumentation") or {}).get("en")
                    attrs["work_state_name"] = (ws.get("name") or {}).get("en")
                    attrs["variant_name"] = ((ws.get("variant") or {}).get("name") or {}).get("en")
    if part["variant_id"]:
        ev_file = api / "evaluation_variant" / f"{part['variant_id']}.json"
        if ev_file.exists():
            for ev in json.loads(ev_file.read_text()).get("evaluations", []):
                group = ev["group"]["id"].split("_", 1)[-1]
                items = ev.get("evalItems") or []
                if items:
                    attrs[f"rating_{group}"] = items[0]["ratingValue"]
                    attrs[f"rating_{group}_label"] = items[0]["label"].get("en")
    return attrs


# -------------------------------------------------------------- the builder


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=False, capture_output=True, text=True, **kw)


def tool_version(cmd: list[str]) -> str:
    try:
        out = run(cmd)
        return (out.stdout or out.stderr).strip().splitlines()[0]
    except (OSError, IndexError):
        return "not available"


def size(path: Path) -> int:
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return path.stat().st_size


def build_objects(app: Appearance, tex_dir: Path, report: dict) -> list[CityObj]:
    placement = json.loads(PLACEMENT.read_text())
    parts = json.loads(PARTS.read_text())["parts"]
    api = ROOT / "sources" / "idovir" / "cmnlpavw901h7k27vp7suhcnw" / "api"
    building = next(p for p in parts if p["kind"] == "building")
    objs: list[CityObj] = []
    counts = {}
    for part in parts:
        t0 = time.perf_counter()
        levels = {n: load_glb(MESH_DIR / f"{part['id']}_lod{n}.glb", placement, app, tex_dir) for n in (0, 1, 2)}
        allz = np.concatenate([p.xyz[:, 2] for p in levels[0]])
        shape = footprint(levels[2])
        geoms = [block_geom(shape, float(allz.min()), float(allz.max()))]
        for n in (2, 1, 0):
            geoms.append(mesh_geom(levels[n], LOD_FOR_LEVEL[n], app))
        if part["kind"] == "building":
            otype = "Building"
        elif part["kind"] == "component":
            otype = "BuildingPart"
        else:
            # The earlier upload of the bull frieze has no node in the IDOVIR
            # tree, so it has no parent. A BuildingPart must have a parent.
            # GenericCityObject is the CityJSON class for an object that no
            # other class covers.
            otype = "GenericCityObject"
        obj = CityObj(part["id"], otype, idovir_attributes(part, api), geoms)
        if otype == "BuildingPart":
            obj.parents = [building["id"]]
        objs.append(obj)
        counts[part["id"]] = {
            "type": otype,
            "footprint_area_m2": round(shape.area, 2),
            "footprint_parts": 1 if isinstance(shape, Polygon) else len(shape.geoms),
            "height_min_m": round(float(allz.min()), 3),
            "height_max_m": round(float(allz.max()), 3),
            "triangles": {g.lod: len(g.tris) for g in geoms if g.tris is not None},
            "source_vertices": {g.lod: len(g.xyz) for g in geoms if g.tris is not None},
            "extent": allxyz_ext([g.xyz for g in geoms]),
            "block_surfaces": sum(len(s) for s in geoms[0].surfaces) if geoms[0].type == "Solid" else len(geoms[0].surfaces),
            "load_seconds": round(time.perf_counter() - t0, 2),
        }
        print(f"  {part['id']}: {counts[part['id']]['triangles']}", flush=True)
    by_id = {o.id: o for o in objs}
    by_id[building["id"]].children = [o.id for o in objs if o.parents == [building["id"]]]
    report["objects"] = counts
    return objs


def header(extent: list[float], scale: float, translate: list[float]) -> dict:
    return {
        "type": "CityJSON",
        "version": "2.0",
        "transform": {"scale": [scale] * 3, "translate": translate},
        "metadata": {
            "identifier": "idovir-cmnlpavw901h7k27vp7suhcnw-oktagon",
            "title": "Octagon, Ephesus. IDOVIR reconstruction. Heights are EGM2008 (EPSG:3855).",
            "referenceSystem": REFERENCE_SYSTEM,
            "geographicalExtent": extent,
            "pointOfContact": {
                "contactName": "IDOVIR project Oktagon",
                "emailAddress": "info@idovir.com",
                "website": PROJECT_URL,
                "contactType": "organization",
            },
        },
    }


def write_cityjson(objs, app, path: Path, scale, translate, extent) -> dict:
    w = Writer(scale, translate)
    t0 = time.perf_counter()
    skel, vtext, uvtext = w.encode(objs, app)
    doc = header(extent, scale, translate)
    doc["CityObjects"] = skel
    doc["vertices"] = vtext
    doc["appearance"] = appearance_json(app, uvtext)
    with path.open("w", encoding="utf-8") as fh:
        w.write(fh, doc)
    return {
        **w.stats,
        "seconds": round(time.perf_counter() - t0, 2),
        "bytes": size(path),
        "geometry_array_bytes": w.geom_bytes,
    }


def write_seq(features: list[list[CityObj]], app, path: Path, scale, translate, extent) -> dict:
    """Write a CityJSONSeq. Each feature holds a top-level object and its children."""
    t0 = time.perf_counter()
    stats = {"vertices": 0, "uv_vertices": 0, "triangles": 0, "degenerate_dropped": 0}
    line_bytes = {}
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({**header(extent, scale, translate), "CityObjects": {}, "vertices": []}))
        fh.write("\n")
        for group in features:
            w = Writer(scale, translate)
            skel, vtext, uvtext = w.encode(group, app)
            start = fh.tell()
            w.write(
                fh,
                {
                    "type": "CityJSONFeature",
                    "id": group[0].id,
                    "CityObjects": skel,
                    "vertices": vtext,
                    "appearance": appearance_json(app, uvtext),
                },
            )
            fh.write("\n")
            line_bytes[group[0].id] = fh.tell() - start
            for k in stats:
                stats[k] += w.stats[k]
    return {**stats, "seconds": round(time.perf_counter() - t0, 2), "bytes": size(path), "feature_bytes": line_bytes}


# ------------------------------------------------------------------- checks


def cjval(path: Path, stream: bool) -> dict:
    t0 = time.perf_counter()
    if stream:
        with path.open("rb") as fh:
            out = subprocess.run([CJVAL, "-r"], check=False, stdin=fh, capture_output=True, text=True)
    else:
        out = run([CJVAL, "-r", str(path)])
    secs = round(time.perf_counter() - t0, 2)
    text = out.stdout.strip()
    try:
        rep = json.loads(text)
    except json.JSONDecodeError:
        # cjval prints one report per line for a stream.
        reps = [json.loads(line) for line in text.splitlines() if line.strip().startswith("{")]
        rep = {"lines": reps, "valid": all(r.get("valid") for r in reps)} if reps else {"raw": text[-2000:]}
    return {"seconds": secs, "exit_code": out.returncode, "report": summarise_cjval(rep), "stderr": out.stderr[-1000:]}


def summarise_cjval(rep: dict) -> dict:
    """Keep the verdict, the errors and the warnings. Drop empty checks."""
    if "lines" in rep:
        return {"valid": rep["valid"], "lines": [summarise_cjval(r) for r in rep["lines"]]}
    out = {"valid": rep.get("valid"), "has_warnings": rep.get("has_warnings")}
    for level in ("errors", "warnings"):
        for name, chk in (rep.get("checks", {}).get(level) or {}).items():
            if chk.get("errors"):
                out.setdefault(level, {})[name] = chk["errors"][:5]
    if "raw" in rep:
        out["raw"] = rep["raw"]
    return out


def describe_feature(feat: dict) -> dict:
    """Summarise a CityJSONFeature for the round-trip comparison."""
    out = {}
    for oid, co in feat["CityObjects"].items():
        out[oid] = {
            "type": co["type"],
            "parents": co.get("parents"),
            "children": co.get("children"),
            "attributes": co.get("attributes"),
            "geometry": [
                {
                    "type": g["type"],
                    "lod": g["lod"],
                    "surfaces": len(g["boundaries"]) if g["type"] != "Solid" else len(g["boundaries"][0]),
                    "texture_themes": sorted((g.get("texture") or {}).keys()),
                    "material_themes": sorted((g.get("material") or {}).keys()),
                }
                for g in co.get("geometry", [])
            ],
        }
    app = feat.get("appearance") or {}
    return {
        "objects": out,
        "vertices": len(feat.get("vertices", [])),
        "appearance_keys": sorted(app.keys()),
        "materials": len(app.get("materials", [])),
        "textures": [t.get("image") for t in app.get("textures", [])],
        "uv_vertices": len(app.get("vertices-texture", [])),
    }


def compare_seq(a: Path, b: Path) -> dict:
    """Compare two CityJSONSeq files line by line."""
    result = {"header_equal": None, "features": {}}
    with a.open("rb") as fa, b.open("rb") as fb:
        ha, hb = orjson.loads(fa.readline()), orjson.loads(fb.readline())
        result["header_equal"] = ha == hb
        result["header_diff"] = {
            k: {"before": ha.get(k), "after": hb.get(k)}
            for k in sorted(set(ha) | set(hb))
            if ha.get(k) != hb.get(k) and k != "CityObjects"
        }
        fa_lines = {}
        for line in fa:
            if line.strip():
                f = orjson.loads(line)
                fa_lines[f["id"]] = describe_feature(f) | {"_exact": hashlib.sha256(orjson.dumps(f, option=orjson.OPT_SORT_KEYS)).hexdigest()}
                del f
        for line in fb:
            if not line.strip():
                continue
            f = orjson.loads(line)
            d = describe_feature(f)
            exact = hashlib.sha256(orjson.dumps(f, option=orjson.OPT_SORT_KEYS)).hexdigest()
            del f
            before = fa_lines.get(d_id := next(iter(d["objects"])), None)
            fid = d_id
            for k, v in fa_lines.items():
                if set(v["objects"]) == set(d["objects"]):
                    before, fid = v, k
            diffs = {}
            if before:
                for key in ("vertices", "appearance_keys", "materials", "textures", "uv_vertices"):
                    if before[key] != d[key]:
                        diffs[key] = {"before": before[key], "after": d[key]}
                for oid, ob in before["objects"].items():
                    oa = d["objects"].get(oid)
                    if oa is None:
                        diffs[oid] = "missing after round trip"
                        continue
                    for key in ob:
                        if ob[key] != oa[key]:
                            diffs.setdefault(oid, {})[key] = {"before": ob[key], "after": oa[key]}
            result["features"][fid] = {
                "byte_identical_after_key_sort": before is not None and before["_exact"] == exact,
                "differences": diffs,
                "lods_after": sorted({g["lod"] for o in d["objects"].values() for g in o["geometry"]}),
                "texture_themes_after": sorted({t for o in d["objects"].values() for g in o["geometry"] for t in g["texture_themes"]}),
            }
    return result


def fcb_step(seq: Path, out: Path, attrs: list[str], label: str, report: dict) -> None:
    t0 = time.perf_counter()
    res = run([FCB, "ser", "-a", ",".join(attrs), "-g", str(seq), str(out)])
    entry = {
        "command": f"fcb ser -a {','.join(attrs)} -g {seq.name} {out.name}",
        "exit_code": res.returncode,
        "seconds": round(time.perf_counter() - t0, 2),
        "stderr_tail": (res.stderr or res.stdout)[-1500:],
    }
    if res.returncode == 0:
        entry["bytes"] = size(out)
        with out.open("rb") as fh:
            entry["magic_hex"] = fh.read(8).hex()
        ins = run([FCB, "inspect", "--static", str(out)])
        entry["inspect"] = ins.stdout[-6000:] if ins.returncode == 0 else ins.stderr[-1500:]
        back = WORK_DIR / f"{out.stem}.roundtrip.city.jsonl"
        t1 = time.perf_counter()
        de = run([FCB, "deser", str(out), str(back)])
        entry["deser_seconds"] = round(time.perf_counter() - t1, 2)
        entry["deser_exit_code"] = de.returncode
        if de.returncode == 0:
            entry["roundtrip_bytes"] = size(back)
            entry["roundtrip"] = compare_seq(seq, back)
        else:
            entry["deser_stderr"] = de.stderr[-1500:]
    report.setdefault("flatcitybuf", {})[label] = entry


def duckdb_sql(sql: str, timeout: int = 3600) -> subprocess.CompletedProcess:
    return run([DUCKDB, "-no-agent", "-json", "-c", sql], timeout=timeout, cwd=ROOT)


def cityparquet_step(city_json: Path, out: Path, report: dict) -> None:
    """Build a CityParquet package with the DuckDB cityjson extension."""
    if out.exists():
        shutil.rmtree(out)
    rel_in = city_json.relative_to(ROOT)
    rel_out = out.relative_to(ROOT)
    t0 = time.perf_counter()
    res = duckdb_sql(
        "INSTALL cityjson FROM community; LOAD cityjson; "
        "CREATE SCHEMA city; PRAGMA cityparquet_init('city'); "
        f"PRAGMA insert_cityjson('city', '{rel_in}'); "
        "PRAGMA cityparquet_validate('city'); "
        f"SELECT * FROM cityparquet_write('city', '{rel_out}', crs => 'EPSG:32635', source_format => 'CityJSON');"
    )
    entry = {
        "seconds": round(time.perf_counter() - t0, 2),
        "exit_code": res.returncode,
        "stdout_tail": res.stdout[-3000:],
        "stderr_tail": res.stderr[-2000:],
    }
    ver = duckdb_sql("LOAD cityjson; SELECT extension_version, install_mode FROM duckdb_extensions() WHERE extension_name = 'cityjson';")
    entry["extension"] = ver.stdout.strip()
    if out.exists():
        files = {}
        for f in sorted(out.rglob("*")):
            if f.is_file():
                with f.open("rb") as fh:
                    head = fh.read(4)
                    fh.seek(-4, os.SEEK_END) if f.stat().st_size >= 8 else None
                    tail = fh.read(4)
                files[str(f.relative_to(out))] = {"bytes": f.stat().st_size, "head": head.decode("latin1"), "tail": tail.decode("latin1")}
        entry["files"] = files
        entry["bytes"] = size(out)
        pq = [out / "building.parquet"] if (out / "building.parquet").exists() else sorted(out.rglob("*.parquet"))
        if pq:
            first = pq[0].relative_to(ROOT)
            meta = duckdb_sql(
                "SELECT row_group_id, column_id, path_in_schema, type, num_values, total_compressed_size, compression "
                f"FROM parquet_metadata('{first}') ORDER BY total_compressed_size DESC LIMIT 15;"
            )
            entry["parquet_metadata_top_columns"] = meta.stdout.strip()[-5000:]
            schema = duckdb_sql(f"SELECT name, type FROM parquet_schema('{first}');")
            entry["parquet_schema"] = schema.stdout.strip()[-6000:]
            kv = duckdb_sql(f"SELECT decode(key) AS key, length(value) AS value_bytes FROM parquet_kv_metadata('{first}');")
            entry["parquet_kv_metadata"] = kv.stdout.strip()
            q = duckdb_sql(
                "LOAD cityjson; CREATE SCHEMA back; "
                f"PRAGMA cityparquet_read('{rel_out}', 'back'); "
                "SELECT id, object_type, feature_id, \"title\", rating_geometry FROM back.building ORDER BY id;"
            )
            entry["query_back"] = {"exit_code": q.returncode, "stdout": q.stdout[-4000:], "stderr": q.stderr[-1500:]}
            plain = duckdb_sql(f"SELECT id, object_type FROM read_parquet('{first}') ORDER BY id;")
            entry["plain_read_parquet"] = {"exit_code": plain.returncode, "stdout": plain.stdout[-3000:], "stderr": plain.stderr[-800:]}
    report["cityparquet"] = entry


# --------------------------------------------------------------- range test


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def range_test(report: dict) -> None:
    """Serve catalog/oktagon-3d and read one model from each FCB over HTTP."""
    import flatcitybuf as fcbpy

    port = free_port()
    server = subprocess.Popen(
        ["npx", "-y", "http-server@14.1.1", str(OUT_DIR), "-p", str(port), "-s", "-c-1", "--cors"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    entry: dict = {"server": f"npx http-server@14.1.1 on 127.0.0.1:{port}", "flatcitybuf_python": fcbpy.__version__}
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                urllib.request.urlopen(base + "/oktagon.fcb", timeout=1).close()
                break
            except OSError:
                time.sleep(0.5)
        curl = run(["curl", "-s", "-o", "/dev/null", "-r", "0-99", "-w", "%{http_code} %{size_download}", base + "/oktagon.fcb"])
        entry["curl_range_check"] = curl.stdout.strip()
        # The reader raises an error on a 200 answer, so every counted read
        # is a 206 partial response.
        class CountingReader(fcbpy.HttpRangeReader):
            def __init__(self, url):
                super().__init__(url)
                self.log = []

            def _fetch_range(self, offset, length):
                data = super()._fetch_range(offset, length)
                self.log.append((offset, len(data)))
                return data

        ext = report["objects"]["octagon"]["extent"]
        cx = (ext[0] + ext[3]) / 2
        # A 0.5 m square at the north edge of the building. Only the outer
        # parts reach it. All parts share the centre, so no window holds
        # exactly one part.
        bbox = (cx - 0.25, ext[4] - 0.5, cx + 0.25, ext[4])
        for name in ("oktagon.fcb", "oktagon.flat.fcb"):
            url = f"{base}/{name}"
            target = "coloumn"
            res: dict = {"file_bytes": size(OUT_DIR / name), "target_object": target}
            cond = fcbpy.AttrCondition("id", fcbpy.Operator.EQ, fcbpy.KeyValue.from_string(fcbpy.KeyKind.STRING50, target))
            # By default select_attr decodes each candidate once to check the
            # untruncated string, and feature_at decodes it again. The id is
            # shorter than 50 bytes, so the index answer is exact. The second
            # run skips the check and shows the bytes of one feature read.
            for mode, exact in (("attr_query", False), ("attr_query_exact_index_only", True)):
                rr = CountingReader(url)
                t0 = time.perf_counter()
                reader = fcbpy.FcbReader.open(rr)
                header_bytes = sum(n for _, n in rr.log)
                hits = reader.select_attr([cond], exact_index_only=exact)
                feats = [fcbpy.to_cityjson_feature(reader.feature_at(h), reader.header) for h in hits]
                res[f"{mode}_seconds"] = round(time.perf_counter() - t0, 2)
                res[f"{mode}_hits"] = len(hits)
                res[f"{mode}_returned_objects"] = [sorted(f["CityObjects"]) for f in feats]
                res[f"{mode}_range_requests"] = len(rr.log)
                res[f"{mode}_bytes"] = sum(n for _, n in rr.log)
                res[f"{mode}_bytes_share_of_file"] = round(res[f"{mode}_bytes"] / res["file_bytes"], 4)
                res["header_open_bytes"] = header_bytes
                del feats

            rr = CountingReader(url)
            t0 = time.perf_counter()
            reader = fcbpy.FcbReader.open(rr)
            info, layout = reader.header.info, reader.header.layout
            hits = fcbpy.search_rtree(reader.range_reader, layout.rtree_begin, info.features_count, info.index_node_size, bbox)
            res["bbox_index_only_bytes"] = sum(n for _, n in rr.log)
            ids = [sorted(fcbpy.to_cityjson_feature(reader.feature_at(h), reader.header)["CityObjects"]) for h in hits]
            res["bbox_query_seconds"] = round(time.perf_counter() - t0, 2)
            res["bbox"] = [round(v, 3) for v in bbox]
            res["bbox_query_hits"] = len(hits)
            res["bbox_query_objects"] = ids
            res["bbox_query_range_requests"] = len(rr.log)
            res["bbox_query_bytes"] = sum(n for _, n in rr.log)
            res["bbox_query_bytes_share_of_file"] = round(res["bbox_query_bytes"] / res["file_bytes"], 4)
            entry[name] = res
        ins = run([FCB, "inspect", "--static", f"{base}/oktagon.fcb"])
        entry["fcb_inspect_over_http"] = {"exit_code": ins.returncode, "head": (ins.stdout or ins.stderr)[:600]}
    finally:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait(timeout=10)
    entry["server_stopped"] = server.poll() is not None
    report["range_test"] = entry


# --------------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-range", action="store_true", help="skip the HTTP range test")
    ap.add_argument("--only-range", action="store_true", help="run only the HTTP range test")
    args = ap.parse_args()

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORT_DIR / "cityjson.json"
    report = json.loads(report_path.read_text()) if report_path.exists() else {}

    if args.only_range:
        range_test(report)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False))
        return

    import flatcitybuf as fcbpy

    report = {
        "generated_by": "tools/build_cityjson.py",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tools": {
            "fcb": tool_version([FCB, "--version"]),
            "cjval": tool_version([CJVAL, "--version"]),
            "duckdb": tool_version([DUCKDB, "-no-agent", "--version"]),
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "pygltflib": getattr(pygltflib, "__version__", "unknown"),
            "shapely": shapely.__version__,
            "flatcitybuf_python": fcbpy.__version__,
        },
        "reference_system": REFERENCE_SYSTEM,
        "height_reference": HEIGHT_REFERENCE,
        "lod_mapping": {"block (extruded footprint)": LOD_BLOCK, **{f"lod{k} mesh": v for k, v in LOD_FOR_LEVEL.items()}},
    }

    tex_dir = OUT_DIR / TEX_DIR_NAME
    if tex_dir.exists():
        shutil.rmtree(tex_dir)
    tex_dir.mkdir(parents=True)
    app = Appearance()

    print("Read the GLBs and build the objects", flush=True)
    t0 = time.perf_counter()
    objs = build_objects(app, tex_dir, report)
    report["build_objects_seconds"] = round(time.perf_counter() - t0, 2)
    report["appearance"] = {
        "materials": len(app.materials),
        "textures": {k: {**v, "bytes": (tex_dir / k).stat().st_size} for k, v in app.textures.items()},
    }

    placement = json.loads(PLACEMENT.read_text())
    proj = placement["projected"]
    report["anchor"] = [proj["anchor_easting"], proj["anchor_northing"], placement["ground"]["orthometric_height_m"]]
    extent = allxyz_ext([g.xyz for o in objs for g in o.geoms])
    scale = 0.001
    # Translate to the anchor at ground level, so the integer vertices stay
    # small and every format shares one origin.
    translate = report["anchor"]

    print("Write CityJSON", flush=True)
    cj = OUT_DIR / "oktagon.city.json"
    report["cityjson"] = write_cityjson(objs, app, cj, scale, translate, extent)

    print("Write CityJSONSeq", flush=True)
    building = [o for o in objs if o.type in ("Building", "BuildingPart")]
    others = [[o] for o in objs if o.type not in ("Building", "BuildingPart")]
    seq = OUT_DIR / "oktagon.city.jsonl"
    report["cityjsonseq"] = write_seq([building] + others, app, seq, scale, translate, extent)

    # A CityJSONFeature must hold its top-level object and all its children.
    # So the whole building, with its 13 parts, is one feature. This flat file
    # breaks that hierarchy on purpose. Each part becomes its own top-level
    # Building, so a range test can fetch one part. It is a test file only.
    flat = []
    for o in objs:
        attrs = dict(o.attributes)
        if o.type == "BuildingPart":
            attrs["part_of"] = o.parents[0]
        flat.append([CityObj(o.id, "Building" if o.type == "BuildingPart" else o.type, attrs, o.geoms)])
    flat_seq = WORK_DIR / "oktagon.flat.city.jsonl"
    report["cityjsonseq_flat"] = write_seq(flat, app, flat_seq, scale, translate, extent)

    print("Validate with cjval", flush=True)
    report["cjval"] = {"oktagon.city.json": cjval(cj, False), "oktagon.city.jsonl": cjval(seq, True)}

    print("Write FlatCityBuf", flush=True)
    attrs = ["idovir_node_id", "idovir_kind"]
    fcb_step(seq, OUT_DIR / "oktagon.fcb", attrs, "oktagon.fcb", report)
    fcb_step(flat_seq, OUT_DIR / "oktagon.flat.fcb", attrs, "oktagon.flat.fcb", report)

    print("Write CityParquet", flush=True)
    cityparquet_step(cj, OUT_DIR / "oktagon.cityparquet", report)

    report["sizes_bytes"] = {
        p.name: size(p)
        for p in [cj, seq, OUT_DIR / "oktagon.fcb", OUT_DIR / "oktagon.flat.fcb", OUT_DIR / "oktagon.cityparquet", tex_dir]
        if p.exists()
    }
    report["sizes_bytes"]["glb_uncompressed_staging_total"] = sum(size(p) for p in MESH_DIR.glob("*.glb"))
    report["sizes_bytes"]["glb_draco_catalog_total"] = sum(size(p) for p in OUT_DIR.glob("*/*_lod?.glb"))
    report["gzip6_bytes"] = {}
    for p in (cj, seq, OUT_DIR / "oktagon.fcb"):
        out = subprocess.run(f"gzip -6 -c '{p}' | wc -c", shell=True, check=False, capture_output=True, text=True)
        report["gzip6_bytes"][p.name] = int(out.stdout.strip() or 0)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False))

    if not args.no_range:
        print("Range test", flush=True)
        range_test(report)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    # The flat file breaks the CityJSON hierarchy and exists only for the range
    # test, which serves OUT_DIR. Move it out of the published catalog.
    flat_fcb = OUT_DIR / "oktagon.flat.fcb"
    if flat_fcb.exists():
        flat_fcb.replace(WORK_DIR / flat_fcb.name)
    print(f"Report: {report_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
