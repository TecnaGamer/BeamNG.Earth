"""Replay the mod's rim on a settled Worldlab capture with an edge-tagged terrain photo.
Run from the repository root with the Lua test dependency (lupa) and Worldlab dependencies.

python tools/worldlab/rim_compare.py CAPTURE OUT --eye -457 488 1100 --target -209 635 1001 --fov 40

Both runs use the same terrain, z-buffer and camera. Each uses the actual Lua vertex
colours and normals. 'mesh' uses Worldlab's solid lighting, 'terrain' its gentler
photo lighting on the same strip to isolate colour. Neither models BeamNG shaders.
"""
import argparse
import os
from pathlib import Path

import numpy as np
from lupa.luajit21 import LuaRuntime

import raster
import scene

# The capture stores blobs by digest. Only substitute the open calls for the two
# files of the displayed block. Leave the game's JPEG/PNG and .ter readers intact.
PLAN = b"""
package.path = 'mod/beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local R = require('beamngEarth/rimskirt')
local ffi = require('ffi')
local ter = '/temp/beamngEarth/replay/hm_1_0_0_1.ter'
local base = '/temp/beamngEarth/replay/hm_1_0_0_base.jpg'
return function(file, photo, side, N, sq, maxH)
  local function open(p) return io.open(p == ter and file or photo, 'rb') end
  local edges = assert(R.readPhoto(base, ter, 'replay', open), 'capture needs a new block photo with rim colours')
  local names = {}
  local hq, mat = R.readTerLines(ter, N, side, open, 0, N, { inner = {} }, {}, names)
  local nv = 4 * R.quadCount(N)
  local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
  local col = ffi.new('uint32_t[?]', nv)
  local p = { side = side, N = N, sq = sq, maxH = maxH, col = col, cs = R.sideColour(side, N, mat, R.palette(names)) }
  R.planSide(p, hq, mat, pos, nrm)
  local oldCol, oldNrm = ffi.string(col, 4 * nv), ffi.string(nrm, 12 * nv)
  p.edge = edges[side]
  R.planSide(p, hq, mat, pos, nrm)
  return ffi.string(pos, 12 * nv), oldCol, oldNrm, ffi.string(col, 4 * nv), ffi.string(nrm, 12 * nv)
end
"""


def draw_rim(sc, view):
    plan = LuaRuntime(encoding=None).execute(PLAN)
    block = sc.block
    rot, shift = sc.block_offset()
    files = [os.fsencode(sc.cap.blob_path(blob)) for blob in (block.ter, block.base)]
    for side in 'SNWE':
        raw, *attrs = plan(*files, side.encode(), block.n, block.s, block.msg['maxHeight'])
        xyz = np.frombuffer(raw, '<f4').reshape(-1, 3)
        pos = (xyz + [block.x0, block.y0, block.msg['zBase']]) @ rot.T + shift
        tris = (np.arange(0, len(pos), 4)[:, None] + [0, 1, 2, 0, 2, 3]).reshape(-1, 3)
        item = raster.Item('rim' + side, 'terrain', pos, tris)
        index = len(view.items)
        view.draw(item, pos, tris)
        if index < len(view.items):
            yield index, item, attrs, rot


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture')
    parser.add_argument('out', type=Path)
    parser.add_argument('--eye', type=float, nargs=3, required=True)
    parser.add_argument('--target', type=float, nargs=3, required=True)
    parser.add_argument('--fov', type=float, default=45)
    args = parser.parse_args()
    sc = scene.Scene(scene.Capture(args.capture))
    if sc.block is None or not sc.block.base:
        parser.error('capture needs a terrain block with a base photo')
    view = raster.View(np.array(args.eye), np.array(args.target), size=(1200, 750), fov=args.fov)
    raster.draw_scene(sc, view, only=['ground', 'terrain'])
    ground, _ = raster.picture(view, sc)
    sides = list(draw_rim(sc, view))
    mask = np.isin(view.owner, [i for i, *_ in sides])
    args.out.mkdir(parents=True, exist_ok=True)
    for variant, offset in [('palette', 0), ('photo', 2)]:
        mesh, terrain = ground.copy(), ground.copy()
        for index, item, attrs, rot in sides:
            m = view.owner == index
            if not m.any():
                continue
            cols = np.frombuffer(attrs[offset], 'u1').reshape(-1, 4)[:, :3]
            normals = np.frombuffer(attrs[offset + 1], '<f4').reshape(-1, 3) @ rot.T
            light = 0.62 + 0.38 * np.clip(raster._at(view, item, m, normals) @ [0.45, -0.35, 0.82], 0, 1)
            rgb = raster._at(view, item, m, cols)
            mesh[m] = rgb * light[:, None]
            terrain[m] = rgb * (0.8 + 0.2 * light[:, None])
        for shading, img in [('mesh', mesh), ('terrain', terrain)]:
            name = f'{variant}-{shading}.png'
            raster.save(str(args.out / name), img)
            print(name, contrast(img, mask))


if __name__ == '__main__':
    main()
