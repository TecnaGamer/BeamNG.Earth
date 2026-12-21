"""The Blender half of tools/build_india_props.py: run inside Blender (5.2+, background), it writes the meshes of
India's roadside props as JSON (triangles with normals and UVs, in metres, z up) and their colour textures as PNG
into an output folder, which build_india_props.py turns into the mod's COLLADA shapes and materials.

    blender -b --factory-startup --python-exit-code 1 -P tools/blender_india_props.py -- OUT_DIR [SHELTER_GLTF]

The kilometre stone is modelled here (a 0.5 x 0.22 m body, 0.75 m straight then a half-disc top, bevelled edges, on
a 0.62 x 0.32 x 0.14 m plinth) and its paint baked from a procedural material (Cycles, diffuse colour only: white
lime wash, grime toward the ground, the cap yellow for a National and green for a State Highway).
The bus shelter is Mohit_3dWorld's "indian_ Yatri Pratikshalaya 3D Model" (Sketchfab, CC BY 4.0; CREDITS.md and
in_shelters/SHELTER.NOTICE.md), its glTF given as the second argument: scaled to 3.0 m high, its base on the ground,
turned so its open side faces local -x (the street, as shelters.py expects), its base colour map resampled to
1024 px; the normal, roughness and emissive maps are left out (nearly flat / constant).
"""
import json
import math
import os
import sys

import bpy
import bmesh
import mathutils

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT = ARGS[0]
SHELTER_SRC = ARGS[1] if len(ARGS) > 1 else None
STONE_W, STONE_D, STONE_STRAIGHT, STONE_R = 0.5, 0.22, 0.75, 0.25
PLINTH = (0.62, 0.32, 0.14)
STONE_SINK = 0.10           # m the plinth sits in the ground (the catalog height is the stone over the ground)
SHELTER_H, SHELTER_SINK = 3.0, 0.05
CAPS = {"nh": (0.95, 0.70, 0.05, 1.0), "sh": (0.05, 0.42, 0.18, 1.0)}


def export_tris(me, dz=0.0):
    me.calc_loop_triangles()
    uv = me.uv_layers.active.data
    return [{"v": [[c.x, c.y, c.z + dz] for c in (me.vertices[i].co for i in t.vertices)],
             "n": [list(me.loops[l].normal) for l in t.loops], "uv": [list(uv[l].uv) for l in t.loops]}
            for t in me.loop_triangles]


def stone_mesh():
    bm = bmesh.new()
    segs = 12
    pts = [(-STONE_W / 2, 0.0), (STONE_W / 2, 0.0), (STONE_W / 2, STONE_STRAIGHT)]
    for i in range(1, segs):
        a = math.pi * i / segs
        pts.append((STONE_R * math.cos(a), STONE_STRAIGHT + STONE_R * math.sin(a)))
    pts.append((-STONE_W / 2, STONE_STRAIGHT))
    v0 = [bm.verts.new((x, -STONE_D / 2, z)) for x, z in pts]
    v1 = [bm.verts.new((x, STONE_D / 2, z)) for x, z in pts]
    bm.faces.new(list(reversed(v0)))
    bm.faces.new(v1)
    n = len(pts)
    for i in range(n):
        bm.faces.new((v0[i], v0[(i + 1) % n], v1[(i + 1) % n], v1[i]))
    pw, pd, ph = PLINTH
    lo, hi = (-pw / 2, -pd / 2, -0.02), (pw / 2, pd / 2, ph)
    c = [bm.verts.new((x, y, z)) for z in (lo[2], hi[2]) for y in (lo[1], hi[1]) for x in (lo[0], hi[0])]
    at = lambda x, y, z: c[z * 4 + y * 2 + x]
    for q in (((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((1, 1, 0), (0, 1, 0), (0, 1, 1), (1, 1, 1)),
              ((0, 1, 0), (0, 0, 0), (0, 0, 1), (0, 1, 1)), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)),
              ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)), ((0, 1, 0), (1, 1, 0), (1, 0, 0), (0, 0, 0))):
        bm.faces.new([at(*v) for v in q])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    edges = [e for e in bm.edges if all(v.co.z > -0.01 for v in e.verts)
             and abs(e.verts[0].co.y - e.verts[1].co.y) > 0.1]
    bmesh.ops.bevel(bm, geom=edges, offset=0.012, segments=2, profile=0.7, affect="EDGES")
    me = bpy.data.meshes.new("stone")
    bm.to_mesh(me)
    bm.free()
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:          # box projection: the paint is baked into these
        nrm = poly.normal
        ax = max(range(3), key=lambda i: abs(nrm[i]))
        for li in poly.loop_indices:
            co = me.vertices[me.loops[li].vertex_index].co
            u, v = {0: (co.y, co.z), 1: (co.x, co.z), 2: (co.x, co.y)}[ax]
            # the sides in v 0.06-0.9 by height, the tops and bottoms in their own strip above (no overlap: baked)
            # the cap's top, the plinth's top and the bottoms each in a strip of their own above the sides
            strip = 0.92 + 0.025 * (0 if nrm[2] < 0 else 1 if co.z < 0.5 else 2)
            top = strip + (v + 0.2) * 0.06
            uv.data[li].uv = ((u + 0.5) * 0.5, top if ax == 2 else ((v + 0.1) * 0.8) % 1.0)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    ob = bpy.data.objects.new("stone", me)
    bpy.context.scene.collection.objects.link(ob)
    with bpy.context.temp_override(object=ob, active_object=ob, selected_objects=[ob], selected_editable_objects=[ob]):
        bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))
    return ob


def stone_material(name, cap_rgb):
    m = bpy.data.materials.new(name)
    nodes, links = m.node_tree.nodes, m.node_tree.links
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    geo = nodes.new("ShaderNodeNewGeometry")
    sep = nodes.new("ShaderNodeSeparateXYZ")
    links.new(geo.outputs["Position"], sep.inputs[0])

    def math_node(op, a=None, b=None, value=None):
        nd = nodes.new("ShaderNodeMath")
        nd.operation = op
        if a is not None:
            links.new(a, nd.inputs[0])
        if b is not None:
            links.new(b, nd.inputs[1])
        if value is not None:
            nd.inputs[1].default_value = value
        return nd

    def mix(fac, a, b_rgb):
        nd = nodes.new("ShaderNodeMixRGB")
        nd.inputs[2].default_value = b_rgb
        links.new(fac, nd.inputs[0])
        if isinstance(a, tuple):
            nd.inputs[1].default_value = a
        else:
            links.new(a, nd.inputs[1])
        return nd

    cap = math_node("GREATER_THAN", sep.outputs["Z"], value=STONE_STRAIGHT - 0.005)
    plinth = math_node("LESS_THAN", sep.outputs["Z"], value=PLINTH[2] + 0.005)
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value, noise.inputs["Detail"].default_value = 9.0, 6.0
    speck = nodes.new("ShaderNodeTexNoise")
    speck.inputs["Scale"].default_value, speck.inputs["Detail"].default_value = 40.0, 4.0
    inv = math_node("SUBTRACT", None, sep.outputs["Z"])
    inv.inputs[0].default_value = 1.0
    grime = math_node("MULTIPLY", inv.outputs[0], noise.outputs["Fac"])
    grime = math_node("MULTIPLY", grime.outputs[0], value=0.55)
    body = mix(grime.outputs[0], (0.86, 0.85, 0.80, 1.0), (0.42, 0.38, 0.30, 1.0))
    sf = math_node("MULTIPLY", speck.outputs["Fac"], value=0.35)
    body = mix(sf.outputs[0], body.outputs[0], (0.70, 0.68, 0.62, 1.0))
    body = mix(cap.outputs[0], body.outputs[0], cap_rgb)
    body = mix(plinth.outputs[0], body.outputs[0], (0.36, 0.35, 0.33, 1.0))
    links.new(body.outputs[0], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.8
    img = bpy.data.images.new(name + "_bake", 512, 512)
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = img
    nodes.active = tex
    return m, img


def build_stone():
    sc = bpy.context.scene
    ob = stone_mesh()
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 16
    sc.render.bake.use_pass_direct = sc.render.bake.use_pass_indirect = False
    sc.render.bake.margin = 8
    for key, rgb in CAPS.items():
        m, img = stone_material("stone_" + key, rgb)
        ob.data.materials.clear()
        ob.data.materials.append(m)
        with bpy.context.temp_override(object=ob, active_object=ob, selected_objects=[ob],
                                       selected_editable_objects=[ob]):
            assert bpy.ops.object.bake(type="DIFFUSE") == {"FINISHED"}
        img.filepath_raw = os.path.join(OUT, f"stone_{key}.color.png")
        img.file_format = "PNG"
        img.save()
    tris = export_tris(ob.data, dz=-STONE_SINK)
    json.dump({"tris": tris}, open(os.path.join(OUT, "stone_mesh.json"), "w"))
    return {"stone_tris": len(tris), "stone_dims": list(ob.dimensions)}


def build_shelter():
    bpy.ops.import_scene.gltf(filepath=SHELTER_SRC)
    obs = [o for o in bpy.data.objects if o.type == "MESH" and o.name != "stone"]
    assert len(obs) == 1, obs
    ob = obs[0]
    bpy.context.view_layer.update()
    mw = ob.matrix_world.copy()
    ob.parent = None
    ob.matrix_world = mw
    with bpy.context.temp_override(object=ob, active_object=ob, selected_objects=[ob], selected_editable_objects=[ob]):
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    me = ob.data
    xs = [v.co.x for v in me.vertices]
    ys = [v.co.y for v in me.vertices]
    zs = [v.co.z for v in me.vertices]
    s = SHELTER_H / (max(zs) - min(zs))
    cx, cy, z0 = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, min(zs)
    # scale, base on the ground, then turn -90 deg about z: the source's open side (-y) faces -x
    for v in me.vertices:
        x, y, z = (v.co.x - cx) * s, (v.co.y - cy) * s, (v.co.z - z0) * s
        v.co = (y, -x, z)


    me.update()
    tris = export_tris(me, dz=-SHELTER_SINK)
    for t in tris:            # the stored loop normals are the source's: turn them too
        t["n"] = [[n[1], -n[0], n[2]] for n in t["n"]]
    json.dump({"tris": tris}, open(os.path.join(OUT, "shelter_mesh.json"), "w"))
    img = next(i for i in bpy.data.images if "baseColor" in i.name)
    img.scale(1024, 1024)
    img.filepath_raw = os.path.join(OUT, "shelter.color.png")
    img.file_format = "PNG"
    img.save()
    xs = [v.co.x for v in me.vertices]
    ys = [v.co.y for v in me.vertices]
    return {"shelter_tris": len(tris), "shelter_x": [min(xs), max(xs)], "shelter_y": [min(ys), max(ys)]}


if __name__ == "__main__":
    bpy.ops.wm.read_factory_settings(use_empty=True)
    os.makedirs(OUT, exist_ok=True)
    report = build_stone()
    if SHELTER_SRC:
        report.update(build_shelter())
    print("@@JSON@@", json.dumps(report))
