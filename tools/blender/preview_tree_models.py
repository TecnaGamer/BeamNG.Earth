"""Offline contact renders of actual exported DAE LOD0 meshes (Blender background)."""
import bpy
import math
import sys
from pathlib import Path
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/trees_europe"
OUT = ROOT / "dist/tree-model-preview"
OUT.mkdir(parents=True, exist_ok=True)


def material(name, path, foliage=False, bark_species=None):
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
    if bark_species:
        normal_tex = nodes.new('ShaderNodeTexImage')
        normal_tex.image = bpy.data.images.load(str(ROOT / 'dist/tree-bark-preview' / (bark_species + '.normal_gl.png')), check_existing=True)
        normal_tex.image.colorspace_settings.name = 'Non-Color'
        normal = nodes.new('ShaderNodeNormalMap')
        links.new(normal_tex.outputs['Color'], normal.inputs['Color'])
        links.new(normal.outputs['Normal'], p.inputs['Normal'])
        rough = nodes.new('ShaderNodeTexImage')
        rough.image = bpy.data.images.load(str(ROOT / 'dist/tree-bark-preview' / (bark_species + '.rough.png')), check_existing=True)
        rough.image.colorspace_settings.name = 'Non-Color'
        links.new(rough.outputs['Color'], p.inputs['Roughness'])
    return m


args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
if '--tall' in args:
    specimens = [f'{s}_tall_{v}' for s in ('oak', 'maple', 'birch', 'beech') for v in ('a', 'b')]
elif '--trunks' in args:
    specimens = ['oak_a', 'oak_b', 'beech_tall_a', 'beech_tall_b']
else:
    specimens = [s + '_a' for s in ('oak', 'maple', 'birch', 'beech', 'apple', 'pear', 'cherry', 'plum')]

for specimen in specimens:
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.wm.collada_import(filepath=str(ASSETS / f"bne_tree_{specimen}_bark_v2.dae"))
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
            bark_species = next((s for s in ('oak', 'maple', 'birch', 'beech') if 'bark_' + s in mat.name), None)
            source = ROOT / ('tools/tree_assets/foliage_atlas.png' if leaf else
                             'dist/tree-bark-preview/' + bark_species + '.color.png' if bark_species else
                             'dist/tree-textures/bark_willow/bark_willow_diff_2k.png')
            ob.data.materials[i] = material(mat.name, source, leaf, bark_species)
    points = [ob.matrix_world @ Vector(c) for ob in visible for c in ob.bound_box]
    h = max(p.z for p in points)
    # A 1.8 m scale marker makes the tall variants' size readable in an individually framed render.
    bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=.16, depth=1.4, location=(-1.7, -1.4, .7))
    marker = bpy.context.object
    marker_mat = bpy.data.materials.new('scale_marker')
    marker_mat.diffuse_color = (.7, .15, .05, 1)
    marker.data.materials.append(marker_mat)
    bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, radius=.2, location=(-1.7, -1.4, 1.6))
    bpy.context.object.data.materials.append(marker_mat)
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
    if '--trunks' in args:
        camera.location = (6, -12, 3.5)
        camera.rotation_euler = (Vector((0, 0, 3.5)) - camera.location).to_track_quat('-Z', 'Y').to_euler()
        camera.data.ortho_scale = 8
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
    filename = specimen + ('_trunk' if '--trunks' in args else '')
    scene.render.filepath = str(OUT / (filename + '.png'))
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT / (filename + '.blend')))
    bpy.ops.render.render(write_still=True)
