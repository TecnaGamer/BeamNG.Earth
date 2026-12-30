"""Renders the review cells of tools/build_india_trees.py --review: run inside Blender (5.2+, background),

    blender -b --factory-startup --python-exit-code 1 -P tools/blender_india_trees_review.py -- REVIEW_DIR CELL_DIR [NAME ...]

For every <name>.json in REVIEW_DIR (the builder's intermediates: <name>_lod0..2.npz of the final triangles, the bark and
leaf atlases) it renders each level of detail from the front, the side and above (orthographic, Cycles, the leaf's alpha
as the engine's alpha test) into CELL_DIR/<name>_lod<i>_<view>.png; the builder joins them into the sheet.
"""
import json
import math
import os
import sys

import bpy
import numpy as np

ARGS = sys.argv[sys.argv.index("--") + 1:]
REVIEW, CELLS = ARGS[0], ARGS[1]
ONLY = set(ARGS[2:])
RES = 480


def material(name, bark_png, leaf_png):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nodes, links = m.node_tree.nodes, m.node_tree.links
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(leaf_png if leaf_png else bark_png)
    links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.8
    if leaf_png:
        links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        m.surface_render_method = "DITHERED"
    return m


def build(npz, mats):
    z = np.load(npz)
    P, N, UV, M = z["P"], z["N"], z["UV"], z["M"]
    n = len(P)
    me = bpy.data.meshes.new("t")
    me.vertices.add(n * 3)
    me.vertices.foreach_set("co", P.reshape(-1).astype(np.float32))
    me.loops.add(n * 3)
    me.loops.foreach_set("vertex_index", np.arange(n * 3, dtype=np.int32))
    me.polygons.add(n)
    me.polygons.foreach_set("loop_start", np.arange(n, dtype=np.int32) * 3)
    me.polygons.foreach_set("loop_total", np.full(n, 3, np.int32))
    for m in mats:
        me.materials.append(m)
    me.polygons.foreach_set("material_index", M.astype(np.int32))
    uv = me.uv_layers.new(name="UVMap")
    uv.data.foreach_set("uv", UV.reshape(-1).astype(np.float32))
    me.update(calc_edges=True)
    try:
        me.normals_split_custom_set(N.reshape(-1, 3).tolist())
    except Exception as e:
        print("custom normals:", e)
    ob = bpy.data.objects.new("tree", me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def render_cells(info):
    name = info["name"]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 20
    sc.cycles.device = "CPU"
    sc.cycles.use_denoising = False
    sc.render.resolution_x = sc.render.resolution_y = RES
    sc.render.film_transparent = False
    w = bpy.data.worlds.new("w")
    sc.world = w
    w.use_nodes = True
    bg = w.node_tree.nodes["Background"]
    bg.inputs[0].default_value = (0.62, 0.74, 0.90, 1)
    bg.inputs[1].default_value = 1.1
    sun = bpy.data.lights.new("sun", "SUN")
    sun.energy = 4.0
    so = bpy.data.objects.new("sun", sun)
    sc.collection.objects.link(so)
    so.rotation_euler = (math.radians(50), math.radians(10), math.radians(35))
    h, r = info["height"], info["crown_r"]
    span = max(h * 1.12, r * 2.3)
    gr = bpy.data.meshes.new("g")
    bpy.ops.mesh.primitive_circle_add(radius=r * 1.5, fill_type="NGON")
    g = bpy.context.active_object
    gm = bpy.data.materials.new("ground")
    gm.diffuse_color = (0.30, 0.25, 0.19, 1)
    gm.use_nodes = True
    next(n for n in gm.node_tree.nodes if n.type == "BSDF_PRINCIPLED").inputs["Base Color"].default_value = (0.30, 0.25, 0.19, 1)
    g.data.materials.append(gm)
    g.location.z = -0.02
    cam = bpy.data.cameras.new("c")
    cam.type = "ORTHO"
    cam.ortho_scale = span
    co = bpy.data.objects.new("c", cam)
    sc.collection.objects.link(co)
    sc.camera = co
    bark = os.path.join(REVIEW, name + "_bark.png")
    leaf = os.path.join(REVIEW, name + "_leaf.png") if info["has_leaf"] else None
    mats = [material("bark", bark, None)] + ([material("leaf", bark, leaf)] if leaf else [])
    for lod in range(3):
        ob = build(os.path.join(REVIEW, f"{name}_lod{lod}.npz"), mats)
        views = {"front": ((0, -span * 3, h / 2), (math.pi / 2, 0, 0), span),
                 "side": ((span * 3, 0, h / 2), (math.pi / 2, 0, math.pi / 2), span),
                 "top": ((0, 0, h + span * 3), (0, 0, 0), span)}
        for v, (loc, rot, sp) in views.items():
            co.location, co.rotation_euler, cam.ortho_scale = loc, rot, sp
            g.hide_render = v == "top"
            sc.render.filepath = os.path.join(CELLS, f"{name}_lod{lod}_{v}.png")
            bpy.ops.render.render(write_still=True)
        bpy.data.objects.remove(ob)


if __name__ == "__main__":
    os.makedirs(CELLS, exist_ok=True)
    for f in sorted(os.listdir(REVIEW)):
        if f.endswith(".json") and (not ONLY or f[:-5] in ONLY):
            render_cells(json.load(open(os.path.join(REVIEW, f))))
