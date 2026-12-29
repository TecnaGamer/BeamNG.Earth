"""Replay the mod's rim on a settled Worldlab capture with an edge-tagged terrain photo.
Run from the repository root with the Lua test dependency (lupa) and Worldlab dependencies.

python tools/worldlab/rim_compare.py CAPTURE OUT --eye -457 488 1100 --target -209 635 1001 --fov 40

All runs share a z-buffer, camera and Worldlab lighting. The photo comparison
uses the same patched shape first with vertex colours, then with its DDS mapped
to UV0. Worldlab approximates material shading and does not simulate the game.
"""
import argparse
import io
import os
from pathlib import Path

import numpy as np
from PIL import Image
from lupa.luajit21 import LuaRuntime

import raster
import scene
import cdae

# The capture stores blobs by digest. Only substitute the open calls for the two
# files of the displayed block. Leave the game's JPEG/PNG and .ter readers intact.
PLAN = b"""
package.path = 'mod/beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local R = require('beamngEarth/rimskirt')
local ffi = require('ffi')
local json = dofile('mod/tests/minijson.lua')
local function read(path)
  local f = assert(io.open(path, 'rb'))
  local data = f:read('*all')
  f:close()
  return data
end
local t
local ter = '/temp/beamngEarth/replay/hm_1_0_0_1.ter'
local base = '/temp/beamngEarth/replay/hm_1_0_0_base.jpg'
return function(file, photo, side, N, sq, maxH, data, zBase, aligned)
  local function open(p) return io.open(p == ter and file or photo, 'rb') end
  local edges = assert(R.readPhoto(base, ter, 'replay', open), 'capture needs a new block photo with rim colours')
  local names = {}
  local hq, mat = R.readTerLines(ter, N, side, open, 0, N, { inner = {} }, {}, names)
  if not t then
    local stem = 'mod/beamng_earth' .. R.TEMPLATE_DIR .. 'rim_' .. N
    t = R.validateTemplate(read(stem .. '.cdae'), json.decode(read(stem .. '.json')), N)
  end
  local nv = t.nv
  local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
  local col = ffi.new('uint32_t[?]', nv)
  local p = { side = side, N = N, sq = sq, maxH = maxH, col = col, cs = R.sideColour(side, N, mat, R.palette(names)) }
  R.planSide(p, hq, mat, pos, nrm, t.vmap)
  local oldCol, oldNrm = ffi.string(col, 4 * nv), ffi.string(nrm, 12 * nv)
  local outer, rgb = R.profile(data, N, sq, zBase)
  edges[side] = R.matchEdge(edges[side], rgb)
  p.edge, p.outer, p.aligned = edges[side], outer, aligned
  R.planSide(p, hq, mat, pos, nrm, t.vmap)
  return R.patchTemplate(t, pos, nrm, col, R.edgeUV(t, side)), R.edgeDDS(edges), oldCol, oldNrm
end
"""


def draw_rim(sc, view):
    plan = LuaRuntime(encoding=None).execute(PLAN)
    block = sc.block
    rot, shift = sc.block_offset()
    files = [os.fsencode(sc.cap.blob_path(blob)) for blob in (block.ter, block.base)]
    for side in 'SNWE':
        data = block.rim.get(side, '').encode()
        raw, dds, old_col, old_norm = plan(*files, side.encode(), block.n, block.s, block.msg['maxHeight'],
                                          data, block.msg['zBase'], bool(block.rim))
        shape = cdae.decode(raw)['meshes'][0]
        mesh = cdae.mesh_arrays(shape)
        mesh['colors'] = np.frombuffer(shape['colors'][2], 'u1').reshape(-1, 4)
        xyz = mesh['verts']
        with Image.open(io.BytesIO(dds)) as tex:
            atlas = np.asarray(tex.convert('RGB'))
        pos = (xyz + [block.x0, block.y0, block.msg['zBase']]) @ rot.T + shift
        tris = mesh['indices'].reshape(-1, 3)[:, ::-1]
        item = raster.Item('rim' + side, 'terrain', pos, tris)
        index = len(view.items)
        view.draw(item, pos, tris)
        if index < len(view.items):
            yield index, item, mesh, atlas, rot, old_col, old_norm


def contrast(img, mask):
    """Median absolute RGB difference from the four pixels on either side of a narrow crossing."""
    rows = []
    for row, hit in zip(img, mask):
        ix = np.flatnonzero(hit)
        if not len(ix) or ix[0] < 4 or ix[-1] + 4 >= len(hit) or ix[-1] - ix[0] > 28:
            continue
        near = np.vstack((row[ix[0] - 4:ix[0]], row[ix[-1] + 1:ix[-1] + 5]))
        rows.append(np.abs(row[hit].mean(0) - near.mean(0)).mean())
    return f'{np.median(rows):.2f} across {len(rows)} rows' if rows else 'no narrow crossings'


def seam_stats(view, sc, rim, image, stretch):
    """Measure neighbouring pixels, even when the strip fills the frame.
    Distinguish the outer block join from other LODs' vertical skirts."""
    distant = np.isin(view.owner, [i for i, it in enumerate(view.items) if it.kind == 'ground'])
    vertical = np.isinf(stretch)
    # Test the world position of visible skirts, not every tile in the shot.
    skirt = distant & vertical
    block = sc.block
    rot, shift = sc.block_offset()
    xy = ((raster.positions(view)[skirt] - shift) @ rot)[:, :2] - [block.x0, block.y0]
    width = block.n * block.s
    border = (np.abs(np.abs(xy - width/2) - width/2).min(axis=1) < .01)
    border &= ((xy >= -.01) & (xy <= width + .01)).all(axis=1)
    print(f'visible vertical pixels: far at block {border.sum()}, other far {skirt.sum()-border.sum()}, '
          f'rim curtain {(vertical & rim).sum()}')
    for name, other in [('outer', distant), ('inner', (view.owner >= 0) & ~rim & ~distant)]:
        jumps = []
        for axis in (0, 1):
            a, b, c = (x.swapaxes(0, axis) for x in (rim, other, image))
            hit = (a[1:] & b[:-1]) | (b[1:] & a[:-1])
            jumps.append(np.abs(c[1:][hit].astype(float) - c[:-1][hit]).mean(axis=1))
        values = np.concatenate(jumps)
        if len(values):
            print(f'{name} rim RGB step: {values.mean():.2f}/255 across {len(values)} pixel pairs')


def edge_fades(sc):
    """Replay the mod's settled neighbour mask and byte patch, including corners."""
    lua = LuaRuntime(encoding=None)
    patch = lua.execute(b"""
        package.path = 'mod/beamng_earth/lua/ge/extensions/?.lua;' .. package.path
        local edge = require('beamngEarth/cliffedge')
        local tiles = {}
        return function(key, bytes, spec)
          if not bytes then
            tiles['g:' .. key] = {parts={cliff=true}, cliffEdge={spec=spec}}
            return
          end
          local mask = edge.mask(edge.neighbours(key), spec, tiles)
          if mask ~= 0 then return assert(edge.patch(bytes, spec, mask)) end
        end
    """)
    specs = {}
    for key, row in sc.road.items():
        part = (sc.cap.json_of(row["at"][1]) or {}).get("cliff")
        if part:
            spec = lua.table_from(part["edge"]) if part.get("edge") else None
            patch(key.encode(), None, spec)
            if spec and not row["exact"].get("cliff"):
                specs[key] = spec
    for obj in sc.objs:
        if obj.what == "cliff" and obj.key in specs:
            data = patch(obj.key.encode(), sc.cap.blob(obj.blob), specs[obj.key])
            if data:
                yield obj.id, scene.decode_shape(data).uv2


def rock_maps(mod):
    root = mod / 'levels/beamng_earth/art/shapes/beamngEarth/cliff'
    with Image.open(root / 'natural_base.color.dds') as im:
        rock = np.asarray(im.convert('RGB'))
    with Image.open(root.parent / 'dirt_fade_o.data.dds') as im:
        ramp = np.asarray(im.convert('RGB'), float)[im.height // 2, :, 0] / 255
    return rock, ramp


def rock_density(view, item, mask, texture):
    """Area-equivalent source texels per surface metre, weighted by visible
    pixels. Measures the UV chart before mip selection and filtering."""
    faces, inverse = np.unique(view.tri[mask], return_inverse=True)
    corners = item.tris[faces]
    a, b, c = item.pos[corners].transpose(1, 0, 2)
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    u, v, w = item.uv[corners].astype(float).transpose(1, 0, 2) * texture.shape[1::-1]
    x, y = (v - u).T
    r, s = (w - u).T
    texels = np.abs(x * s - r * y)
    return np.sqrt(np.divide(texels, area, out=np.zeros_like(area), where=area > 0))[inverse]


def projected(sc, view, maps):
    """Replay the streamed shapes. No normal maps or texture anisotropy."""
    rock, ramp = maps
    fades = dict(edge_fades(sc))
    count = triangles = 0
    block = sc.block
    if block and block.cut_banks:
        shape = sc.cap.shape(block.cut_banks)
        rot, origin = sc.block_offset()
        pos = (shape.pos + [block.x0, block.y0, block.msg['zBase']]) @ rot.T + origin
        item = raster.Item('cutBanks', 'cliff', pos, shape.tris, uv=shape.uv, image=rock,
                           wrap=True, vertex_colours=shape.colors[:, :3])
        item.opacity = (shape.uv2, ramp)
        view.draw(item, pos, shape.tris)
        count += 1
        triangles += len(shape.tris)
        print('block bank triangles', triangles)
    for obj in sc.objs:
        if obj.kind != 'cliff':
            continue
        shape = sc.cap.shape(obj.blob)
        if isinstance(shape, str) or shape.materials != ['bne_sheer_rock']:
            continue
        pos = obj.world(sc)
        tint = shape.colors[:, :3] if shape.colors is not None else None
        item = raster.Item(obj.id, obj.kind, pos, shape.tris, uv=shape.uv, image=rock, wrap=True,
                           vertex_colours=tint)
        if shape.uv2 is not None:
            item.opacity = (fades.get(obj.id, shape.uv2), ramp)
        view.draw(item, pos, shape.tris)
        count += 1
        triangles += len(shape.tris)
    print('rock shapes', count, 'triangles', triangles)
    if not count and not any(item.rock_blend for item in view.items):
        raise SystemExit('capture contains no projected rock faces')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture')
    parser.add_argument('out', type=Path)
    parser.add_argument('--eye', type=float, nargs=3, required=True)
    parser.add_argument('--target', type=float, nargs=3, required=True)
    parser.add_argument('--fov', type=float, default=45)
    parser.add_argument('--full-block', action='store_true',
                        help='keep every terrain sample to distinguish bank gaps from viewer simplification')
    parser.add_argument('--rock-mod', type=Path, help='installed mod folder for a High+ projected cliff replay')
    args = parser.parse_args()
    sc = scene.Scene(scene.Capture(args.capture))
    if sc.block is None or not sc.block.base:
        parser.error('capture needs a terrain block with a base photo')
    view = raster.View(np.array(args.eye), np.array(args.target), size=(1200, 750), fov=args.fov)
    maps = rock_maps(args.rock_mod) if args.rock_mod else None
    raster.draw_scene(sc, view, only=['ground', 'terrain'], rock_maps=maps, full_block=args.full_block)
    sides = list(draw_rim(sc, view))
    mask = np.isin(view.owner, [i for i, *_ in sides])
    args.out.mkdir(parents=True, exist_ok=True)
    for variant in (('texture',) if args.rock_mod else ('palette', 'photo', 'texture')):
        for _, item, mesh, atlas, rot, old_col, old_norm in sides:
            palette = variant == 'palette'
            cols = np.frombuffer(old_col, 'u1').reshape(-1, 4) if palette else mesh['colors']
            normals = np.frombuffer(old_norm, '<f4').reshape(-1, 3) if palette else mesh['norms']
            item.normals = normals @ rot.T
            item.vertex_colours = cols[:, :3] if variant != 'texture' else None
            item.uv = mesh['tverts']
            item.image = atlas if variant == 'texture' else None
            # UVs stop at the row centres. Sample between them as the
            # material does, instead of introducing a nearest-row stripe.
            item.wrap = variant == 'texture'
        img, _ = raster.picture(view, sc)
        name = f'{variant}.png'
        raster.save(str(args.out / name), img)
        print(name, contrast(img, mask), flush=True)
    if args.rock_mod:
        # The cliff foot bends into a slope well before the valley floor.
        # Count its exposure separately, excluding the rim curtain and sky.
        stretch = raster.ground_stretch(view)
        seam_stats(view, sc, mask, img, stretch)
        stretch[mask] = 0
        bands = [('1.25–2x', (stretch >= 1.25) & (stretch < 2)),
                 ('2–4x', (stretch >= 2) & (stretch < 4)),
                 ('4x', stretch >= 4)]
        # Preserve the historical total, but distinguish LOD stitching
        # from real slopes. A vertical skirt has zero ground footprint.
        distant = np.isin(view.owner, [i for i, it in enumerate(view.items) if it.kind == 'ground'])
        vertical = np.isinf(stretch) & distant
        collapsed = raster.collapsed_uvs(view, vertical)
        first = len(view.items)
        alpha = np.zeros_like(view.depth)
        density = []
        for i, item in enumerate(view.items):
            if item.rock_blend is not None:
                pixels, weight = raster.ground_opacity(view, item, view.owner == i)
                alpha[pixels] = weight
                if pixels.any():
                    pixels[pixels] = weight >= .5
                    pixels &= distant & (stretch >= 2) & ~vertical
                    if pixels.any():
                        density.append(rock_density(view, item, pixels, maps[0]))
        if density:
            values = np.concatenate(density)
            print(f'2x+ distant ground with at least 50% rock before overlays: {values.size} pixels, '
                  f'median {np.median(values):.1f} source texels/m')
        streamed = np.zeros_like(alpha)
        projected(sc, view, maps)
        for i in np.unique(view.owner):
            if i >= first:
                item = view.items[i]
                visible = view.owner == i
                near = raster.opacity_at(view, item, visible) if item.opacity is not None else 1.
                streamed[visible] = near
        alpha += (1 - alpha) * streamed
        for label, pixels in bands:
            if pixels.any():
                print(f'{label} ground: {pixels.sum()} pixels, mean rock opacity {alpha[pixels].mean():.1%}')
        # The streamed footprint changes when the cliff detector improves.
        # Compare against a fixed denominator too, including both surfaces.
        steep = bands[1][1] | bands[2][1]
        if steep.any():
            # A faint wash can hide a hole in the zero-opacity count
            # while leaving a visible patch of stretched photo. Measure
            # contiguous patches on the final depth-tested image as well.
            import colormatch
            print(f'2x+ ground with no rock: {np.count_nonzero(steep & (alpha == 0))} of {steep.sum()} pixels')
            missed = steep & (alpha == 0)
            skirts = np.isinf(stretch) & distant
            print('uncovered pixels by surface: '
                  f'block {(missed & ~distant).sum()}, distant slope {(missed & distant & ~skirts).sum()}, '
                  f'vertical skirt {(missed & skirts).sum()}')
            print('vertical skirt pixels with collapsed UVs: '
                  f'{(collapsed & missed).sum()} of {(vertical & missed).sum()} without rock')
            weak = steep & (alpha < .25)
            _, _, labels = colormatch._components(weak)
            largest = np.unique(labels, return_counts=True)[1].max(initial=0)
            print(f'2x+ ground below 25% rock: {weak.sum()} pixels, largest patch {largest} pixels')
        outside = steep & (streamed == 0)
        if outside.any():
            print(f'2x+ ground outside streamed rock: {outside.sum()} pixels, '
                  f'mean rock opacity {alpha[outside].mean():.1%}')
        after, _ = raster.picture(view, sc, underlay=img)
        raster.save(str(args.out / 'rock.png'), after)
        print('changed pixels', np.count_nonzero((after != img).any(axis=2)))


if __name__ == '__main__':
    main()
