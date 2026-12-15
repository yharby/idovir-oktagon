# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "duckdb==2.0.1",
#   "laspy>=2.7",
#   "numpy>=2.2",
#   "pillow>=11",
#   "pyarrow>=26",
#   "pyproj>=3.8",
#   "shapely>=2.1",
#   "trimesh>=4.5",
#   "zstandard>=0.23",
# ]
# ///
"""Build the GeoParquet, PMTiles, and COPC assets of the Oktagon catalog.

The tool reads the LOD GLBs in staging/mesh and writes:

- catalog/oktagon-3d/oktagon_mesh.parquet: the triangles of each part and LOD
  as MULTIPOLYGON Z rows.
- catalog/oktagon-footprints/oktagon_footprints.parquet: one 2D footprint per
  part, with height columns.
- catalog/oktagon-footprints/oktagon_footprints.pmtiles: vector tiles of the
  footprints.
- catalog/oktagon-footprints/styles/oktagon_footprints.json: a MapLibre style
  for the PMTiles file.
- catalog/oktagon-3d/oktagon_sample.copc.laz: points that the tool samples
  from the LOD0 surface of the whole building. This file is synthetic. It is
  not a scan.

The tool also writes test files to staging/experiments and measured facts to
staging/reports/geoparquet.json.

    uv run tools/build_geoparquet.py
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import statistics
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path

import duckdb
import laspy
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pyproj
import shapely
import trimesh
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MESH = ROOT / "staging" / "mesh"
WORK = ROOT / "staging" / "work"
EXPERIMENTS = ROOT / "staging" / "experiments"
REPORTS = ROOT / "staging" / "reports"
OUT_3D = ROOT / "catalog" / "oktagon-3d"
OUT_FP = ROOT / "catalog" / "oktagon-footprints"
SPEC = ROOT.parent / "portolan-spec"
MEASURE = SPEC / "specs" / "incubating" / "spatial-order" / "calibration" / "measure.py"

LODS = (0, 1, 2)
# One row holds at most this many triangles. A row with all 2.1 million
# triangles of the building holds 230 MB of WKB. See the per-LOD experiment.
CHUNK_TRIANGLES = 5_000
# The spec limit is 150,000 rows. A row of 5,000 triangles holds 545 KB of WKB,
# so 32 rows give row groups of about 17 MB before compression.
MESH_ROWS_PER_GROUP = 32
COPC_POINTS = 4_000_000
SEED = 20261215
# Hilbert codes use a fixed square around the anchor, so codes of all parts
# and all files use the same grid.
HILBERT_HALF_SIZE_M = 16.0
HILBERT_ORDER = 16

# ISO WKB type codes with Z (OGC Simple Features 1.2.1, 1000 + base code).
WKB_POLYGON_Z = 1003
WKB_MULTIPOLYGON_Z = 1006
WKB_POLYHEDRALSURFACE_Z = 1015
WKB_TIN_Z = 1016
WKB_TRIANGLE_Z = 1017


# ---------------------------------------------------------------------------
# Placement


class Placement:
    """Convert glTF coordinates of the shared local frame to EPSG:32635 + EGM2008.

    glTF is Y-up. The placement file says east is +x, north is -z, and up is
    +y. The tool puts the local frame on the WGS 84 ellipsoid at the anchor
    as an east-north-up (ENU) frame. A PROJ pipeline then converts ENU to UTM
    zone 35N and ellipsoidal height. The 3D Tiles transform uses the same ENU
    frame, so both formats put the model at the same place. The pipeline
    applies the UTM grid convergence (about 0.21 degrees here) and the UTM
    scale factor. A plain offset would ignore both.
    """

    def __init__(self, path: Path) -> None:
        self.raw = json.loads(path.read_text())
        anchor = self.raw["anchor"]
        ground = self.raw["ground"]
        self.lon = anchor["lon"]
        self.lat = anchor["lat"]
        self.h_ell = ground["ellipsoidal_height_m"]
        self.undulation = ground["geoid_undulation_m"]
        self.ground_h = ground["orthometric_height_m"]
        projected = self.raw["projected"]
        self.easting = projected["anchor_easting"]
        self.northing = projected["anchor_northing"]
        self.pipeline = (
            "+proj=pipeline"
            f" +step +inv +proj=topocentric +lon_0={self.lon} +lat_0={self.lat}"
            f" +h_0={self.h_ell} +ellps=WGS84"
            " +step +inv +proj=cart +ellps=WGS84"
            " +step +proj=utm +zone=35 +ellps=WGS84"
        )
        self.transformer = pyproj.Transformer.from_pipeline(self.pipeline)
        # The geoid undulation changes by less than 1 mm over 12 m, so the
        # tool uses one value for the whole building.
        self.crs_3d = pyproj.CRS("EPSG:32635+3855")
        self.crs_2d = pyproj.CRS("EPSG:32635")

    def to_world(self, local: np.ndarray) -> np.ndarray:
        """Return (E, N, H) for glTF (x, y, z) points. H is the EGM2008 height."""
        east = local[:, 0]
        north = -local[:, 2]
        up = local[:, 1]
        e, n, h = self.transformer.transform(east, north, up)
        return np.column_stack([e, n, np.asarray(h) - self.undulation])

    def projjson(self, crs: pyproj.CRS) -> dict:
        return json.loads(crs.to_json())


# ---------------------------------------------------------------------------
# Mesh reading


@dataclass
class Primitive:
    name: str
    material: str
    vertices: np.ndarray  # (V, 3) E, N, H
    faces: np.ndarray  # (F, 3)
    uv: np.ndarray | None
    image: Image.Image | None
    base_color: np.ndarray  # RGBA, 0 to 1

    @property
    def triangles(self) -> np.ndarray:
        return self.vertices[self.faces]


@dataclass
class GlbFacts:
    path: Path
    bytes: int
    image_bytes: int
    image_sizes: list[tuple[int, int]]
    triangle_primitives: int
    line_primitives: int
    triangles: int
    uv_primitives: int
    primitives: list[Primitive] = field(default_factory=list)


def glb_json(path: Path) -> dict:
    data = path.read_bytes()
    length = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + length])


def read_glb(path: Path, placement: Placement) -> GlbFacts:
    doc = glb_json(path)
    views = doc.get("bufferViews", [])
    image_bytes = sum(views[i["bufferView"]]["byteLength"] for i in doc.get("images", []) if "bufferView" in i)
    lines = sum(1 for m in doc.get("meshes", []) for p in m["primitives"] if p.get("mode", 4) in (1, 2, 3))

    scene = trimesh.load(path, force="scene", process=False)
    prims: list[Primitive] = []
    images: dict[int, tuple[int, int]] = {}
    for node in scene.graph.nodes_geometry:
        transform, geom_name = scene.graph[node]
        geom = scene.geometry[geom_name]
        # Skip the line primitives (the "_edges" meshes). They hold no surface.
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        local = trimesh.transformations.transform_points(np.asarray(geom.vertices, dtype=np.float64), transform)
        visual = geom.visual
        material = getattr(visual, "material", None)
        image = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
        factor = getattr(material, "baseColorFactor", None)
        base = np.ones(4) if factor is None else np.asarray(factor, dtype=np.float64)
        if base.max() > 1.0:
            base = base / 255.0
        uv = getattr(visual, "uv", None)
        if image is not None:
            images[id(image)] = image.size
        prims.append(
            Primitive(
                name=str(node),
                material=str(getattr(material, "name", None) or ""),
                vertices=placement.to_world(local),
                faces=np.asarray(geom.faces, dtype=np.int64),
                uv=None if uv is None else np.asarray(uv, dtype=np.float64),
                image=image,
                base_color=base,
            )
        )
    return GlbFacts(
        path=path,
        bytes=path.stat().st_size,
        image_bytes=image_bytes,
        image_sizes=sorted(images.values()),
        triangle_primitives=len(prims),
        line_primitives=lines,
        triangles=sum(len(p.faces) for p in prims),
        uv_primitives=sum(1 for p in prims if p.uv is not None),
        primitives=prims,
    )


# ---------------------------------------------------------------------------
# Geometry encoding

_TRI_DTYPE = np.dtype(
    [("order", "u1"), ("type", "<u4"), ("rings", "<u4"), ("points", "<u4"), ("xyz", "<f8", (12,))]
)


def triangles_wkb(triangles: np.ndarray, collection_type: int, member_type: int) -> bytes:
    """Encode (M, 3, 3) triangles as one ISO WKB collection of closed rings.

    MultiPolygon Z, PolyhedralSurface Z, and TIN Z use the same layout. Only
    the type codes differ.
    """
    count = len(triangles)
    body = np.empty(count, dtype=_TRI_DTYPE)
    body["order"] = 1
    body["type"] = member_type
    body["rings"] = 1
    body["points"] = 4
    ring = np.concatenate([triangles, triangles[:, :1]], axis=1)
    body["xyz"] = ring.reshape(count, 12)
    return struct.pack("<BII", 1, collection_type, count) + body.tobytes()


def multipolygon_z(triangles: np.ndarray) -> bytes:
    return triangles_wkb(triangles, WKB_MULTIPOLYGON_Z, WKB_POLYGON_Z)


def hilbert(x: np.ndarray, y: np.ndarray, order: int = HILBERT_ORDER) -> np.ndarray:
    """Return the Hilbert index of integer grid cells (x, y)."""
    n = 1 << order
    x = x.astype(np.int64).copy()
    y = y.astype(np.int64).copy()
    d = np.zeros_like(x)
    s = n >> 1
    while s > 0:
        rx = ((x & s) > 0).astype(np.int64)
        ry = ((y & s) > 0).astype(np.int64)
        d += s * s * ((3 * rx) ^ ry)
        rotate = ry == 0
        flip = rotate & (rx == 1)
        x = np.where(flip, n - 1 - x, x)
        y = np.where(flip, n - 1 - y, y)
        x, y = np.where(rotate, y, x), np.where(rotate, x, y)
        s >>= 1
    return d


def hilbert_of(e: np.ndarray, n: np.ndarray, placement: Placement) -> np.ndarray:
    cells = (1 << HILBERT_ORDER) - 1
    size = 2 * HILBERT_HALF_SIZE_M
    gx = np.clip((e - placement.easting + HILBERT_HALF_SIZE_M) / size, 0, 1) * cells
    gy = np.clip((n - placement.northing + HILBERT_HALF_SIZE_M) / size, 0, 1) * cells
    return hilbert(gx, gy)


# ---------------------------------------------------------------------------
# GeoParquet writing


class GeoArrowWkb(pa.ExtensionType):
    """The geoarrow.wkb Arrow type. Arrow writes it as the Parquet GEOMETRY type.

    Arrow C++ maps an extension type with this name to the native Parquet
    GEOMETRY logical type. It copies the "crs" member to the logical type
    and writes GeospatialStatistics for each column chunk.
    """

    def __init__(self, crs: dict | None) -> None:
        self.crs = crs
        super().__init__(pa.binary(), "geoarrow.wkb")

    def __arrow_ext_serialize__(self) -> bytes:
        return json.dumps({"crs": self.crs} if self.crs else {}).encode()

    @classmethod
    def __arrow_ext_deserialize__(cls, storage_type: pa.DataType, serialized: bytes) -> GeoArrowWkb:
        return cls(json.loads(serialized or b"{}").get("crs"))


pa.register_extension_type(GeoArrowWkb(None))


def bbox_struct(boxes: np.ndarray, three_d: bool) -> pa.StructArray:
    names = ["xmin", "ymin", "zmin", "xmax", "ymax", "zmax"] if three_d else ["xmin", "ymin", "xmax", "ymax"]
    index = [0, 1, 2, 3, 4, 5] if three_d else [0, 1, 3, 4]
    return pa.StructArray.from_arrays([pa.array(boxes[:, i], pa.float64()) for i in index], names=names)


def write_geoparquet(
    path: Path,
    columns: dict[str, pa.Array],
    wkb: list[bytes],
    boxes: np.ndarray,
    geometry_types: list[str],
    crs: dict,
    rows_per_group: int,
    three_d: bool,
    native: bool = True,
) -> None:
    """Write GeoParquet 2.0 with a native GEOMETRY column and a bbox covering.

    boxes holds one (xmin, ymin, zmin, xmax, ymax, zmax) row per geometry.
    """
    storage = pa.array(wkb, pa.binary())
    geometry = pa.ExtensionArray.from_storage(GeoArrowWkb(crs), storage) if native else storage
    table = pa.table({**columns, "geometry": geometry, "bbox": bbox_struct(boxes, three_d)})
    file_bbox = [*boxes[:, :3].min(axis=0), *boxes[:, 3:].max(axis=0)]
    if not three_d:
        file_bbox = [file_bbox[0], file_bbox[1], file_bbox[3], file_bbox[4]]
    covering_keys = ["xmin", "ymin", "zmin", "xmax", "ymax", "zmax"] if three_d else ["xmin", "ymin", "xmax", "ymax"]
    geo = {
        "version": "2.0.0" if native else "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": geometry_types,
                "crs": crs,
                "bbox": [float(v) for v in file_bbox],
                "covering": {"bbox": {k: ["bbox", k] for k in covering_keys}},
            }
        },
    }
    table = table.replace_schema_metadata({"geo": json.dumps(geo)})
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table,
        path,
        compression="zstd",
        row_group_size=rows_per_group,
        write_page_index=True,
    )


def footer_facts(path: Path) -> dict:
    """Read the facts that the spec MUSTs check from the Parquet footer."""
    pf = pq.ParquetFile(path)
    meta = pf.metadata
    geo = json.loads(meta.metadata[b"geo"])
    column = geo["columns"][geo["primary_column"]]
    names = [meta.schema.column(i).path for i in range(meta.num_columns)]
    geom_index = names.index(geo["primary_column"])
    bbox_leaves = [i for i, n in enumerate(names) if n.startswith("bbox.")]
    rg_rows = [meta.row_group(i).num_rows for i in range(meta.num_row_groups)]
    covering_stats = all(
        meta.row_group(r).column(i).is_stats_set and meta.row_group(r).column(i).statistics.has_min_max
        for r in range(meta.num_row_groups)
        for i in bbox_leaves
    )
    geo_stats = [meta.row_group(r).column(geom_index).geo_statistics for r in range(meta.num_row_groups)]
    logical = str(pf.schema.column(geom_index).logical_type)
    codecs = sorted({meta.row_group(r).column(i).compression for r in range(meta.num_row_groups) for i in range(meta.num_columns)})
    return {
        "geo_version": geo["version"],
        "geometry_types": column["geometry_types"],
        "crs_projjson_in_geo": isinstance(column.get("crs"), dict),
        "crs_name": column.get("crs", {}).get("name"),
        "crs_in_native_logical_type": "crs=" in logical and "projjson" in logical,
        "native_logical_type": logical.split("(")[0],
        "covering": column.get("covering"),
        "covering_min_max_stats_every_row_group": covering_stats and bool(bbox_leaves),
        "native_geospatial_statistics_every_row_group": all(s is not None and s.xmin is not None for s in geo_stats),
        "native_geospatial_types": sorted({t for s in geo_stats if s is not None for t in (s.geospatial_types or [])}),
        "native_stats_has_z": all(s is not None and s.zmin is not None for s in geo_stats),
        "page_index": all(meta.row_group(0).column(i).has_column_index for i in bbox_leaves),
        "rows": meta.num_rows,
        "row_groups": meta.num_row_groups,
        "max_rows_per_row_group": max(rg_rows),
        "compression": codecs,
        "file_bytes": path.stat().st_size,
        "created_by": meta.created_by,
    }


def row_group_boxes(path: Path) -> list[tuple[float, float, float, float]]:
    meta = pq.ParquetFile(path).metadata
    names = [meta.schema.column(i).path for i in range(meta.num_columns)]
    index = {n: i for i, n in enumerate(names)}
    boxes = []
    for r in range(meta.num_row_groups):
        rg = meta.row_group(r)
        boxes.append(
            (
                rg.column(index["bbox.xmin"]).statistics.min,
                rg.column(index["bbox.ymin"]).statistics.min,
                rg.column(index["bbox.xmax"]).statistics.max,
                rg.column(index["bbox.ymax"]).statistics.max,
            )
        )
    return boxes


# ---------------------------------------------------------------------------
# 1. Mesh GeoParquet

ID_FIELDS = ("node_id", "parent_node_id", "variant_id", "work_state_id", "resource_id", "media_id")


@dataclass
class MeshRow:
    part: dict
    lod: int
    primitive: str
    material: str
    textured: bool
    base_color: list[float]
    chunk: int
    triangles: np.ndarray
    hilbert: int = 0


def mesh_rows(parts: list[dict], glbs: dict[tuple[str, int], GlbFacts], placement: Placement) -> list[MeshRow]:
    rows: list[MeshRow] = []
    for part in parts:
        for lod in LODS:
            for prim in glbs[(part["id"], lod)].primitives:
                tris = prim.triangles
                centers = tris.mean(axis=1)
                order = np.argsort(hilbert_of(centers[:, 0], centers[:, 1], placement), kind="stable")
                tris = tris[order]
                for chunk, start in enumerate(range(0, len(tris), CHUNK_TRIANGLES)):
                    piece = tris[start : start + CHUNK_TRIANGLES]
                    rows.append(
                        MeshRow(
                            part=part,
                            lod=lod,
                            primitive=prim.name,
                            material=prim.material,
                            textured=prim.image is not None and prim.uv is not None,
                            base_color=[round(float(v), 4) for v in prim.base_color],
                            chunk=chunk,
                            triangles=piece,
                        )
                    )
    for row in rows:
        flat = row.triangles.reshape(-1, 3)
        mins, maxs = flat.min(axis=0), flat.max(axis=0)
        cx = np.array([(mins[0] + maxs[0]) / 2])
        cy = np.array([(mins[1] + maxs[1]) / 2])
        row.hilbert = int(hilbert_of(cx, cy, placement)[0])
    return rows


def order_rows(rows: list[MeshRow], mode: str) -> list[MeshRow]:
    """Sort rows by one of three keys.

    "hilbert" sorts all rows by the Hilbert index of the row bbox center.
    "lod-hilbert" sorts by LOD, then by Hilbert index.
    "part-lod" keeps each (part, LOD) together, then sorts by Hilbert index.
    """
    if mode == "hilbert":
        return sorted(rows, key=lambda r: (r.hilbert, r.part["id"], r.lod))
    if mode == "lod-hilbert":
        return sorted(rows, key=lambda r: (r.lod, r.hilbert, r.part["id"]))
    return sorted(rows, key=lambda r: (r.part["id"], r.lod, r.hilbert))


def write_mesh_parquet(path: Path, rows: list[MeshRow], project_id: str, crs: dict, rows_per_group: int) -> int:
    boxes = np.array(
        [[*r.triangles.reshape(-1, 3).min(axis=0), *r.triangles.reshape(-1, 3).max(axis=0)] for r in rows]
    )
    wkb = [multipolygon_z(r.triangles) for r in rows]
    columns = {
        "part_id": pa.array([r.part["id"] for r in rows]),
        "title": pa.array([r.part["title"] for r in rows]),
        "kind": pa.array([r.part["kind"] for r in rows]),
        "lod": pa.array([r.lod for r in rows], pa.int8()),
        "primitive": pa.array([r.primitive for r in rows]),
        "material": pa.array([r.material for r in rows]),
        "textured": pa.array([r.textured for r in rows]),
        "base_color": pa.array([r.base_color for r in rows], pa.list_(pa.float32(), 4)),
        "chunk": pa.array([r.chunk for r in rows], pa.int32()),
        "triangle_count": pa.array([len(r.triangles) for r in rows], pa.int32()),
        "idovir_project_id": pa.array([project_id] * len(rows)),
        **{f"idovir_{k}": pa.array([r.part.get(k) for r in rows], pa.string()) for k in ID_FIELDS},
        "idovir_resource_ref": pa.array([r.part.get("resource_ref") for r in rows], pa.int32()),
    }
    write_geoparquet(path, columns, wkb, boxes, ["MultiPolygon Z"], crs, rows_per_group, three_d=True)
    return max(len(w) for w in wkb)


# ---------------------------------------------------------------------------
# 2. Footprints and PMTiles


def footprint(glb: GlbFacts) -> tuple[shapely.Geometry, float, float, int, int]:
    tris = np.concatenate([p.triangles for p in glb.primitives])
    xy = tris[:, :, :2]
    area = 0.5 * np.abs(
        (xy[:, 1, 0] - xy[:, 0, 0]) * (xy[:, 2, 1] - xy[:, 0, 1])
        - (xy[:, 2, 0] - xy[:, 0, 0]) * (xy[:, 1, 1] - xy[:, 0, 1])
    )
    # A vertical triangle has no area on the ground plane. It adds nothing
    # to the union, so the tool drops it before the union.
    keep = area > 1e-8
    rings = np.concatenate([xy[keep], xy[keep][:, :1]], axis=1)
    union = shapely.union_all(shapely.polygons(rings), grid_size=0.001)
    union = shapely.make_valid(union)
    return union, float(tris[:, :, 2].min()), float(tris[:, :, 2].max()), len(tris), int(keep.sum())


def write_style(path: Path, layer: str) -> None:
    style = {
        "version": 8,
        "name": "Oktagon footprints by kind",
        "sources": {"data": {"type": "vector", "url": "../oktagon_footprints.pmtiles"}},
        "layers": [
            {
                "id": "building",
                "type": "fill",
                "source": "data",
                "source-layer": layer,
                "filter": ["==", ["get", "kind"], "building"],
                "paint": {"fill-color": "#d9d0c1", "fill-opacity": 0.6},
            },
            {
                "id": "components",
                "type": "line",
                "source": "data",
                "source-layer": layer,
                "filter": ["!=", ["get", "kind"], "building"],
                "paint": {"line-color": "#8c3b2a", "line-width": 1.5},
            },
        ],
        "metadata": {
            "description": "The whole building as a fill. Each component and the earlier upload as an outline.",
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(style, indent=2) + "\n")


def pmtiles_header(path: Path) -> dict:
    """Read the PMTiles v3 header and the metadata JSON."""
    import gzip

    data = path.read_bytes()
    if data[:7] != b"PMTiles":
        raise ValueError("not a PMTiles file")
    (meta_off, meta_len) = struct.unpack("<QQ", data[24:40])
    (addressed, entries, contents) = struct.unpack("<QQQ", data[72:96])
    internal, tile_comp, tile_type, min_z, max_z = data[97], data[98], data[99], data[100], data[101]
    bounds = [v / 1e7 for v in struct.unpack("<iiii", data[102:118])]
    raw = data[meta_off : meta_off + meta_len]
    meta = json.loads(gzip.decompress(raw) if internal == 2 else raw)
    return {
        "spec_version": data[7],
        "min_zoom": min_z,
        "max_zoom": max_z,
        "bounds_lonlat": bounds,
        "addressed_tiles": addressed,
        "tile_entries": entries,
        "tile_contents": contents,
        "tile_type": {1: "mvt", 2: "png", 3: "jpeg", 4: "webp", 5: "avif"}.get(tile_type, tile_type),
        "tile_compression": {1: "none", 2: "gzip", 3: "brotli", 4: "zstd"}.get(tile_comp, tile_comp),
        "vector_layers": [layer["id"] for layer in meta.get("vector_layers", [])],
        "generator": meta.get("generator"),
        "file_bytes": path.stat().st_size,
    }


# ---------------------------------------------------------------------------
# 3. COPC sample


def sample_surface(glb: GlbFacts, count: int, rng: np.random.Generator) -> dict[str, np.ndarray]:
    """Sample points on the mesh surface. The probability of a point is the same for each square metre."""
    areas = [trimesh.triangles.area(p.triangles) for p in glb.primitives]
    totals = np.array([a.sum() for a in areas])
    per_prim = rng.multinomial(count, totals / totals.sum())
    xyz, rgb, source = [], [], []
    colour_from = {"texture": 0, "material": 0}
    for index, (prim, area, n) in enumerate(zip(glb.primitives, areas, per_prim, strict=True)):
        if n == 0:
            continue
        faces = rng.choice(len(prim.faces), size=n, p=area / area.sum())
        u, v = rng.random(n), rng.random(n)
        root = np.sqrt(u)
        bary = np.column_stack([1 - root, root * (1 - v), root * v])
        corners = prim.vertices[prim.faces[faces]]
        xyz.append(np.einsum("ij,ijk->ik", bary, corners))
        if prim.image is not None and prim.uv is not None:
            uv = np.einsum("ij,ijk->ik", bary, prim.uv[prim.faces[faces]])
            colour = trimesh.visual.color.uv_to_color(uv, prim.image)[:, :3].astype(np.float64)
            colour *= prim.base_color[:3]
            colour_from["texture"] += n
        else:
            colour = np.tile(prim.base_color[:3] * 255.0, (n, 1))
            colour_from["material"] += n
        rgb.append(np.clip(colour, 0, 255))
        source.append(np.full(n, index, dtype=np.uint16))
    return {
        "xyz": np.concatenate(xyz),
        "rgb": np.concatenate(rgb),
        "source": np.concatenate(source),
        "surface_area_m2": float(totals.sum()),
        "colour_from": colour_from,
    }


def write_copc(sample: dict, las_path: Path, copc_path: Path, placement: Placement) -> dict:
    header = laspy.LasHeader(point_format=7, version="1.4")
    header.scales = np.array([0.001, 0.001, 0.001])
    header.offsets = np.floor(sample["xyz"].min(axis=0))
    header.system_identifier = "SYNTHETIC MESH SAMPLE, NOT A SCAN"[:32]
    header.generating_software = "build_geoparquet.py"
    las = laspy.LasData(header)
    las.x, las.y, las.z = sample["xyz"].T
    rgb16 = np.round(sample["rgb"] * 257).astype(np.uint16)
    las.red, las.green, las.blue = rgb16.T
    las.point_source_id = sample["source"]
    # The LAS 1.4 synthetic flag marks a point that a method other than
    # lidar made. Class 0 means "created, never classified".
    las.synthetic = np.ones(len(rgb16), dtype=np.uint8)
    las_path.parent.mkdir(parents=True, exist_ok=True)
    las.write(las_path)

    note = {
        "content": "Synthetic point cloud. Points are sampled from the LOD0 mesh surface. This is not a scan.",
        "source_mesh": "IDOVIR model 'octagon' (Oktagon2026_1.glb), LOD0",
        "sampling": "area-weighted uniform on triangles",
        "colour": "texture lookup at the interpolated UV, times the material base colour",
        "point_source_id": "index of the mesh primitive in the GLB",
        "tool": "tools/build_geoparquet.py",
    }
    pipeline = [
        {"type": "readers.las", "filename": str(las_path), "override_srs": "EPSG:32635+3855"},
        {
            "type": "writers.copc",
            "filename": str(copc_path),
            "a_srs": "EPSG:32635+3855",
            "scale_x": 0.001,
            "scale_y": 0.001,
            "scale_z": 0.001,
            "offset_x": "auto",
            "offset_y": "auto",
            "offset_z": "auto",
            "system_id": "SYNTHETIC MESH SAMPLE",
            "software_id": "Portolan POC build_geoparquet",
            "vlrs": [
                {
                    "description": "Synthetic mesh sample, no scan",
                    "record_id": 1,
                    "user_id": "portolan-poc",
                    "data": base64.b64encode(json.dumps(note).encode()).decode(),
                }
            ],
        },
    ]
    copc_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    subprocess.run(["pdal", "pipeline", "--stdin"], input=json.dumps(pipeline), text=True, check=True)
    return {"pdal_seconds": round(time.perf_counter() - started, 2), "note_vlr": note}


def raw_vlrs(path: Path) -> dict:
    """Read the VLR and EVLR headers from the LAS 1.4 bytes.

    The COPC spec says the "copc" info VLR (record 1) is the first VLR, and
    the "copc" hierarchy EVLR has record 1000. PDAL does not list them, so
    the tool reads them from the file.
    """
    data = path.read_bytes()
    header_size = struct.unpack("<H", data[94:96])[0]
    vlr_count = struct.unpack("<I", data[100:104])[0]
    evlr_start, evlr_count = struct.unpack("<QI", data[235:247])
    vlrs, at = [], header_size
    for _ in range(vlr_count):
        user_id = data[at + 2 : at + 18].rstrip(b"\0").decode()
        record_id, length = struct.unpack("<HH", data[at + 18 : at + 22])
        vlrs.append({"user_id": user_id, "record_id": record_id, "length": length})
        at += 54 + length
    evlrs, at = [], evlr_start
    for _ in range(evlr_count):
        user_id = data[at + 2 : at + 18].rstrip(b"\0").decode()
        record_id = struct.unpack("<H", data[at + 18 : at + 20])[0]
        length = struct.unpack("<Q", data[at + 20 : at + 28])[0]
        evlrs.append({"user_id": user_id, "record_id": record_id, "length": length})
        at += 60 + length
    first = vlrs[0] if vlrs else {}
    return {
        "vlrs": vlrs,
        "evlrs": evlrs,
        "copc_info_is_first_vlr": first.get("user_id") == "copc" and first.get("record_id") == 1,
        "copc_hierarchy_evlr": any(e["user_id"] == "copc" and e["record_id"] == 1000 for e in evlrs),
    }


def copc_facts(path: Path) -> dict:
    info = json.loads(subprocess.run(["pdal", "info", "--metadata", str(path)], capture_output=True, text=True, check=True).stdout)
    meta = info["metadata"]
    vlrs = [v for k, v in meta.items() if k.startswith("vlr_") and isinstance(v, dict)]
    summary = json.loads(subprocess.run(["pdal", "info", "--summary", str(path)], capture_output=True, text=True, check=True).stdout)["summary"]
    srs = meta.get("srs", {})
    return {
        "copc_flag": meta.get("copc"),
        "copc_info": meta.get("copc_info"),
        "point_count": meta.get("count"),
        "point_format": meta.get("dataformat_id"),
        "las_version": f"{meta.get('major_version')}.{meta.get('minor_version')}",
        "bounds": {k: meta.get(k) for k in ("minx", "miny", "minz", "maxx", "maxy", "maxz")},
        "scale": [meta.get("scale_x"), meta.get("scale_y"), meta.get("scale_z")],
        "system_id": meta.get("system_id"),
        "software_id": meta.get("software_id"),
        "srs_horizontal": srs.get("horizontal", "")[:60],
        "srs_vertical": srs.get("vertical", "")[:60],
        "srs_is_compound": "COMPD_CS" in srs.get("compoundwkt", "") or "COMPOUNDCRS" in srs.get("wkt", ""),
        "vlrs_pdal": [{"user_id": v.get("user_id"), "record_id": v.get("record_id"), "description": v.get("description")} for v in vlrs],
        "vlrs_raw": raw_vlrs(path),
        "dimensions": summary.get("dimensions"),
        "file_bytes": path.stat().st_size,
    }


# ---------------------------------------------------------------------------
# Measurements


def timed(con: duckdb.DuckDBPyConnection, sql: str, runs: int = 5) -> dict:
    times, result = [], None
    for _ in range(runs):
        started = time.perf_counter()
        result = con.sql(sql).fetchall()
        times.append(time.perf_counter() - started)
    return {"sql": sql, "result": [list(r) for r in result], "first_s": round(times[0], 4), "median_s": round(statistics.median(times), 4)}


def row_groups_to_read(path: Path, part: str | None, lod: int | None, window: tuple[float, float, float, float] | None) -> int:
    """Count the row groups that a reader can not skip from footer statistics alone."""
    meta = pq.ParquetFile(path).metadata
    names = [meta.schema.column(i).path for i in range(meta.num_columns)]
    index = {n: i for i, n in enumerate(names)}
    needed = 0
    for r in range(meta.num_row_groups):
        rg = meta.row_group(r)

        def stat(name: str) -> tuple:
            s = rg.column(index[name]).statistics
            return s.min, s.max

        if part is not None:
            lo, hi = stat("part_id")
            if not (lo <= part <= hi):
                continue
        if lod is not None:
            lo, hi = stat("lod")
            if not (lo <= lod <= hi):
                continue
        if window is not None:
            x0, y0, x1, y1 = window
            if stat("bbox.xmin")[0] > x1 or stat("bbox.xmax")[1] < x0 or stat("bbox.ymin")[0] > y1 or stat("bbox.ymax")[1] < y0:
                continue
        needed += 1
    return needed


def spatial_order(paths: list[Path]) -> dict:
    """Run the incubating spatial-order method of portolan-spec on each file."""
    if not MEASURE.exists():
        return {"skipped": f"{MEASURE} not found"}
    results = {}
    for path in paths:
        tmp = WORK / "spatial-order" / path.stem
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        (tmp / path.name).symlink_to(path)
        out = tmp / "result.csv"
        run = subprocess.run(["uv", "run", "-q", str(MEASURE), str(tmp), "--out", str(out)], capture_output=True, text=True)
        if run.returncode != 0 or not out.exists():
            results[path.name] = {"error": (run.stderr or run.stdout)[-400:]}
            continue
        import csv

        with out.open() as handle:
            results[path.name] = next(csv.DictReader(handle))
    return results


def gdal_probe(path: Path) -> dict:
    run = subprocess.run(["ogrinfo", "-so", "-al", str(path)], capture_output=True, text=True)
    lines = run.stdout.splitlines()
    pick = [ln.strip() for ln in lines if ln.startswith(("Geometry:", "Feature Count:", "Extent:")) or "COMPOUNDCRS[" in ln or ln.startswith("PROJCRS[")]
    return {"returncode": run.returncode, "summary": pick, "stderr": run.stderr.strip()[-300:]}


def glb_zstd_bytes(paths: list[Path]) -> int:
    """Return the size of the GLBs after zstd level 1, the pyarrow default level."""
    import zstandard

    compressor = zstandard.ZstdCompressor(level=1)
    return sum(len(compressor.compress(p.read_bytes())) for p in paths)


def tool_versions() -> dict:
    def first_line(cmd: list[str]) -> str:
        run = subprocess.run(cmd, capture_output=True, text=True)
        return next((ln for ln in (run.stdout + run.stderr).splitlines() if ln.strip() and not ln.startswith("---")), "").strip()

    return {
        "python": sys.version.split()[0],
        "duckdb_python": duckdb.__version__,
        "duckdb_cli": first_line(["duckdb", "-no-agent", "--version"]),
        "gdal": first_line(["gdalinfo", "--version"]),
        "tippecanoe": first_line(["tippecanoe", "--version"]),
        "pdal": first_line(["pdal", "--version"]),
        "proj": pyproj.proj_version_str,
        **{lib: version(lib) for lib in ("pyarrow", "pyproj", "shapely", "trimesh", "laspy", "numpy", "pillow")},
    }


# ---------------------------------------------------------------------------
# Experiments


def experiment_per_lod(parts: list[dict], glbs: dict, project_id: str, crs: dict) -> dict:
    """Write one row per (part, LOD) and measure the size of the largest row."""
    path = EXPERIMENTS / "oktagon_mesh_per_lod.parquet"
    rows = []
    for part in parts:
        for lod in LODS:
            tris = np.concatenate([p.triangles for p in glbs[(part["id"], lod)].primitives])
            rows.append(MeshRow(part, lod, "*", "*", False, [1, 1, 1, 1], 0, tris))
    rows = sorted(rows, key=lambda r: (r.part["id"], r.lod))
    started = time.perf_counter()
    try:
        biggest = write_mesh_parquet(path, rows, project_id, crs, rows_per_group=1)
    except Exception as error:  # noqa: BLE001
        return {"written": False, "error": repr(error)}
    facts = {"written": True, "write_s": round(time.perf_counter() - started, 2), "max_geometry_bytes": biggest, **footer_facts(path)}
    con = duckdb.connect()
    con.sql("LOAD spatial")
    try:
        facts["duckdb_read_octagon_lod0"] = timed(
            con, f"SELECT triangle_count, ST_NPoints(geometry) FROM '{path}' WHERE part_id = 'octagon' AND lod = 0", runs=3
        )
    except Exception as error:  # noqa: BLE001
        facts["duckdb_read_octagon_lod0"] = {"error": repr(error)[:400]}
    try:
        facts["duckdb_is_valid_stairs_lod2"] = con.sql(
            f"SELECT ST_IsValid(geometry) FROM '{path}' WHERE part_id = 'stairs' AND lod = 2"
        ).fetchall()[0][0]
    except Exception as error:  # noqa: BLE001
        facts["duckdb_is_valid_stairs_lod2"] = repr(error)[:300]
    return facts


def experiment_surface_types(glb: GlbFacts, crs: dict) -> dict:
    """Try POLYHEDRALSURFACE Z and TIN Z with DuckDB, pyarrow, and GDAL."""
    tris = np.concatenate([p.triangles for p in glb.primitives])
    results: dict = {"sample": glb.path.name, "triangles": len(tris)}
    con = duckdb.connect()
    con.sql("LOAD spatial")
    variants = {
        "MultiPolygon Z": multipolygon_z(tris),
        "PolyhedralSurface Z": triangles_wkb(tris, WKB_POLYHEDRALSURFACE_Z, WKB_POLYGON_Z),
        "TIN Z": triangles_wkb(tris, WKB_TIN_Z, WKB_TRIANGLE_Z),
    }
    box = np.array([[*tris.reshape(-1, 3).min(axis=0), *tris.reshape(-1, 3).max(axis=0)]])
    for name, wkb in variants.items():
        slug = name.split()[0].lower()
        entry: dict = {"wkb_bytes": len(wkb)}
        # DuckDB parses the WKB.
        try:
            entry["duckdb_parse"] = con.execute("SELECT ST_GeometryType(ST_GeomFromWKB(?)), ST_NPoints(ST_GeomFromWKB(?))", [wkb, wkb]).fetchall()[0]
        except Exception as error:  # noqa: BLE001
            entry["duckdb_parse"] = f"error: {str(error).splitlines()[0][:200]}"
        # pyarrow writes a native GEOMETRY column.
        native = EXPERIMENTS / f"surface_{slug}_native.parquet"
        try:
            write_geoparquet(native, {"id": pa.array(["stairs"])}, [wkb], box, [name], crs, 1, True, native=True)
            stats = pq.ParquetFile(native).metadata.row_group(0).column(1).geo_statistics
            entry["pyarrow_native_write"] = {"ok": True, "geospatial_types": None if stats is None else stats.geospatial_types}
        except Exception as error:  # noqa: BLE001
            entry["pyarrow_native_write"] = {"ok": False, "error": str(error)[:200]}
        # DuckDB reads the native file back.
        try:
            entry["duckdb_read_native"] = con.sql(f"SELECT ST_GeometryType(geometry) FROM '{native}'").fetchall()[0][0]
        except Exception as error:  # noqa: BLE001
            entry["duckdb_read_native"] = f"error: {str(error).splitlines()[0][:200]}"
        # DuckDB writes its own GeoParquet 2.0 file.
        duck_out = EXPERIMENTS / f"surface_{slug}_duckdb.parquet"
        try:
            con.execute("CREATE OR REPLACE TEMP TABLE surface AS SELECT ST_GeomFromWKB(?) AS geometry", [wkb])
            con.sql(f"COPY surface TO '{duck_out}' (FORMAT parquet, GEOPARQUET_VERSION 'V2')")
            geo = json.loads(pq.ParquetFile(duck_out).metadata.metadata[b"geo"])
            entry["duckdb_write_v2"] = {"ok": True, "geometry_types": geo["columns"]["geometry"]["geometry_types"]}
        except Exception as error:  # noqa: BLE001
            entry["duckdb_write_v2"] = {"ok": False, "error": str(error).splitlines()[0][:200]}
        # GDAL reads the pyarrow file and writes its own GeoParquet file.
        entry["gdal_read_native"] = gdal_probe(native) if native.exists() else None
        gdal_out = EXPERIMENTS / f"surface_{slug}_gdal.parquet"
        gdal_out.unlink(missing_ok=True)
        if native.exists():
            run = subprocess.run(["ogr2ogr", "-f", "Parquet", str(gdal_out), str(native)], capture_output=True, text=True)
            if run.returncode == 0 and gdal_out.exists():
                geo = json.loads(pq.ParquetFile(gdal_out).metadata.metadata[b"geo"])
                column = geo["columns"][geo["primary_column"]]
                entry["gdal_write"] = {"ok": True, "geo_version": geo["version"], "geometry_types": column["geometry_types"]}
            else:
                entry["gdal_write"] = {"ok": False, "error": (run.stderr or run.stdout).strip()[-300:]}
        results[name] = entry
    return results


# ---------------------------------------------------------------------------
# Main


def main() -> None:
    started_all = time.perf_counter()
    placement = Placement(ROOT / "tools" / "placement.json")
    registry = json.loads((ROOT / "staging" / "parts.json").read_text())
    parts = registry["parts"]
    project_id = registry["project_id"]
    crs3 = placement.projjson(placement.crs_3d)
    crs2 = placement.projjson(placement.crs_2d)
    for folder in (WORK, EXPERIMENTS, REPORTS):
        folder.mkdir(parents=True, exist_ok=True)
    report: dict = {"tools": tool_versions(), "placement_pipeline": placement.pipeline}
    check = placement.to_world(np.zeros((1, 3)))[0]
    report["placement_check_origin"] = {
        "easting": round(float(check[0]), 4),
        "northing": round(float(check[1]), 4),
        "height_egm2008": round(float(check[2]), 4),
        "expected": [placement.easting, placement.northing, placement.ground_h],
    }

    print("read GLBs")
    glbs = {(p["id"], lod): read_glb(MESH / f"{p['id']}_lod{lod}.glb", placement) for p in parts for lod in LODS}
    report["glb"] = {
        f"lod{lod}": {
            "files": len(parts),
            "bytes": sum(glbs[(p["id"], lod)].bytes for p in parts),
            "image_bytes": sum(glbs[(p["id"], lod)].image_bytes for p in parts),
            "triangles": sum(glbs[(p["id"], lod)].triangles for p in parts),
            "triangle_primitives": sum(glbs[(p["id"], lod)].triangle_primitives for p in parts),
            "line_primitives_skipped": sum(glbs[(p["id"], lod)].line_primitives for p in parts),
            "textured_primitives": sum(glbs[(p["id"], lod)].uv_primitives for p in parts),
        }
        for lod in LODS
    }
    report["glb"]["texture_images_lod0"] = {
        p["id"]: [list(s) for s in glbs[(p["id"], 0)].image_sizes] for p in parts
    }

    # 1. Mesh GeoParquet.
    print("mesh parquet")
    rows = mesh_rows(parts, glbs, placement)
    mesh_path = OUT_3D / "oktagon_mesh.parquet"
    t0 = time.perf_counter()
    # The global Hilbert order is the only order that passes the draft
    # spatial-order method. The report compares it with two other orders.
    biggest = write_mesh_parquet(mesh_path, order_rows(rows, "hilbert"), project_id, crs3, MESH_ROWS_PER_GROUP)
    mesh = {
        "path": str(mesh_path.relative_to(ROOT)),
        "row_order": "Hilbert index of the row bbox center (2D, 16 bit grid over 32 m around the anchor)",
        "chunk_triangles": CHUNK_TRIANGLES,
        "write_s": round(time.perf_counter() - t0, 2),
        "max_geometry_bytes": biggest,
        "triangles": int(sum(len(r.triangles) for r in rows)),
        **footer_facts(mesh_path),
    }
    glb_total = sum(report["glb"][f"lod{lod}"]["bytes"] for lod in LODS)
    glb_images = sum(report["glb"][f"lod{lod}"]["image_bytes"] for lod in LODS)
    mesh["size_vs_glb"] = {
        "glb_bytes_all_lods": glb_total,
        "glb_bytes_without_images": glb_total - glb_images,
        "parquet_over_glb": round(mesh["file_bytes"] / glb_total, 3),
        "parquet_over_glb_without_images": round(mesh["file_bytes"] / (glb_total - glb_images), 3),
        "glb_bytes_zstd_level1": glb_zstd_bytes([glbs[(p["id"], lod)].path for p in parts for lod in LODS]),
        "texture_bytes_lost": glb_images,
        "uv_and_normal_attributes_lost": True,
    }
    alternates = {}
    for mode in ("part-lod", "lod-hilbert"):
        alternates[mode] = EXPERIMENTS / f"oktagon_mesh_order_{mode}.parquet"
        write_mesh_parquet(alternates[mode], order_rows(rows, mode), project_id, crs3, MESH_ROWS_PER_GROUP)

    con = duckdb.connect()
    con.sql("LOAD spatial")
    centre = (placement.easting, placement.northing)
    window = (centre[0] + 2.0, centre[1] + 2.0, centre[0] + 3.0, centre[1] + 3.0)
    window_sql = (
        f"bbox.xmin <= {window[2]} AND bbox.xmax >= {window[0]} AND bbox.ymin <= {window[3]} AND bbox.ymax >= {window[1]}"
    )
    queries = {}
    for label, path in (("hilbert (primary)", mesh_path), *alternates.items()):
        queries[label] = {
            "read_part_coloumn_lod0": {
                **timed(con, f"SELECT count(*), sum(triangle_count), sum(ST_NPoints(geometry)) FROM '{path}' WHERE part_id = 'coloumn' AND lod = 0"),
                "row_groups_needed": row_groups_to_read(path, "coloumn", 0, None),
            },
            "read_part_octagon_lod2": {
                **timed(con, f"SELECT count(*), sum(triangle_count), sum(ST_NPoints(geometry)) FROM '{path}' WHERE part_id = 'octagon' AND lod = 2"),
                "row_groups_needed": row_groups_to_read(path, "octagon", 2, None),
            },
            "window_1m_lod0": {
                **timed(con, f"SELECT count(*), sum(triangle_count) FROM '{path}' WHERE lod = 0 AND {window_sql}"),
                "row_groups_needed": row_groups_to_read(path, None, 0, window),
            },
            "full_scan": timed(con, f"SELECT count(*), sum(ST_NPoints(geometry)) FROM '{path}'", runs=3),
            "row_groups_total": pq.ParquetFile(path).metadata.num_row_groups,
        }
    mesh["duckdb_queries"] = queries
    mesh["duckdb_validity"] = con.sql(
        f"SELECT count(*) FILTER (WHERE ST_IsValid(geometry)) AS valid, count(*) AS total FROM '{mesh_path}' WHERE lod = 2"
    ).fetchall()[0]
    mesh["gdal"] = gdal_probe(mesh_path)
    report["mesh_parquet"] = mesh

    print("experiments")
    report["experiment_per_lod_rows"] = experiment_per_lod(parts, glbs, project_id, crs3)
    report["experiment_surface_types"] = experiment_surface_types(glbs[("stairs", 2)], crs3)

    # 2. Footprints.
    print("footprints")
    fp_rows = []
    for part in parts:
        t0 = time.perf_counter()
        geom, zmin, zmax, tris, kept = footprint(glbs[(part["id"], 0)])
        fp_rows.append(
            {
                "part": part,
                "geom": geom,
                "z_min": zmin,
                "z_max": zmax,
                "triangles": tris,
                "kept": kept,
                "seconds": round(time.perf_counter() - t0, 2),
            }
        )
    centers = np.array([shapely.centroid(r["geom"]).coords[0] for r in fp_rows])
    order = np.argsort(hilbert_of(centers[:, 0], centers[:, 1], placement), kind="stable")
    fp_rows = [fp_rows[i] for i in order]
    fp_path = OUT_FP / "oktagon_footprints.parquet"
    boxes = np.array([[b[0], b[1], r["z_min"], b[2], b[3], r["z_max"]] for r in fp_rows for b in [shapely.bounds(r["geom"])]])
    types = sorted({r["geom"].geom_type for r in fp_rows})
    write_geoparquet(
        fp_path,
        {
            "part_id": pa.array([r["part"]["id"] for r in fp_rows]),
            "title": pa.array([r["part"]["title"] for r in fp_rows]),
            "kind": pa.array([r["part"]["kind"] for r in fp_rows]),
            "z_min": pa.array([round(r["z_min"], 3) for r in fp_rows], pa.float64()),
            "z_max": pa.array([round(r["z_max"], 3) for r in fp_rows], pa.float64()),
            "height": pa.array([round(r["z_max"] - r["z_min"], 3) for r in fp_rows], pa.float64()),
            "area_m2": pa.array([round(r["geom"].area, 3) for r in fp_rows], pa.float64()),
            "source_lod": pa.array([0] * len(fp_rows), pa.int8()),
            "idovir_project_id": pa.array([project_id] * len(fp_rows)),
            **{f"idovir_{k}": pa.array([r["part"].get(k) for r in fp_rows], pa.string()) for k in ID_FIELDS},
            "idovir_resource_ref": pa.array([r["part"].get("resource_ref") for r in fp_rows], pa.int32()),
        },
        [shapely.to_wkb(r["geom"], flavor="iso") for r in fp_rows],
        boxes,
        types,
        crs2,
        rows_per_group=150_000,
        three_d=False,
    )
    report["footprints_parquet"] = {
        "path": str(fp_path.relative_to(ROOT)),
        "method": "union of the LOD0 triangles projected to the ground plane, GEOS union_all with a 1 mm grid",
        "per_part": [
            {
                "part_id": r["part"]["id"],
                "geometry_type": r["geom"].geom_type,
                "vertices": int(shapely.get_num_coordinates(r["geom"])),
                "area_m2": round(r["geom"].area, 3),
                "z_min": round(r["z_min"], 3),
                "z_max": round(r["z_max"], 3),
                "height": round(r["z_max"] - r["z_min"], 3),
                "triangles": r["triangles"],
                "triangles_with_ground_area": r["kept"],
                "union_s": r["seconds"],
            }
            for r in fp_rows
        ],
        **footer_facts(fp_path),
        "gdal": gdal_probe(fp_path),
    }

    print("pmtiles")
    seq = WORK / "oktagon_footprints_4326.geojsonl"
    seq.unlink(missing_ok=True)
    subprocess.run(
        ["ogr2ogr", "-f", "GeoJSONSeq", "-t_srs", "EPSG:4326", "-lco", "COORDINATE_PRECISION=9",
         "-select", "part_id,title,kind,z_min,z_max,height,area_m2,idovir_resource_id", str(seq), str(fp_path)],
        check=True,
    )
    pmtiles_path = OUT_FP / "oktagon_footprints.pmtiles"
    layer = "oktagon_footprints"
    subprocess.run(
        ["tippecanoe", "-o", str(pmtiles_path), "--force", "-l", layer, "-n", "Oktagon footprints",
         "-Z", "14", "-z", "22", "--no-tiny-polygon-reduction", "--no-feature-limit", "--no-tile-size-limit",
         "--quiet", str(seq)],
        check=True,
    )
    style_path = OUT_FP / "styles" / "oktagon_footprints.json"
    write_style(style_path, layer)
    report["footprints_pmtiles"] = {
        "path": str(pmtiles_path.relative_to(ROOT)),
        "style": str(style_path.relative_to(ROOT)),
        "tippecanoe_args": "-Z 14 -z 22 --no-tiny-polygon-reduction --no-feature-limit --no-tile-size-limit",
        **pmtiles_header(pmtiles_path),
    }

    # 3. COPC.
    print("copc")
    rng = np.random.default_rng(SEED)
    t0 = time.perf_counter()
    sample = sample_surface(glbs[("octagon", 0)], COPC_POINTS, rng)
    sample_s = round(time.perf_counter() - t0, 2)
    copc_path = OUT_3D / "oktagon_sample.copc.laz"
    write = write_copc(sample, WORK / "oktagon_sample.las", copc_path, placement)
    report["copc"] = {
        "path": str(copc_path.relative_to(ROOT)),
        "synthetic": True,
        "points_requested": COPC_POINTS,
        "seed": SEED,
        "surface_area_m2": round(sample["surface_area_m2"], 3),
        "mean_spacing_m": round(float(np.sqrt(sample["surface_area_m2"] / COPC_POINTS)), 4),
        "colour_from_points": sample["colour_from"],
        "sample_s": sample_s,
        **write,
        **copc_facts(copc_path),
        "source_glb_bytes": glbs[("octagon", 0)].bytes,
    }

    print("spatial order")
    report["spatial_order"] = spatial_order([mesh_path, *alternates.values(), fp_path])
    report["total_s"] = round(time.perf_counter() - started_all, 1)
    out = REPORTS / "geoparquet.json"
    out.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
