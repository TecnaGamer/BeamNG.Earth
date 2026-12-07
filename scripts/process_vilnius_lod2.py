"""Phase 2 & 3: Headless Blender LoD2 Vilnius building processor & 500m chunked
Torque3D (.dae) exporter.

Run via:
    blender --background --python scripts/process_vilnius_lod2.py -- [options]
"""
import argparse
import collections
import json
import math
import os
import sys

import bmesh
import bpy
from mathutils import Vector

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import vilnius_classifier as vc

ROOT_DIR = os.path.dirname(SCRIPT_DIR)
DEFAULT_DTM_DIR = os.path.join(ROOT_DIR, "data", "lithuania", "terrarium")
DEFAULT_OUT_DIR = os.path.join(ROOT_DIR, "data", "lithuania", "vilnius_lod2_dae")
FLOOR_HEIGHT_M = 2.9
UV_HORIZ_SCALE_M = 6.0


class TerrariumDTMSampler:
    """Read-only sampler for Geoportal.lt LiDAR Terrarium tiles (data/lithuania/terrarium)."""

    def __init__(self, dtm_dir):
        self.dtm_dir = dtm_dir
        self._tile_cache = {}

    @staticmethod
    def _latlon_to_tile_px(lat, lon, zoom):
        n = 1 << zoom
        x_float = (lon + 180.0) / 360.0 * n
        rad = math.radians(lat)
        y_float = (1.0 - math.asinh(math.tan(rad)) / math.pi) / 2.0 * n
        tx = int(math.floor(x_float))
        ty = int(math.floor(y_float))
        fx = x_float - tx
        fy = y_float - ty
        return tx, ty, fx, fy

    def _load_tile(self, zoom, tx, ty):
        key = (zoom, tx, ty)
        if key in self._tile_cache:
            return self._tile_cache[key]
        for ext in ("webp", "png"):
            path = os.path.join(self.dtm_dir, str(zoom), str(tx), f"{ty}.{ext}")
            if os.path.isfile(path):
                try:
                    img = bpy.data.images.load(path, check_existing=False)
                    w, h = img.size[0], img.size[1]
                    if w > 0 and h > 0:
                        px = list(img.pixels[:])
                        bpy.data.images.remove(img)
                        self._tile_cache[key] = (w, h, px)
                        return self._tile_cache[key]
                    bpy.data.images.remove(img)
                except Exception:
                    pass
        self._tile_cache[key] = None
        return None

    def sample(self, lat, lon, fallback_z=100.0):
        if not self.dtm_dir or not os.path.isdir(self.dtm_dir):
            return fallback_z
        for zoom in (16, 15, 14, 13):
            tx, ty, fx, fy = self._latlon_to_tile_px(lat, lon, zoom)
            tile = self._load_tile(zoom, tx, ty)
            if tile is None:
                continue
            w, h, px = tile
            ix = min(w - 1, max(0, int(fx * w)))
            # bpy.data.images stores row 0 at bottom; Web Mercator fy=0 is top
            iy = min(h - 1, max(0, int((1.0 - fy) * h)))
            idx = (iy * w + ix) * 4
            r = px[idx] * 255.0
            g = px[idx + 1] * 255.0
            b = px[idx + 2] * 255.0
            return (r * 256.0 + g + b / 256.0) - 32768.0
        return fallback_z


def get_or_create_material(mat_name):
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)
        mat.use_nodes = True
    return mat


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def seat_and_skirt_bmesh(bm, target_z, skirt_m, obj_z=0.0):
    """Seat mesh lowest world Z onto target_z and extend base-perimeter vertices down by skirt_m."""
    if not bm.verts:
        return
    z_min_world = min(v.co.z + obj_z for v in bm.verts)
    dz = target_z - z_min_world
    for v in bm.verts:
        v.co.z += dz
    if skirt_m > 0.0:
        base_thresh = target_z + 0.35 - obj_z
        for v in bm.verts:
            if v.co.z <= base_thresh:
                v.co.z -= skirt_m


def split_normals_and_uv_map(obj, wall_mat_name, roof_mat_name, tint):
    """Split faces by world Z normal (roof > 0.3, wall <= 0.3), apply world-space
    box/planar UVs (1 floor = 2.9 m), and bake deterministic albedo tint into vertex colors.
    """
    mesh = obj.data
    wall_mat = get_or_create_material(wall_mat_name)
    roof_mat = get_or_create_material(roof_mat_name)
    mesh.materials.clear()
    mesh.materials.append(wall_mat)  # slot 0 = wall
    mesh.materials.append(roof_mat)  # slot 1 = roof

    bm = bmesh.new()
    bm.from_mesh(mesh)
    uv_layer = bm.loops.layers.uv.verify()
    col_layer = bm.loops.layers.color.verify()
    rgba = (float(tint[0]), float(tint[1]), float(tint[2]), 1.0)
    mw = obj.matrix_world

    for face in bm.faces:
        wn = (mw.to_3x3() @ face.normal).normalized()
        is_roof = wn.z > 0.3
        face.material_index = 1 if is_roof else 0

        for loop in face.loops:
            wco = mw @ loop.vert.co
            if is_roof:
                u = wco.x / UV_HORIZ_SCALE_M
                v = wco.y / UV_HORIZ_SCALE_M
            else:
                # Box-mapped wall UVs: choose X or Y projection by dominant horizontal normal
                horiz = wco.x if abs(wn.y) >= abs(wn.x) else wco.y
                u = horiz / UV_HORIZ_SCALE_M
                v = wco.z / FLOOR_HEIGHT_M
            loop[uv_layer].uv = (u, v)
            loop[col_layer] = rgba

    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def create_demo_smoke_buildings():
    """Create 5 synthetic central-Vilnius buildings across >1 500m chunk for smoke testing."""
    specs = [
        # (id, lat, lon, width, depth, height_m, roof_pitch_m, year, btype)
        ("demo_oldtown_01", 54.6820, 25.2860, 22.0, 14.0, 14.0, 4.5, 1890, "historic"),
        ("demo_cbd_europa", 54.6964, 25.2779, 32.0, 32.0, 128.0, 0.0, 2004, "office"),
        ("demo_commie_5f", 54.6765, 25.2660, 60.0, 14.0, 15.5, 0.0, 1974, "apartments"),
        ("demo_commie_9f", 54.6775, 25.2680, 42.0, 16.0, 27.5, 0.0, 1981, "apartments"),
        ("demo_commie_12f", 54.6785, 25.2700, 24.0, 24.0, 41.0, 0.0, 1986, "apartments"),
    ]
    objs = []
    for bid, lat, lon, w, d, h, pitch, year, btype in specs:
        lx, ly = vc.latlon_to_local_m(lat, lon)
        bm = bmesh.new()
        hw, hd = w * 0.5, d * 0.5
        v0 = bm.verts.new((-hw, -hd, 0.0))
        v1 = bm.verts.new((hw, -hd, 0.0))
        v2 = bm.verts.new((hw, hd, 0.0))
        v3 = bm.verts.new((-hw, hd, 0.0))
        v4 = bm.verts.new((-hw, -hd, h))
        v5 = bm.verts.new((hw, -hd, h))
        v6 = bm.verts.new((hw, hd, h))
        v7 = bm.verts.new((-hw, hd, h))
        bm.faces.new((v0, v1, v5, v4))
        bm.faces.new((v1, v2, v6, v5))
        bm.faces.new((v2, v3, v7, v6))
        bm.faces.new((v3, v0, v4, v7))
        if pitch > 0.0:
            vr0 = bm.verts.new((-hw, 0.0, h + pitch))
            vr1 = bm.verts.new((hw, 0.0, h + pitch))
            bm.faces.new((v4, v5, vr1, vr0))
            bm.faces.new((v6, v7, vr0, vr1))
            bm.faces.new((v7, v4, vr0))
            bm.faces.new((v5, v6, vr1))
        else:
            bm.faces.new((v4, v5, v6, v7))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        mesh = bpy.data.meshes.new(bid)
        bm.to_mesh(mesh)
        bm.free()
        obj = bpy.data.objects.new(bid, mesh)
        obj.location = Vector((lx, ly, 0.0))
        bpy.context.collection.objects.link(obj)
        obj["building_id"] = bid
        obj["lat"] = lat
        obj["lon"] = lon
        obj["height_m"] = h
        obj["year"] = year
        obj["building_type"] = btype
        objs.append(obj)
    return objs


def load_input_buildings(input_dir, metadata_json, origin_lat, origin_lon):
    """Load ingested Phase 1 .glb/.obj meshes and attach metadata."""
    import re
    meta = {}
    if metadata_json and os.path.isfile(metadata_json):
        with open(metadata_json, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            meta = {str(r.get("id", i)): r for i, r in enumerate(raw)}
        elif isinstance(raw, dict):
            meta = raw

    objs = []
    if not input_dir or not os.path.isdir(input_dir):
        return objs
    for fname in sorted(os.listdir(input_dir)):
        fpath = os.path.join(input_dir, fname)
        ext = os.path.splitext(fname)[1].lower()
        before = set(bpy.data.objects)
        if ext in (".glb", ".gltf"):
            bpy.ops.import_scene.gltf(filepath=fpath)
        elif ext == ".obj":
            bpy.ops.import_scene.obj(
                filepath=fpath,
                use_split_objects=True,
                use_split_groups=False,
                use_groups_as_vgroups=False,
                axis_forward="Y",
                axis_up="Z",
            )
        else:
            continue
        for obj in set(bpy.data.objects) - before:
            if obj.type != "MESH" or not obj.data.vertices:
                continue
            raw_name = re.sub(r"\.\d+$", "", obj.name)
            bid = obj.get("building_id") or raw_name
            info = meta.get(str(bid), {})
            # Shift vertices relative to object's XY centroid so chunk bucketing uses world XY
            verts = obj.data.vertices
            cx = sum(v.co.x for v in verts) / len(verts)
            cy = sum(v.co.y for v in verts) / len(verts)
            if abs(cx) > 1e-3 or abs(cy) > 1e-3:
                for v in verts:
                    v.co.x -= cx
                    v.co.y -= cy
                obj.location.x += cx
                obj.location.y += cy
            obj["building_id"] = str(bid)
            obj["lat"] = float(info.get("lat", origin_lat))
            obj["lon"] = float(info.get("lon", origin_lon))
            zs = [v.co.z for v in verts]
            obj["height_m"] = float(info.get("height_m", max(zs) - min(zs)))
            obj["year"] = info.get("statybos_metai", info.get("year"))
            obj["building_type"] = info.get("building_type", info.get("paskirtis", ""))
            objs.append(obj)
    return objs


def export_chunks(objs, output_dir, chunk_size_m):
    """Phase 3: Group processed buildings into 500m x 500m chunks and export Z-up .dae."""
    os.makedirs(output_dir, exist_ok=True)
    chunks = collections.defaultdict(list)
    for obj in objs:
        cx = int(math.floor(obj.location.x / chunk_size_m))
        cy = int(math.floor(obj.location.y / chunk_size_m))
        chunks[(cx, cy)].append(obj)

    manifest = []
    for (cx, cy), grp in sorted(chunks.items()):
        bpy.ops.object.select_all(action="DESELECT")
        for o in grp:
            o.select_set(True)
        bpy.context.view_layer.objects.active = grp[0]
        if len(grp) > 1:
            bpy.ops.object.join()
        chunk_obj = bpy.context.view_layer.objects.active
        chunk_name = f"vilnius_chunk_{cx}_{cy}"
        chunk_obj.name = chunk_name

        # Export Z-up Collada .dae (visual-only; no collision nodes)
        dae_name = f"{chunk_name}.dae"
        dae_path = os.path.join(output_dir, dae_name)
        bpy.ops.object.select_all(action="DESELECT")
        chunk_obj.select_set(True)
        bpy.ops.wm.collada_export(
            filepath=dae_path,
            selected=True,
            apply_modifiers=True,
            triangulate=True,
        )
        manifest.append({
            "chunk": [cx, cy],
            "file": dae_name,
            "origin_m": [cx * chunk_size_m, cy * chunk_size_m],
            "tris": sum(len(p.vertices) - 2 for p in chunk_obj.data.polygons),
        })

    mat_path = os.path.join(output_dir, "main.materials.json")
    with open(mat_path, "w", encoding="utf-8") as f:
        json.dump(vc.generate_materials_json(), f, indent=2)

    man_path = os.path.join(output_dir, "chunks_manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump({"chunk_size_m": chunk_size_m, "chunks": manifest}, f, indent=2)

    print(f"[process_vilnius_lod2] Exported {len(manifest)} chunk(s) to {output_dir}")


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Headless Blender Vilnius LoD2 processor")
    p.add_argument("--input-dir", default="", help="Folder of Phase 1 ingested .glb/.obj meshes")
    p.add_argument("--metadata-json", default="", help="Building metadata JSON (statybos_metai, lat, lon, etc.)")
    p.add_argument("--dtm-dir", default=DEFAULT_DTM_DIR, help="Read-only Geoportal.lt Terrarium DTM dir")
    p.add_argument("--output-dir", default=DEFAULT_OUT_DIR, help="Output folder for chunked .dae & main.materials.json")
    p.add_argument("--chunk-size", type=float, default=500.0, help="Spatial chunk grid size in meters (default 500)")
    p.add_argument("--skirt-m", type=float, default=1.5, help="Downward basement skirt extension in meters (default 1.5)")
    p.add_argument("--origin-lat", type=float, default=vc.ORIGIN_LAT)
    p.add_argument("--origin-lon", type=float, default=vc.ORIGIN_LON)
    p.add_argument("--demo-smoke", action="store_true", help="Run with 5 synthetic test buildings across Vilnius districts")
    return p.parse_args(argv)


def _parse_obj_buildings(obj_path):
    """Fast pure-Python parser for node_*.obj -> list of (bid, verts_xyz, tris_idx)."""
    all_verts = []
    buildings = []
    cur_bid = None
    cur_faces = []
    with open(obj_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("o "):
                if cur_bid is not None and cur_faces:
                    buildings.append((cur_bid, cur_faces))
                cur_bid = line[2:].strip()
                cur_faces = []
            elif line.startswith("v "):
                parts = line.split()
                all_verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("f "):
                parts = line.split()[1:]
                idx = [int(p.split("/")[0]) - 1 for p in parts]
                if len(idx) == 3:
                    cur_faces.append(tuple(idx))
                elif len(idx) > 3:
                    for k in range(1, len(idx) - 1):
                        cur_faces.append((idx[0], idx[k], idx[k + 1]))
    if cur_bid is not None and cur_faces:
        buildings.append((cur_bid, cur_faces))

    out = []
    for bid, faces in buildings:
        used = sorted({vi for tri in faces for vi in tri})
        vmap = {vi: i for i, vi in enumerate(used)}
        local_verts = [all_verts[vi] for vi in used]
        local_tris = [(vmap[a], vmap[b], vmap[c]) for a, b, c in faces]
        out.append((bid, local_verts, local_tris))
    return out


def process_obj_dir_chunked(input_dir, metadata_json, dtm, output_dir, chunk_size_m, skirt_m, origin_lat, origin_lon):
    """Fast O(N) chunked Blender processor: parses .obj files directly into per-chunk bmeshes."""
    meta = {}
    if metadata_json and os.path.isfile(metadata_json):
        with open(metadata_json, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            meta = {str(r.get("id", i)): r for i, r in enumerate(raw)}
        elif isinstance(raw, dict):
            meta = raw

    chunk_bms = {}
    chunk_mats = {}
    stats_arch = collections.Counter()
    stats_dist = collections.Counter()
    total_blds = 0

    obj_files = sorted(f for f in os.listdir(input_dir) if f.lower().endswith(".obj"))
    for f_idx, fname in enumerate(obj_files, 1):
        fpath = os.path.join(input_dir, fname)
        for bid, verts, tris in _parse_obj_buildings(fpath):
            if not verts or not tris:
                continue
            total_blds += 1
            info = meta.get(bid, {})
            lat = float(info.get("lat", origin_lat))
            lon = float(info.get("lon", origin_lon))
            zs = [v[2] for v in verts]
            height_m = float(info.get("height_m", max(zs) - min(zs)))
            year = info.get("statybos_metai", info.get("year"))
            btype = info.get("building_type", info.get("paskirtis", ""))

            cls = vc.classify_building(bid, lat, lon, height_m, year=year, building_type=btype)
            stats_arch[cls["archetype"]] += 1
            stats_dist[cls["district"]] += 1
            ground_z = dtm.sample(lat, lon, fallback_z=100.0)

            cx_m = sum(v[0] for v in verts) / len(verts)
            cy_m = sum(v[1] for v in verts) / len(verts)
            ck = (int(math.floor(cx_m / chunk_size_m)), int(math.floor(cy_m / chunk_size_m)))

            if ck not in chunk_bms:
                bm = bmesh.new()
                bm.loops.layers.uv.verify()
                bm.loops.layers.color.verify()
                chunk_bms[ck] = bm
                chunk_mats[ck] = []
            bm = chunk_bms[ck]
            mats_list = chunk_mats[ck]
            if cls["wall_mat"] not in mats_list:
                mats_list.append(cls["wall_mat"])
            if cls["roof_mat"] not in mats_list:
                mats_list.append(cls["roof_mat"])
            w_idx = mats_list.index(cls["wall_mat"])
            r_idx = mats_list.index(cls["roof_mat"])

            z_min = min(zs)
            dz = ground_z - z_min
            base_thresh = ground_z + 0.35
            bm_verts = []
            for vx, vy, vz in verts:
                nz = vz + dz
                if nz <= base_thresh:
                    nz -= skirt_m
                bm_verts.append(bm.verts.new((vx, vy, nz)))

            uv_layer = bm.loops.layers.uv.active
            col_layer = bm.loops.layers.color.active
            t = cls["tint"]
            rgba = (float(t[0]), float(t[1]), float(t[2]), 1.0)

            for a, b, c in tris:
                try:
                    face = bm.faces.new((bm_verts[a], bm_verts[b], bm_verts[c]))
                except ValueError:
                    continue
                face.normal_update()
                wn = face.normal
                is_roof = wn.z > 0.3
                face.material_index = r_idx if is_roof else w_idx
                for loop in face.loops:
                    co = loop.vert.co
                    if is_roof:
                        u, v = co.x / UV_HORIZ_SCALE_M, co.y / UV_HORIZ_SCALE_M
                    else:
                        horiz = co.x if abs(wn.y) >= abs(wn.x) else co.y
                        u, v = horiz / UV_HORIZ_SCALE_M, co.z / FLOOR_HEIGHT_M
                    loop[uv_layer].uv = (u, v)
                    loop[col_layer] = rgba

        if f_idx % 20 == 0 or f_idx == len(obj_files):
            print(f"[process_vilnius_lod2]   parsed {f_idx}/{len(obj_files)} node files ({total_blds} buildings)...", flush=True)

    print("[process_vilnius_lod2] Districts:", dict(stats_dist))
    print("[process_vilnius_lod2] Archetypes:", dict(stats_arch))

    os.makedirs(output_dir, exist_ok=True)
    manifest = []
    for (cx, cy), bm in sorted(chunk_bms.items()):
        chunk_name = f"vilnius_chunk_{cx}_{cy}"
        mesh = bpy.data.meshes.new(chunk_name)
        for m_name in chunk_mats[(cx, cy)]:
            mesh.materials.append(get_or_create_material(m_name))
        bm.to_mesh(mesh)
        bm.free()
        mesh.update()

        obj = bpy.data.objects.new(chunk_name, mesh)
        bpy.context.collection.objects.link(obj)
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        dae_name = f"{chunk_name}.dae"
        dae_path = os.path.join(output_dir, dae_name)
        bpy.ops.wm.collada_export(
            filepath=dae_path,
            selected=True,
            apply_modifiers=True,
            triangulate=True,
        )
        manifest.append({
            "chunk": [cx, cy],
            "file": dae_name,
            "origin_m": [cx * chunk_size_m, cy * chunk_size_m],
            "tris": len(mesh.polygons),
        })
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)

    mat_path = os.path.join(output_dir, "main.materials.json")
    with open(mat_path, "w", encoding="utf-8") as f:
        json.dump(vc.generate_materials_json(), f, indent=2)
    man_path = os.path.join(output_dir, "chunks_manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump({"chunk_size_m": chunk_size_m, "chunks": manifest}, f, indent=2)
    print(f"[process_vilnius_lod2] Exported {len(manifest)} chunk(s) ({total_blds} buildings) to {output_dir}")


def main():
    args = parse_args()
    clear_scene()
    dtm = TerrariumDTMSampler(args.dtm_dir)

    if not args.demo_smoke and args.input_dir and os.path.isdir(args.input_dir):
        if any(f.lower().endswith(".obj") for f in os.listdir(args.input_dir)):
            process_obj_dir_chunked(
                args.input_dir, args.metadata_json, dtm, args.output_dir,
                args.chunk_size, args.skirt_m, args.origin_lat, args.origin_lon,
            )
            return

    if args.demo_smoke:
        objs = create_demo_smoke_buildings()
    else:
        objs = load_input_buildings(args.input_dir, args.metadata_json, args.origin_lat, args.origin_lon)

    if not objs:
        print("[process_vilnius_lod2] No input buildings found; nothing to export.")
        return

    stats_arch = collections.Counter()
    stats_dist = collections.Counter()
    for idx_o, obj in enumerate(objs, 1):
        bid = obj["building_id"]
        lat = float(obj["lat"])
        lon = float(obj["lon"])
        height_m = float(obj["height_m"])
        year = obj.get("year")
        btype = obj.get("building_type", "")

        cls = vc.classify_building(bid, lat, lon, height_m, year=year, building_type=btype)
        stats_arch[cls["archetype"]] += 1
        stats_dist[cls["district"]] += 1
        ground_z = dtm.sample(lat, lon, fallback_z=100.0)

        bm = bmesh.new()
        bm.from_mesh(obj.data)
        seat_and_skirt_bmesh(bm, ground_z, args.skirt_m, obj_z=float(obj.location.z))
        bm.to_mesh(obj.data)
        bm.free()

        bpy.context.view_layer.update()
        split_normals_and_uv_map(obj, cls["wall_mat"], cls["roof_mat"], cls["tint"])
        if len(objs) <= 25 or idx_o % 500 == 0 or idx_o == len(objs):
            print(
                f"  [{idx_o}/{len(objs)}] {bid:18s} | {cls['district']:13s} | {cls['archetype']:17s} | "
                f"dtm={ground_z:.2f}m | wall={cls['wall_mat']} | roof={cls['roof_mat']}",
                flush=True,
            )

    print("[process_vilnius_lod2] Districts:", dict(stats_dist))
    print("[process_vilnius_lod2] Archetypes:", dict(stats_arch))
    export_chunks(objs, args.output_dir, args.chunk_size)


if __name__ == "__main__":
    main()
