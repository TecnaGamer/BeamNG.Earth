"""Low-cost natural cliff surfaces on the distant terrain's existing triangles.

No extra geometry, colliders, downloads, or live native shape changes. Keep the
terrain's exact positions/triangles and skirts; split vertices only at material
and coherent wall-chart boundaries. Its existing LOD/streaming controls the cost.
"""
from cliffsettings import CLIFF_KERNEL
import math
import io
import struct
import logging
from functools import lru_cache
from pathlib import Path
import sys
import numpy as np
import cliffmaterial as cm
import clifftypes

WORLD_M_PER_DEG = 111320.0
EXPOSED_CLASSES = (20, 30, 60)  # shrub, grass, bare
FOREST_CLASS = 10
MATERIALS = ('bne_far_cliff_strata_blend', 'bne_far_cliff_canyon_blend', 'bne_far_cliff_arid_blend')
PHOTO_BLUR_M = 48.0  # low-frequency colour, not trees/roads stretched down the face
PHOTO_BLEND = 1.0  # macro albedo comes from the same terrain photo, without a fixed rose cast
NORMAL_SCALE_TIERS = ((3072.0, 2.0), (6144.0, 4.0))  # physical tile width -> scale; allow for Mercator tiles smaller than nominal L4/L5
EXTREME_NORMAL_WIDTH_SCALE = 1.5  # keep broad mid-distance features, halve horizon width
log = logging.getLogger('earthd.farcliffs')


def normal_scale(tile_size):
    """Larger features on coarse far tiles; follows streaming LOD, not live shapes."""
    scale = 1.0
    for width, multiplier in NORMAL_SCALE_TIERS:
        if tile_size >= width:
            scale = multiplier
    return scale


def classify(built, frame, surface=None):
    """Per-triangle family (-1 terrain, 0 default, 1 canyon, 2 arid), no network waits.

    Known exposed land qualifies globally. Missing land cover qualifies only in
    explicit canyon regions or the arid climate rule, so dry cliff coverage does
    not depend on near-road land-cover prefetch. Sheer forest-labelled rim walls
    qualify too; ordinary forest slopes and other known exclusions still win.
    """
    p, t = built.positions, built.tris
    labels = np.full(len(t), -1, np.int8)
    import fast
    fast.require(CLIFF_KERNEL, "distant cliff selection")
    index, centers, forest_wall = fast._ef.cliff_far_candidates(
        np.ascontiguousarray(p, float), np.ascontiguousarray(t, np.int64),
        built.size / (built.grid.shape[0] - 1))
    if not len(index):
        return labels
    centers += np.asarray(built.pos)
    lat,lon,_ = frame.enu_to_geodetic(*centers.T)
    classes = np.zeros(len(index),np.uint8)
    if surface is not None:
        classes,_ = surface.classes(lat,lon,fetch=False)  # cached only; never fetches/waits
    # WorldCover observes the canopy from above: trees on a rim can label the
    # nearly vertical wall below as forest. Keep ordinary forest slopes excluded,
    # but allow its existing terrain faces to carry the lightweight rock surface.
    # This never permits crops, buildings, snow, water or wetlands.
    families = clifftypes.far_families(lat, lon, classes, (*EXPOSED_CLASSES, FOREST_CLASS))
    families[(classes == FOREST_CLASS) & ~forest_wall] = -1
    labels[index] = families
    return labels


def projection_axes(positions, tris, labels):
    """Choose coherent wall charts using the native connected-face selector."""
    import fast
    return fast._ef.cliff_far_projection_axes(np.ascontiguousarray(positions, float),
        np.ascontiguousarray(tris, np.int64), np.ascontiguousarray(labels, np.int8))


def terrain_colors(texture, uv, size, *, blur_m=PHOTO_BLUR_M, encoded=False):
    """Blur the tile's existing satellite DDS, sample south-up UV.

    Bake the macro photo field into existing vertices: no new GPU textures,
    materials per tile, triangles or downloads. Keep its luminance/shadows.
    """
    if texture is None:
        return None
    from PIL import Image
    import fast
    try:
        data = Path(texture).read_bytes()
        # Pillow cannot open BC1_UNORM_SRGB (72). BC1_UNORM (71) has identical
        # blocks; retag only this CPU copy to read the original encoded colours.
        # Leave the on-disk sRGB tag intact for the game's lighting pipeline.
        if (len(data) >= 148 and data[:4] == b'DDS ' and data[84:88] == b'DX10'
                and struct.unpack_from('<I', data, 128)[0] == 72):
            data = data[:128] + struct.pack('<I', 71) + data[132:]
        with Image.open(io.BytesIO(data)) as im:
            if encoded:
                # The local tint already uses the photo's 8-bit encoding.
                # Sample it directly without filtering the whole tile.
                return _sample_colors(np.asarray(im.convert('RGB')), uv, periodic=False)
            sigma = max(0.0, blur_m*im.width/max(size,1))
            rgb = fast._ef.cliff_far_photo_field(np.asarray(im.convert('RGB')), sigma)
    except (OSError, ValueError) as e:
        log.debug('cliff colour fallback for %s: %s', texture, e)
        import revisit
        revisit.fault(here=True)    # (reference colours under the DDS's digest: not kept, rule K)
        return None
    return _sample_colors(rgb, uv, periodic=False)


def _sample_colors(grid, uv, *, periodic):
    import fast
    return fast._ef.cliff_far_sample_colors(np.ascontiguousarray(grid, np.float32),
                                           np.ascontiguousarray(uv, float), periodic)


@lru_cache(maxsize=2)
def _canyon_detail_field(family=1):
    """Low-frequency shader modulation, used only to match boundary colors.

    Read the shipped material rather than maintaining another artistic palette.
    Filter in linear light so distant mip levels retain the same mean. This is
    a CPU lookup, not an additional runtime texture or a texture modification.
    """
    import json
    from PIL import Image
    import cliffcolors
    import fast
    import modtextures
    root=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[1]))/'mod/beamng_earth'
    material=root/'levels/beamng_earth/art/shapes/beamngEarth/cliff_materials.src.json'
    stage=json.loads(material.read_text())[MATERIALS[family]]['Stages'][0]
    # Reduce one output row at a time: a 4K asset must not create several
    # full-resolution float images in every terrain worker. Assets are POT.
    factor=cliffcolors.linear(stage['baseColorFactor'][:3])/cm.SATELLITE_HEADROOM
    filtered=np.empty((64,64,3),np.float32)
    # Installation owns DDS conversion; the server reads the portable lossless
    # source, also bundled in frozen builds, rather than a player's mod directory.
    source_root = root.parent/'texture_sources'
    entry = modtextures.manifest(source_root/'textures.json')[stage['detailMap'].lstrip('/')]
    with Image.open(source_root/entry['source']) as im:
        if im.width % 64 or im.height % 64:
            raise ValueError('cliff detail sources must have dimensions divisible by 64')
        rows=im.height//64
        for y in range(64):
            strip=im.crop((0,y*rows,im.width,(y+1)*rows)).convert('RGB')
            filtered[y]=fast._ef.cliff_far_detail_row(np.asarray(strip), 64,
                                                    stage['detailBaseColorMapStrength'], factor.tolist())
    return np.flipud(filtered).copy()


def canyon_detail_gain(uv, family=1):
    """Periodic bilinear macro albedo multiplier in the existing wall chart."""
    return _sample_colors(_canyon_detail_field(family), uv, periodic=True)


def geometry(built, frame, terrain_uv, terrain_uv2, terrain_material, surface=None, terrain_texture=None):
    """CDAE arguments, or None when no cliff qualifies. Triangle count is exact."""
    labels = classify(built,frame,surface)
    if not np.any(labels >= 0):
        return None
    p,t = built.positions,built.tris
    import cliffcolors
    photo = terrain_colors(terrain_texture, terrain_uv, built.size)
    boundary = np.empty(0,np.int64)
    if photo is not None:
        # At a real cliff/terrain boundary use the precise adjoining photo,
        # interpolating toward the blurred interior over the existing triangles.
        # Exclude skirts: tile borders alone must not change the color filter.
        import fast
        boundary = fast._ef.cliff_far_boundaries(np.ascontiguousarray(p, float),
            np.ascontiguousarray(t, np.int64), np.ascontiguousarray(labels, np.int8))
        if len(boundary):
            exact = terrain_colors(terrain_texture, terrain_uv[boundary], built.size, blur_m=0)
            if exact is not None:
                photo[boundary] = exact
    references = (cliffcolors.linear(cm.FAR_STRATA_MEDIAN_SRGB)*cm.FAR_STRATA_COLOR_FACTOR,
                  cliffcolors.linear(cm.CANYON_MEDIAN_SRGB)*cm.CANYON_COLOR_FACTOR,
                  cliffcolors.linear(np.array([.63,.57,.48])))
    world = p+np.asarray(built.pos)
    lat,lon,elev = frame.enu_to_geodetic(*world.T)
    # Shared with near cliffs: metres in the geographic chart, true elevation.
    x,y = lon*WORLD_M_PER_DEG,lat*WORLD_M_PER_DEG
    use_y = projection_axes(p,t,labels)
    normal_repeat = normal_scale(built.size)
    canyon_width = (EXTREME_NORMAL_WIDTH_SCALE if built.size >= NORMAL_SCALE_TIERS[-1][0]
                    else cm.FAR_CANYON_NORMAL_WIDTH_SCALE)
    scales = np.array([[cm.WIDTH_M, cm.height_span(cm.NATURAL), normal_repeat, normal_repeat],
                       [cm.WIDTH_M, cm.height_span(cm.CANYON), normal_repeat*canyon_width, normal_repeat],
                       [cm.WIDTH_M, cm.height_span(cm.NATURAL), 1., 1.]])
    import fast
    groups = fast._ef.cliff_far_layout(np.ascontiguousarray(t, np.int64),
        np.ascontiguousarray(labels, np.int8), np.ascontiguousarray(use_y, bool),
        np.ascontiguousarray(np.column_stack((x, y, elev))), np.ascontiguousarray(terrain_uv, float),
        np.ascontiguousarray(terrain_uv2, float) if terrain_uv2 is not None else np.zeros((len(p), 2)),
        np.ascontiguousarray(built.planar, float), scales)
    arrays = {k:[] for k in ('positions','tris','normals','uvs','uvs2','tangent_uvs','colors','tri_materials')}
    for material, used, remap, uv, uv2, tangent in groups:
        arrays['positions'].append(p[used]); arrays['normals'].append(built.normals[used])
        arrays['tris'].append(remap)
        arrays['uvs'].append(uv); arrays['uvs2'].append(uv2); arrays['tangent_uvs'].append(tangent)
        if material == 0:
            colors=np.full((len(used),4),255,np.uint8)
        else:
            target=(np.broadcast_to(references[material-1],(len(used),3)).copy()
                    if photo is None else photo[used].copy())
            if material in (2,3) and len(boundary):
                edge=np.isin(used,boundary)
                # Cancel the broad authored bed's gain at the shared vertices.
                # Raster interpolation tapers that correction across boundary
                # triangles; interior vertices keep the full stronger layering.
                # Normals, photo shadows and all geometry remain unchanged.
                target[edge]/=np.maximum((canyon_detail_gain(uv[edge]) if material == 2 else canyon_detail_gain(uv[edge],2)),.1)
            colors=cliffcolors.material_tint(target,np.ones(3),PHOTO_BLEND)
        arrays['colors'].append(colors)
        arrays['tri_materials'].append(np.full(len(remap),material,np.int32))
    result={key:np.concatenate(values) for key,values in arrays.items()}
    result['material']=[terrain_material,*MATERIALS]
    return result


PROJECTED = 'bne_sheer_ground'


def _wall_weight(built, step, up):
    import colormatch
    # Reuse the full-resolution slopes from far_local_mesh, even on
    # simplified tiles. The apron and feather are in metres across LODs.
    x, y = np.rint(built.planar * (len(built.grid) - 1)).astype(np.intp).T
    core = np.zeros(built.grid.shape, bool)
    steep = up < .38
    core[y[steep], x[steep]] = True
    apron = colormatch.dilate(core, max(1, round(22. / step)))
    field = colormatch.dt_blur(apron[:, :, None], max(1., 12. / step))
    coverage = np.clip((field[y, x, 0] - .045) / .82, 0., 1.)
    # Neighbouring tiles can have different interiors and grid steps.
    # At the shared edge trust the slope itself, then ease into the apron.
    edge = np.minimum(built.planar, 1 - built.planar).min(axis=1) * built.size
    blend = np.clip(edge / 22., 0., 1.)
    # Keep the same 2x stretch threshold as the streamed rock, including
    # narrow ledges too small to survive the blurred coverage mask alone.
    wall = np.clip((.89 - up) / .39, 0., 1.)
    coverage = np.maximum(coverage, np.clip((.66 - up) / .16, 0., 1.))
    return (wall + blend * (coverage - wall)) * np.clip((.99 - up) / .22, 0., 1.)


def _ledge_weight(built, step, up):
    """Recover short outcrops missed by averaged normals on the two finest grids."""
    import sheerrock
    # The near detector tests the steepest corner, so opposite sides
    # of a narrow fold do not cancel. Require several cells at 2x stretch.
    rise = sheerrock._rise_squared(built.grid)
    if np.count_nonzero(rise >= 3. * step * step) < 8:
        return None
    # Like the near skin, share the strongest incident slope at each
    # vertex. Work on the small grid before gathering the mesh indices.
    z = np.pad(rise, 1)
    peak = np.maximum.reduce((z[:-1, :-1], z[1:, :-1], z[:-1, 1:], z[1:, 1:]))
    x, y = np.rint(built.planar * (len(built.grid) - 1)).astype(np.intp).T
    corner = step / np.sqrt(step * step + peak[y, x])
    # Protect level shelves and the roadway at the lip of a cutting.
    weight = np.clip((.99 - up) / .21, 0., 1.) * np.clip((.61 - corner) / .11, 0., 1.)
    # A single steep cell can paint an entire edge even when the adjacent
    # tile is gentle enough to have no rock pass. At the perimeter feather
    # by the actual vertex slope. Keep full coverage at 2x stretch.
    last = len(built.grid) - 1
    edge = (x == 0) | (y == 0) | (x == last) | (y == last)
    fade = np.clip((.56 - up[edge]) / .06, 0., 1.)
    # Opposite LODs can disagree on the normal at the same ledge.
    # The uphill run along their shared edge is independent of each
    # tile's interior. Retain detail below it even on a smoothed tile.
    i, j = x[edge], y[edge]
    dx = (j == 0) | (j == last)
    dy = ~dx
    high = np.maximum(built.grid[np.minimum(j + dy, last), np.minimum(i + dx, last)],
                      built.grid[np.maximum(j - dy, 0), np.maximum(i - dx, 0)])
    grade = (high - built.grid[j, i]) / step
    weight[edge] *= np.maximum(fade * fade, np.clip((grade - .65) / .85, 0., 1.))
    # A fine vertex halfway along a coarse edge also needs the
    # interpolated *material* of its endpoints. Only use parent edges
    # that have actually been straightened, never a natural ridge.
    if built.sink is not None and built.size == 128 and step == 2:
        field = np.zeros_like(built.grid)
        field[j, i] = weight[edge]
        for axis, origin in enumerate(built.pos[:2]):
            side = 0 if origin % (2 * built.size) == 0 else -1
            h = built.grid[:, side] if axis == 0 else built.grid[side]
            w = field[:, side] if axis == 0 else field[side]
            if np.array_equal(h[1::2], .5 * (h[:-2:2] + h[2::2])):
                w[1::2] = .5 * (w[:-2:2] + w[2::2])
        weight[edge] = field[j, i]
    return weight


def _ledge_uv(built, ids, step):
    """Flatten short, folded cuts as one patch. A separate wall axis for
    every turn leaves triangular seams. Give long uphill edges more
    texture space at the expense of their shorter neighbours. Pin the
    perimeter so both LODs interpolate the same texture on a shared edge.
    """
    grid = built.grid
    x, y = np.rint(built.planar[ids] * (len(grid) - 1)).astype(np.intp).T
    interior = (x > 0) & (y > 0) & (x < len(grid) - 1) & (y < len(grid) - 1)
    x, y = x[interior], y[interior]
    h = grid[y, x]
    heights = grid[y[:, None] + [0, 0, -1, 1], x[:, None] + [-1, 1, 0, 0]]
    rise = heights - h[:, None]
    lengths = np.sqrt(step * step + rise * rise)
    # At most .2 cells per component. Even a right triangle with all
    # three corners displaced towards its centre cannot fold over.
    offset = np.clip(.35 * (lengths[:, ::2] - lengths[:, 1::2]), -.2 * step, .2 * step)
    # Keep coordinates small for float UVs, using the same phase across
    # the anchor's tiles. These cuts have much less relief than full walls.
    period = 40.
    uv = built.positions[ids, :2] + np.remainder(built.pos[:2], period)
    uv[interior] += offset
    return uv / period


def projected(built, frame, uv, uv2, material, surface, texture):
    """Use the existing far surface beyond the streamed wall, never its skirts."""
    import fast
    import sheerrock
    import cliffcolors
    if surface is None or texture is None or built.grid is None or len(built.grid) < 2 or abs(frame.lat0) >= 75:
        return None
    step = built.size / (len(built.grid) - 1)
    if not 0 < step <= 16:
        return None
    up = built.normals[:, 2]
    core = up < 1 / 3
    steep = up < .5
    broad = np.count_nonzero(core) >= 8 and np.count_nonzero(steep) >= 16
    # Keep gentle ground on the cheap path. A localised road cut can
    # have a very steep face but only one steep *smoothed* normal.
    if not broad and (step > 4 or not steep.any()):
        return None
    fast.require(CLIFF_KERNEL, "distant cliff projection")
    weight = _wall_weight(built, step, up) if broad else _ledge_weight(built, step, up)
    if weight is None:
        return None
    p = np.ascontiguousarray(built.positions, float)
    t = np.ascontiguousarray(built.tris, np.int64)
    # Restrict geographic conversion and land-cover sampling to the
    # candidate triangles. Include all three corners for exclusions.
    active = weight > 0
    a, b, c = t.T
    idx = np.flatnonzero(active[a] | active[b] | active[c])
    if len(idx) < 48:
        return None
    sample = np.flatnonzero(np.bincount(t[idx].ravel()))
    lat, lon, height = frame.enu_to_geodetic(*(p[sample] + built.pos).T)
    cover, complete = surface.classes(lat, lon, fetch=False)
    if not complete:
        import revisit
        revisit.fault(here=True)
    # A top-down forest label can include a wall. Exclude water, buildings,
    # crops, snow and unknown land cover from the surrounding apron.
    eligible = np.zeros(len(p), bool)
    eligible[sample] = np.isin(cover, (*EXPOSED_CLASSES, FOREST_CLASS))
    if broad:
        if np.count_nonzero(core & eligible) < 8 or np.count_nonzero(steep & eligible) < 16:
            return None
    elif not np.any(steep & eligible) or np.count_nonzero((weight >= .5) & eligible) < 8:
        return None
    weight[~eligible] = 0.
    # Skirts have zero horizontal area. Preserve the original photo UVs
    # there and on triangles that touch an excluded ground class.
    a, b, c = t[idx].T
    x, y = p[:, 0], p[:, 1]
    real = (x[b] - x[a]) * (y[c] - y[a]) > (x[c] - x[a]) * (y[b] - y[a]) + 1.e-5
    labels = np.full(len(t), -1, np.int8)
    labels[idx[real & eligible[a] & eligible[b] & eligible[c]]] = 0
    weight[fast._ef.cliff_far_boundaries(p, t, labels)] = 0.
    idx = idx[(labels[idx] == 0) & ((weight[a] > 0) | (weight[b] > 0) | (weight[c] > 0))]
    if len(idx) < 48 or len(idx) == len(t):
        return None
    ground_mask = np.ones(len(t), bool)
    ground_mask[idx] = False
    ids, tris = sheerrock._compact(t[idx].ravel())
    tris = tris.reshape(-1, 3)
    normals = built.normals[ids]
    weight = weight[ids]
    rgb = terrain_colors(texture, uv[ids], built.size, blur_m=0, encoded=not broad)
    if rgb is None:
        return None
    pos = p[ids]
    local = np.searchsorted(sample, ids)
    lat, lon, height = lat[local], lon[local], height[local]
    if not broad and np.max(np.ptp(pos[tris, 2], axis=1)) <= 6 * step:
        vtx, rock, chart = np.arange(len(ids)), tris, _ledge_uv(built, ids, step)
    else:
        vtx, rock, chart = sheerrock.chart(pos, tris, normals, lat, lon, height, np.zeros_like(pos), join=not broad)
    photo = cliffcolors.srgb(rgb) * 255 if broad else rgb
    gain = weight[:, None]
    # The rock layer uses a 1.6 multiplier, so 128 gives a tint of
    # roughly 205 on the same 255 scale as the near skin.
    if broad:
        bands, _, _ = sheerrock.mineral(lat, lon, height)
        target = 128. * bands[:, None]
    else:
        # Narrow cuts sit among trees and grass. Preserve their local
        # colour and illumination as the detail rises out of the photo.
        # Only sustained steep slopes approach the main wall's albedo.
        target = 128.
        light = np.clip((.59 - normals[:, 2:3]) / .28, .12, 1.)
        # Normals are one-sided at the perimeter. Use the local photo's
        # tint there so a change in tessellation cannot brighten one side.
        edge = built.planar[ids]
        light[((edge == 0) | (edge == 1)).any(axis=1)] = .12
        gain = gain * light
    tint = np.rint(photo * (1 - gain) + gain * target)
    colors = np.full((len(ids), 4), 255, np.uint8)
    colors[:, :3] = np.clip(tint, 0, 255)
    fade = np.column_stack((.5 * weight, np.full(len(ids), .5)))
    ground, remap = sheerrock._compact(t[ground_mask].ravel())
    return dict(positions=np.vstack((p[ground], pos[vtx])),
                normals=np.vstack((built.normals[ground], normals[vtx])),
                tris=np.vstack((remap.reshape(-1, 3), rock + len(ground))),
                uvs=np.vstack((uv[ground], chart)), uvs2=np.vstack((uv2[ground], fade[vtx])),
                tangent_uvs=np.vstack((built.planar[ground], chart)),
                colors=np.vstack((np.full((len(ground), 4), 255, np.uint8), colors[vtx])),
                material=[material, PROJECTED],
                tri_materials=np.repeat([0, 1], [len(t) - len(idx), len(idx)]))
