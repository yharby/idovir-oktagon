"""Decimate a GLB with Blender, for the coarse levels of detail.

meshoptimizer stops at texture seams, so on the Octagon models it keeps about
a third of the triangles at any target. Blender's collapse decimation goes
past seams and reaches the target ratio.

    blender -b -P tools/blender_decimate.py -- <in.glb> <out.glb> <ratio> [min_tris]

Each mesh object keeps at least min_tris triangles. An object with fewer
triangles than min_tris stays whole. Low-poly parts such as the stairs (182
triangles) lose their shape at 5 percent, and they cost little to draw.
"""
import sys

import bpy

args = sys.argv[sys.argv.index("--") + 1:]
src, dst, ratio = args[0], args[1], float(args[2])
min_tris = int(args[3]) if len(args) > 3 else 0

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)

for obj in bpy.context.scene.objects:
    if obj.type != "MESH":
        continue
    # The "_edges" meshes are line primitives that outline each part. They
    # have no faces, so decimation leaves them as they are.
    if len(obj.data.polygons) == 0:
        continue
    tris = sum(len(poly.vertices) - 2 for poly in obj.data.polygons)
    obj_ratio = max(ratio, min(1.0, min_tris / tris))
    if obj_ratio >= 1.0:
        continue
    mod = obj.modifiers.new("decimate", "DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = obj_ratio
    mod.use_collapse_triangulate = True
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)

bpy.ops.export_scene.gltf(
    filepath=dst,
    export_format="GLB",
    export_yup=True,
    export_apply=True,
)
