"""Phase 2/3 Cycles Raycast Bake: Project 3d.vilnius.lt Miesto realybes modelis (2022 m.)
photomesh onto clean Esamos situacijos pastatai LoD2 geometry for a spatial chunk.

Run via:
    blender --background --python scripts/bake_vilnius_lod2_textures.py -- --chunk-size 250 --chunk-x 3 --chunk-y -2
"""
import argparse
import collections
import json
import math
import os
import struct
import subprocess
import sys
import time

import bmesh
import bpy

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import vilnius_classifier as vc
import process_vilnius_lod2 as pvl

ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DEFAULT_PASTATAI = os.path.join(ROOT_DIR, "data", "lithuania", "pastatai_3d")
DEFAULT_I3S = os.path.join(ROOT_DIR, "data", "lithuania", "i3s_vilnius")
DEFAULT_DTM = os.path.join(ROOT_DIR, "data", "lithuania", "terrarium")
DEFAULT_OUT = (
    r"K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\mods\unpacked"
    r"\beamng_earth\levels\beamng_earth\art\shapes\vilnius_lod2"
)
DEFAULT_TEXCONV = os.path.join(ROOT_DIR, "tools", "texconv.exe")
DEFAULT_VENV_PY = os.path.join(ROOT_DIR, "venv", "Scripts", "python.exe")
DETAIL_NORMAL_VFS = "/assets/materials/tileable/plaster/m_stucco_white/t_stucco_white_nm.normal.png"
MISS_FALLBACK_THRESH = 0.25


def epsg3857_to_latlon(mx, my):
    r_earth = 6378137.0
    lon = math.degrees(mx / r_earth)
    lat = math.degrees(2.0 * math.atan(math.exp(my / r_earth)) - math.pi * 0.5)
    return lat, lon


def decode_i3s_buffer0(raw_bytes, obb_center):
    vc_cnt, fc_cnt = struct.unpack_from("<II", raw_bytes, 0)
    expected = 8 + vc_cnt * 32 + fc_cnt * 16
    if len(raw_bytes) != expected:
        raise ValueError(f"Unexpected Buffer 0 length {len(raw_bytes)} != {expected}")
    pos = []
    uv = []
    cx, cy, cz = float(obb_center[0]), float(obb_center[1]), float(obb_center[2])
    pos_off = 8
    uv_off = 8 + vc_cnt * 24
    for i in range(vc_cnt):
        x, y, z = struct.unpack_from("<fff", raw_bytes, pos_off + i * 12)
        u, v = struct.unpack_from("<ff", raw_bytes, uv_off + i * 8)
        pos.append((x + cx, y + cy, z + cz))
        uv.append((u, 1.0 - v))
    return pos, uv


def chunk_names(cx, cy, chunk_size_m):
    tag = "250_" if abs(chunk_size_m - 250.0) < 1.0 else ""
    return f"vilnius_chunk{tag}_{cx}_{cy}", f"vilnius_baked{tag}_{cx}_{cy}"


def assign_all_fallback(dst_obj, bld_meta):
    """Route every building in dst_obj to vanilla BeamNG PBR fallback materials (outside photomesh)."""
    bm = bmesh.new()
    bm.from_mesh(dst_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = bm.loops.layers.color.verify()
    bld_layer = bm.faces.layers.int.get("bld_idx")
    mat_slots = {m.name: i for i, m in enumerate(dst_obj.data.materials)}

    for face in bm.faces:
        b_idx = face[bld_layer] if bld_layer is not None else -1
        info = bld_meta.get(b_idx)
        if info:
            cls = vc.classify_building(
                info["bid"], info["lat"], info["lon"], info["height_m"],
                year=info["year"], building_type=info["btype"],
            )
        else:
            cls = {"wall_mat": "vilnius_wall_urban_plaster", "roof_mat": "vilnius_roof_flat_dark", "tint": (0.85, 0.85, 0.85)}
        wn = face.normal
        is_roof = wn.z > 0.3
        mname = cls["roof_mat"] if is_roof else cls["wall_mat"]
        if mname not in mat_slots:
            mobj = pvl.get_or_create_material(mname)
            mat_slots[mname] = len(dst_obj.data.materials)
            dst_obj.data.materials.append(mobj)
        face.material_index = mat_slots[mname]
        t = cls["tint"]
        rgba = (float(t[0]), float(t[1]), float(t[2]), 1.0)
        for loop in face.loops:
            co = loop.vert.co
            if is_roof:
                u, v = co.x / pvl.UV_HORIZ_SCALE_M, co.y / pvl.UV_HORIZ_SCALE_M
            else:
                horiz = co.x if abs(wn.y) >= abs(wn.x) else co.y
                u, v = horiz / pvl.UV_HORIZ_SCALE_M, co.z / pvl.FLOOR_HEIGHT_M
            loop[uv_layer].uv = (u, v)
            loop[col_layer] = rgba

    bm.to_mesh(dst_obj.data)
    bm.free()
    dst_obj.data.update()


def build_lod2_target_chunk(pastatai_dir, dtm, cx, cy, chunk_size_m, skirt_m, chunk_name, mat_name, atlas_img):
    """Load and DTM-seat all Pastatai_3D LoD2 buildings in chunk (cx, cy) into one target object."""
    meta_path = os.path.join(pastatai_dir, "metadata.json")
    meshes_dir = os.path.join(pastatai_dir, "meshes")
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)

    bm = bmesh.new()
    bld_layer = bm.faces.layers.int.new("bld_idx")
    bld_meta = {}
    n_blds = 0
    for fname in sorted(f for f in os.listdir(meshes_dir) if f.lower().endswith(".obj")):
        for bid, verts, tris in pvl._parse_obj_buildings(os.path.join(meshes_dir, fname)):
            if not verts or not tris:
                continue
            bx = sum(v[0] for v in verts) / len(verts)
            by = sum(v[1] for v in verts) / len(verts)
            if int(math.floor(bx / chunk_size_m)) != cx or int(math.floor(by / chunk_size_m)) != cy:
                continue
            info = meta.get(bid, {})
            lat = float(info.get("lat", vc.ORIGIN_LAT))
            lon = float(info.get("lon", vc.ORIGIN_LON))
            zs = [v[2] for v in verts]
            height_m = float(info.get("height_m", max(zs) - min(zs)))
            ground_z = dtm.sample(lat, lon, fallback_z=100.0)
            z_min = min(zs)
            dz = ground_z - z_min
            base_thresh = ground_z + 0.35

            bld_idx = n_blds
            bld_meta[bld_idx] = {
                "bid": bid,
                "lat": lat,
                "lon": lon,
                "height_m": height_m,
                "year": info.get("statybos_metai", info.get("year")),
                "btype": info.get("building_type", info.get("paskirtis", "")),
            }

            bm_verts = []
            for vx, vy, vz in verts:
                nz = vz + dz
                if nz <= base_thresh:
                    nz -= skirt_m
                bm_verts.append(bm.verts.new((vx, vy, nz)))
            for a, b, c in tris:
                try:
                    face = bm.faces.new((bm_verts[a], bm_verts[b], bm_verts[c]))
                    face[bld_layer] = bld_idx
                except ValueError:
                    pass
            n_blds += 1

    if n_blds == 0 or not bm.faces:
        bm.free()
        return None, {}

    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.01)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bottom_faces = [f for f in bm.faces if f.normal.z < -0.5]
    if bottom_faces:
        bmesh.ops.delete(bm, geom=bottom_faces, context="FACES")

    mesh = bpy.data.meshes.new(chunk_name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    mat = bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out_node = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    tex_node = nt.nodes.new("ShaderNodeTexImage")
    tex_node.image = atlas_img
    nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(bsdf.outputs["BSDF"], out_node.inputs["Surface"])
    nt.nodes.active = tex_node
    mesh.materials.append(mat)

    obj = bpy.data.objects.new(chunk_name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj, bld_meta


def split_wall_and_roof_targets(dst_obj):
    """Create temporary wall-only and roof-only copies sharing dst_obj's exact UV layout."""
    def make_subset(name, keep_roof):
        copy_obj = dst_obj.copy()
        copy_obj.data = dst_obj.data.copy()
        copy_obj.name = name
        bpy.context.collection.objects.link(copy_obj)
        bm = bmesh.new()
        bm.from_mesh(copy_obj.data)
        to_del = [f for f in bm.faces if (f.normal.z > 0.3) != keep_roof]
        if to_del:
            bmesh.ops.delete(bm, geom=to_del, context="FACES")
        bm.to_mesh(copy_obj.data)
        bm.free()
        copy_obj.data.update()
        return copy_obj

    return make_subset("_tmp_walls", False), make_subset("_tmp_roofs", True)


def apply_miss_fallback_and_collect_uv_tris(dst_obj, atlas_img, bld_meta):
    """Detect buildings with >25% missed rays (alpha==0), route them to vanilla BeamNG PBR
    fallback materials with world-space 2.9m/floor UVs, and return UV tris of baked faces.
    """
    w, h = atlas_img.size[0], atlas_img.size[1]
    px = atlas_img.pixels[:]

    def sample_alpha(u, v):
        ix = min(w - 1, max(0, int(u * w)))
        iy = min(h - 1, max(0, int(v * h)))
        return px[(iy * w + ix) * 4 + 3]

    bm = bmesh.new()
    bm.from_mesh(dst_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = bm.loops.layers.color.verify()
    bld_layer = bm.faces.layers.int.get("bld_idx")

    # Accumulate (missed_weight, total_weight) per bld_idx
    stats = collections.defaultdict(lambda: [0.0, 0.0])
    if bld_layer is not None:
        for face in bm.faces:
            b_idx = face[bld_layer]
            uvs = [loop[uv_layer].uv for loop in face.loops]
            if len(uvs) < 3:
                continue
            area = max(1e-8, face.calc_area())
            u0, v0 = uvs[0][0], uvs[0][1]
            u1, v1 = uvs[1][0], uvs[1][1]
            u2, v2 = uvs[2][0], uvs[2][1]
            pts = (
                (u0, v0), (u1, v1), (u2, v2),
                ((u0 + u1 + u2) / 3.0, (v0 + v1 + v2) / 3.0),
                (0.5 * (u0 + u1), 0.5 * (v0 + v1)),
                (0.5 * (u1 + u2), 0.5 * (v1 + v2)),
                (0.5 * (u2 + u0), 0.5 * (v2 + v0)),
            )
            misses = sum(1 for su, sv in pts if sample_alpha(su, sv) < 0.5)
            stats[b_idx][0] += area * (misses / 7.0)
            stats[b_idx][1] += area

    fallback_blds = set()
    for b_idx, (mw, tw) in stats.items():
        if tw > 0.0 and (mw / tw) > MISS_FALLBACK_THRESH:
            fallback_blds.add(b_idx)

    mat_slots = {m.name: i for i, m in enumerate(dst_obj.data.materials)}
    baked_uv_tris = []

    for face in bm.faces:
        b_idx = face[bld_layer] if bld_layer is not None else -1
        if b_idx in fallback_blds and b_idx in bld_meta:
            info = bld_meta[b_idx]
            cls = vc.classify_building(
                info["bid"], info["lat"], info["lon"], info["height_m"],
                year=info["year"], building_type=info["btype"],
            )
            wn = face.normal
            is_roof = wn.z > 0.3
            mname = cls["roof_mat"] if is_roof else cls["wall_mat"]
            if mname not in mat_slots:
                mobj = pvl.get_or_create_material(mname)
                mat_slots[mname] = len(dst_obj.data.materials)
                dst_obj.data.materials.append(mobj)
            face.material_index = mat_slots[mname]
            t = cls["tint"]
            rgba = (float(t[0]), float(t[1]), float(t[2]), 1.0)
            for loop in face.loops:
                co = loop.vert.co
                if is_roof:
                    u, v = co.x / pvl.UV_HORIZ_SCALE_M, co.y / pvl.UV_HORIZ_SCALE_M
                else:
                    horiz = co.x if abs(wn.y) >= abs(wn.x) else co.y
                    u, v = horiz / pvl.UV_HORIZ_SCALE_M, co.z / pvl.FLOOR_HEIGHT_M
                loop[uv_layer].uv = (u, v)
                loop[col_layer] = rgba
        else:
            for loop in face.loops:
                loop[col_layer] = (1.0, 1.0, 1.0, 1.0)
            if len(face.loops) >= 3:
                uv0 = face.loops[0][uv_layer].uv
                for k in range(1, len(face.loops) - 1):
                    uv1 = face.loops[k][uv_layer].uv
                    uv2 = face.loops[k + 1][uv_layer].uv
                    baked_uv_tris.append([[uv0[0], uv0[1]], [uv1[0], uv1[1]], [uv2[0], uv2[1]]])

    bm.to_mesh(dst_obj.data)
    bm.free()
    dst_obj.data.update()
    return len(fallback_blds), len(bld_meta), baked_uv_tris


def build_photomesh_source(i3s_dir, cx, cy, chunk_size_m):
    """Load Vilnius_mesh_2022 nodes intersecting chunk (cx, cy) into one source object."""
    with open(os.path.join(i3s_dir, "spatial_index.json"), encoding="utf-8") as f:
        sidx = json.load(f)
    with open(os.path.join(i3s_dir, "calibration.json"), encoding="utf-8") as f:
        dz_offset = float(json.load(f)["dz_offset_m"])

    x0_c, y0_c = cx * chunk_size_m - 12.0, cy * chunk_size_m - 12.0
    x1_c, y1_c = (cx + 1) * chunk_size_m + 12.0, (cy + 1) * chunk_size_m + 12.0

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.verify()
    mats = []
    n_nodes = 0

    for nd in sidx["nodes"]:
        ab = nd["aabb_3857"]
        la0, lo0 = epsg3857_to_latlon(ab[0], ab[1])
        la1, lo1 = epsg3857_to_latlon(ab[3], ab[4])
        nx0, ny0 = vc.latlon_to_local_m(la0, lo0)
        nx1, ny1 = vc.latlon_to_local_m(la1, lo1)
        if nx1 < x0_c or nx0 > x1_c or ny1 < y0_c or ny0 > y1_c:
            continue

        gp = os.path.join(i3s_dir, "geom", f"{nd['geom_resource']}.bin")
        tp = os.path.join(i3s_dir, "tex", f"{nd['tex_resource']}.jpg")
        if not (os.path.isfile(gp) and os.path.isfile(tp)):
            continue

        with open(gp, "rb") as f:
            pos_3857, uv_list = decode_i3s_buffer0(f.read(), nd["obb_center"])

        mat_idx = len(mats)
        mat = bpy.data.materials.new(name=f"src_{nd['tex_resource']}")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out_n = nt.nodes.new("ShaderNodeOutputMaterial")
        diff_n = nt.nodes.new("ShaderNodeBsdfDiffuse")
        tex_n = nt.nodes.new("ShaderNodeTexImage")
        img = bpy.data.images.load(tp, check_existing=True)
        img.colorspace_settings.name = "sRGB"
        tex_n.image = img
        nt.links.new(tex_n.outputs["Color"], diff_n.inputs["Color"])
        nt.links.new(diff_n.outputs["BSDF"], out_n.inputs["Surface"])
        mats.append(mat)

        bm_verts = []
        for mx, my, mz in pos_3857:
            la, lo = epsg3857_to_latlon(mx, my)
            lx, ly = vc.latlon_to_local_m(la, lo)
            bm_verts.append(bm.verts.new((lx, ly, mz - dz_offset)))

        ntri = len(bm_verts) // 3
        for t in range(ntri):
            i0, i1, i2 = t * 3, t * 3 + 1, t * 3 + 2
            try:
                face = bm.faces.new((bm_verts[i0], bm_verts[i1], bm_verts[i2]))
                face.material_index = mat_idx
                face.loops[0][uv_layer].uv = uv_list[i0]
                face.loops[1][uv_layer].uv = uv_list[i1]
                face.loops[2][uv_layer].uv = uv_list[i2]
            except ValueError:
                pass
        n_nodes += 1

    mesh = bpy.data.meshes.new("photomesh_source")
    for m in mats:
        mesh.materials.append(m)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    obj = bpy.data.objects.new("photomesh_source", mesh)
    bpy.context.collection.objects.link(obj)
    return obj, n_nodes


def configure_device(scene):
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for dev_type in ("OPTIX", "CUDA", "CPU"):
        if dev_type == "CPU":
            scene.cycles.device = "CPU"
            return "CPU"
        prefs.compute_device_type = dev_type
        prefs.refresh_devices()
        if any(d.type == dev_type for d in prefs.devices):
            for d in prefs.devices:
                d.use = (d.type == dev_type)
            scene.cycles.device = "GPU"
            return dev_type
    scene.cycles.device = "CPU"
    return "CPU"


def bake_pass(src_obj, target_obj, cage_extrusion, max_ray_dist, margin, use_clear):
    if len(target_obj.data.polygons) == 0:
        return
    scene = bpy.context.scene
    scene.render.bake.use_pass_direct = False
    scene.render.bake.use_pass_indirect = False
    scene.render.bake.use_pass_color = True
    scene.render.bake.use_selected_to_active = True
    scene.render.bake.cage_extrusion = cage_extrusion
    scene.render.bake.max_ray_distance = max_ray_dist
    scene.render.bake.margin = margin
    scene.render.bake.use_clear = use_clear

    bpy.ops.object.select_all(action="DESELECT")
    src_obj.select_set(True)
    target_obj.select_set(True)
    bpy.context.view_layer.objects.active = target_obj
    bpy.ops.object.bake(type="DIFFUSE")


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Cycles raycast bake Vilnius_mesh_2022 -> Pastatai_3D LoD2")
    p.add_argument("--chunk-x", type=int, default=3)
    p.add_argument("--chunk-y", type=int, default=-2)
    p.add_argument("--chunk-size", type=float, default=250.0)
    p.add_argument("--skirt-m", type=float, default=1.5)
    p.add_argument("--atlas-size", type=int, default=2048)
    p.add_argument("--samples", type=int, default=16)
    p.add_argument("--wall-extrusion", type=float, default=1.5)
    p.add_argument("--roof-extrusion", type=float, default=3.0)
    p.add_argument("--max-ray-distance", type=float, default=8.0)
    p.add_argument("--margin", type=int, default=8)
    p.add_argument("--pastatai-dir", default=DEFAULT_PASTATAI)
    p.add_argument("--i3s-dir", default=DEFAULT_I3S)
    p.add_argument("--dtm-dir", default=DEFAULT_DTM)
    p.add_argument("--output-dir", default=DEFAULT_OUT)
    p.add_argument("--texconv", default=DEFAULT_TEXCONV)
    p.add_argument("--venv-python", default=DEFAULT_VENV_PY)
    p.add_argument("--dds-format", default="", help="BC1_UNORM_SRGB (default lightweight) or BC7_UNORM_SRGB")
    p.add_argument("--zone", default="default", help="Zone name for logging/manifest")
    return p.parse_args(argv)


def main():
    args = parse_args()
    pvl.clear_scene()
    scene = bpy.context.scene
    scene.view_settings.view_transform = "Standard"
    scene.render.engine = "CYCLES"
    scene.cycles.samples = args.samples
    scene.cycles.use_denoising = False

    dtm = pvl.TerrariumDTMSampler(args.dtm_dir)
    cx, cy = args.chunk_x, args.chunk_y
    chunk_name, mat_name = chunk_names(cx, cy, args.chunk_size)
    dds_format = args.dds_format.strip() or "BC1_UNORM_SRGB"

    atlas_img = bpy.data.images.new(name=mat_name, width=args.atlas_size, height=args.atlas_size, alpha=True)
    atlas_img.colorspace_settings.name = "sRGB"
    atlas_img.pixels.foreach_set([0.0] * (args.atlas_size * args.atlas_size * 4))

    t_align0 = time.time()
    print(f"[bake] Building LoD2 target {chunk_name} ({args.chunk_size:.0f}m, zone={args.zone})...", flush=True)
    dst_obj, bld_meta = build_lod2_target_chunk(
        args.pastatai_dir, dtm, cx, cy, args.chunk_size, args.skirt_m, chunk_name, mat_name, atlas_img
    )
    if dst_obj is None:
        print(f"[bake] {chunk_name}: 0 buildings, skipping.")
        print("[BAKE_METRICS] " + json.dumps({"status": "skipped", "total_blds": 0, "zone": args.zone}))
        return
    print(f"[bake] Target: {len(bld_meta)} LoD2 buildings, {len(dst_obj.data.polygons)} tris", flush=True)

    bpy.ops.object.select_all(action="DESELECT")
    dst_obj.select_set(True)
    bpy.context.view_layer.objects.active = dst_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.002)
    bpy.ops.object.mode_set(mode="OBJECT")

    print(f"[bake] Loading Vilnius_mesh_2022 source nodes for {chunk_name}...", flush=True)
    src_obj, n_nodes = build_photomesh_source(args.i3s_dir, cx, cy, args.chunk_size)
    dt_load_align = time.time() - t_align0
    print(f"[bake] Source: {n_nodes} I3S nodes, {len(src_obj.data.polygons)} tris", flush=True)

    dt_bake = 0.0
    dt_inpaint = 0.0
    dt_texconv = 0.0
    dds_path = None
    os.makedirs(args.output_dir, exist_ok=True)

    if n_nodes == 0 or len(src_obj.data.polygons) == 0:
        assign_all_fallback(dst_obj, bld_meta)
        n_fb, n_tot = len(bld_meta), len(bld_meta)
        print(f"[bake] No photomesh coverage for {chunk_name}; routed all {n_tot} buildings to vanilla PBR fallback")
    else:
        dev_used = configure_device(scene)
        dst_walls, dst_roofs = split_wall_and_roof_targets(dst_obj)
        t0 = time.time()
        print(f"[bake] Pass 1/2 (walls: {len(dst_walls.data.polygons)} tris, cage={args.wall_extrusion}m, ray={args.max_ray_distance}m)...", flush=True)
        bake_pass(src_obj, dst_walls, args.wall_extrusion, args.max_ray_distance, args.margin, use_clear=True)
        print(f"[bake] Pass 2/2 (roofs: {len(dst_roofs.data.polygons)} tris, cage={args.roof_extrusion}m, ray={args.max_ray_distance}m)...", flush=True)
        bake_pass(src_obj, dst_roofs, args.roof_extrusion, args.max_ray_distance, args.margin, use_clear=False)
        dt_bake = time.time() - t0
        print(f"[bake] Bake finished on {dev_used} in {dt_bake:.2f}s", flush=True)

        bpy.data.objects.remove(dst_walls, do_unlink=True)
        bpy.data.objects.remove(dst_roofs, do_unlink=True)

        n_fb, n_tot, baked_uv_tris = apply_miss_fallback_and_collect_uv_tris(dst_obj, atlas_img, bld_meta)
        print(f"[bake] Per-building miss check (>25%): {n_fb}/{n_tot} routed to vanilla PBR fallback", flush=True)

        tex_dir = os.path.join(args.output_dir, "textures", "baked")
        os.makedirs(tex_dir, exist_ok=True)
        raw_png = os.path.join(tex_dir, f"{mat_name}.raw.png")
        uv_json = os.path.join(tex_dir, f"{mat_name}.uvtris.json")
        color_png = os.path.join(tex_dir, f"{mat_name}.color.png")

        t_inp0 = time.time()
        atlas_img.filepath_raw = raw_png
        atlas_img.file_format = "PNG"
        atlas_img.save()
        with open(uv_json, "w", encoding="utf-8") as f:
            json.dump(baked_uv_tris, f)

        post_script = os.path.join(SCRIPT_DIR, "postprocess_baked_atlas.py")
        subprocess.run([args.venv_python, post_script, raw_png, uv_json, color_png], check=True)
        os.remove(raw_png)
        os.remove(uv_json)
        dt_inpaint = time.time() - t_inp0

        t_tc0 = time.time()
        subprocess.run([args.texconv, "-f", dds_format, "-srgb", "-m", "0", "-y", "-o", tex_dir, color_png], check=True)
        dt_texconv = time.time() - t_tc0
        dds_path = os.path.join(tex_dir, f"{mat_name}.color.dds")

        mat_json_path = os.path.join(args.output_dir, "main.materials.json")
        mats_json = {}
        if os.path.isfile(mat_json_path):
            with open(mat_json_path, encoding="utf-8") as f:
                mats_json = json.load(f)
        mats_json[mat_name] = {
            "name": mat_name,
            "mapTo": mat_name,
            "class": "Material",
            "persistentId": f"vilnius-{mat_name}",
            "version": 1.5,
            "Stages": [
                {
                    "baseColorMap": f"/levels/beamng_earth/art/shapes/vilnius_lod2/textures/baked/{mat_name}.color.dds",
                    "baseColorFactor": [0.85, 0.85, 0.85, 1.0],
                    "roughnessFactor": 0.92,
                    "metallicFactor": 0.0,
                    "detailNormalMap": DETAIL_NORMAL_VFS,
                    "detailNormalMapStrength": 0.45,
                    "detailScale": [96, 96],
                    "useAnisotropic": True,
                }
            ],
        }
        with open(mat_json_path, "w", encoding="utf-8") as f:
            json.dump(mats_json, f, indent=2)

    t_dae0 = time.time()
    dae_path = os.path.join(args.output_dir, f"{chunk_name}.dae")
    bpy.ops.object.select_all(action="DESELECT")
    dst_obj.select_set(True)
    bpy.context.view_layer.objects.active = dst_obj
    bpy.ops.wm.collada_export(filepath=dae_path, selected=True, apply_modifiers=True, triangulate=True)
    dt_dae = time.time() - t_dae0

    print(f"[bake] Exported {dae_path} ({os.path.getsize(dae_path)//1024} KB)" + (f" + {dds_path} ({os.path.getsize(dds_path)//1024} KB)" if dds_path else ""))
    metrics = {
        "status": "ok",
        "zone": args.zone,
        "chunk_name": chunk_name,
        "mat_name": mat_name,
        "dds_format": dds_format if dds_path else None,
        "total_blds": n_tot,
        "baked_blds": n_tot - n_fb,
        "fallback_blds": n_fb,
        "load_align_s": round(dt_load_align, 2),
        "cycles_bake_s": round(dt_bake, 2),
        "inpaint_color_s": round(dt_inpaint, 2),
        "texconv_dds_s": round(dt_texconv, 2),
        "dae_export_s": round(dt_dae, 2),
        "dae_path": dae_path,
        "dds_path": dds_path,
    }
    print("[BAKE_METRICS] " + json.dumps(metrics), flush=True)


if __name__ == "__main__":
    main()
