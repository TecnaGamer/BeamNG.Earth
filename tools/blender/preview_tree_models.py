"""Offline contact renders of actual exported DAE LOD0 meshes (Blender background)."""
import bpy
import math
from pathlib import Path
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/trees_europe"
OUT = ROOT / "dist/tree-model-preview"
OUT.mkdir(parents=True, exist_ok=True)


def material(name, path, foliage=False):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    nodes, links = m.node_tree.nodes, m.node_tree.links
    p = nodes.get("Principled BSDF")
    p.inputs["Roughness"].default_value = .85
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(path), check_existing=True)
    links.new(tex.outputs["Color"], p.inputs["Base Color"])
    if foliage:
        links.new(tex.outputs["Alpha"], p.inputs["Alpha"])
        m.surface_render_method = 'DITHERED'
    return m


for species in ("oak", "maple", "birch", "beech", "apple", "pear", "cherry", "plum"):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.wm.collada_import(filepath=str(ASSETS / f"bne_tree_{species}_a.dae"))
    visible = []
    for ob in list(bpy.data.objects):
        if ob.type != "MESH":
            continue
        if not ob.name.endswith("160"):
            ob.hide_render = True
            continue
        visible.append(ob)
        for i, mat in enumerate(ob.data.materials):
            leaf = "foliage" in mat.name
            ob.data.materials[i] = material(mat.name, ROOT / ("tools/tree_assets/foliage_atlas.png" if leaf else
                "dist/tree-textures/bark_willow/bark_willow_diff_2k.png"), leaf)
    points = [ob.matrix_world @ Vector(c) for ob in visible for c in ob.bound_box]
    h = max(p.z for p in points)
    bpy.ops.mesh.primitive_plane_add(size=200)
    ground = bpy.context.object
    ground_mat = bpy.data.materials.new("preview_ground")
    ground_mat.diffuse_color = (.16, .19, .12, 1)
    ground.data.materials.append(ground_mat)
    bpy.ops.object.light_add(type="AREA", location=(-h, -h, h * 1.8))
    bpy.context.object.data.energy = h * h * 55
    bpy.context.object.data.shape = 'DISK'
    bpy.context.object.data.size = h
    bpy.ops.object.camera_add(location=(h * 1.4, -h * 2.8, h * .85))
    camera = bpy.context.object
    camera.rotation_euler = (Vector((0, 0, h * .48)) - camera.location).to_track_quat('-Z', 'Y').to_euler()
    camera.data.type = 'ORTHO'
    span = max(max(p.x for p in points) - min(p.x for p in points),
               max(p.y for p in points) - min(p.y for p in points))
    camera.data.ortho_scale = max(h * 1.35, span * 1.65)
    scene = bpy.context.scene
    scene.camera = camera
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 24
    scene.cycles.use_denoising = True
    scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (.65, .74, .85, 1)
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = .7
    scene.render.resolution_x, scene.render.resolution_y = 450, 550
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = str(OUT / (species + '.png'))
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT / (species + '.blend')))
    bpy.ops.render.render(write_still=True)
