"""Render a PNG thumbnail of one GLB with Blender's Workbench engine.

Portolan asks every collection for a thumbnail drawn with its default style.
For a textured model the default style is the model's own material, so the
thumbnail is a plain render: three-quarter view, studio light, no background.

    blender -b -P tools/blender_thumbnail.py -- <in.glb> <out.png> [size]
"""
import math
import sys

import bpy
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
src, dst = args[0], args[1]
size = int(args[2]) if len(args) > 2 else 512

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)

meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
corners = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
lo = Vector([min(c[i] for c in corners) for i in range(3)])
hi = Vector([max(c[i] for c in corners) for i in range(3)])
center = (lo + hi) / 2
radius = (hi - lo).length / 2

cam_data = bpy.data.cameras.new("cam")
cam_data.lens = 50
cam = bpy.data.objects.new("cam", cam_data)
bpy.context.scene.collection.objects.link(cam)
# Blender is Z-up after the glTF import. Look from the south-west, a little above.
direction = Vector((-math.cos(math.radians(35)), -math.sin(math.radians(35)) * 1.2, 0.45)).normalized()
distance = radius / math.tan(cam_data.angle / 2) * 1.05
cam.location = center + direction * distance
cam.rotation_euler = (center - cam.location).to_track_quat("-Z", "Y").to_euler()

scene = bpy.context.scene
scene.camera = cam
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE"
scene.display.shading.show_cavity = True
scene.render.film_transparent = True
scene.render.resolution_x = size
scene.render.resolution_y = size
scene.render.image_settings.file_format = "PNG"
scene.render.image_settings.color_mode = "RGBA"
scene.render.filepath = dst
bpy.ops.render.render(write_still=True)
