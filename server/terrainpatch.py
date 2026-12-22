"""Terrain collision patches for collision islands off the terrain block (BeamMP support, the user, 2026-10-22: "As cars
spread apart they can have their own island of collision").

The engine collides with one TerrainBlock only (the first; the block follows the active car), so a vehicle far from
it has no ground. The mod (terrainpatch.lua) asks for a patch under each other island (collisionfoci.lua): a
collision-only shape (cdae collision_only: never drawn) of the same ground the block is made of (the graded DEM,
lifted under roads like the block), on a STEP_M grid, in PIECE_M pieces each placed at its own centre.
"""
import numpy as np
import fast

fast.require(703, "terrain collision patches")
_ef = fast._ef
if getattr(_ef, "TERRAIN_PATCH_ABI", None) != 1:
    raise fast.NativeMissing(f"terrain patches need TERRAIN_PATCH_ABI 1: {fast.REBUILD}")

STEP_M, SNAP_M = _ef.PATCH_STEP, _ef.PATCH_SNAP
MAX_SIDE_M, PIECE_M, MATERIAL = _ef.PATCH_MAX_SIDE, _ef.PATCH_PIECE, _ef.PATCH_MATERIAL
snap_box, cell_name = _ef.patch_snap, _ef.patch_cell


def grid(box, step=STEP_M):
    return _ef.patch_grid(tuple(box), step)


def pieces(box, side=PIECE_M):
    return _ef.patch_pieces(tuple(box), side)


def mesh(xs, ys, z, origin):
    """(positions (n, 3) float32 relative to origin (x, y, 0), triangles (m, 3) int32) of the height grid z
    (len(ys), len(xs)), two triangles a quad, counter-clockwise seen from above (the Rust earthfast.grid_mesh)."""
    pos, tris = fast._ef.grid_mesh(np.ascontiguousarray(xs, np.float64), np.ascontiguousarray(ys, np.float64),
                                   np.ascontiguousarray(z, np.float64), float(origin[0]), float(origin[1]))
    return np.asarray(pos), np.asarray(tris)


def build(frame, elev, box, prefix, step=STEP_M):
    """Write the patch for box (anchor-frame metres) as PIECE_M pieces, prefix + _<cell>.cdae each (collision only),
    named by their cell: a piece another patch of the same anchor already wrote is used as it is (the mod shares one
    object per cell, and fewer distinct shape paths load). elev(lat, lon) -> the ground's (geodetic) height, put in the
    anchor frame's up here as the block's (heightmap.py): raw heights stood the patches over the ground drawn by the
    Earth's curve, 7.8 m 10 km from the anchor, 18 m at the 15 km rebase (far cars on them seemed to float). Returns ([(path, (cx, cy))], triangles): each piece's file and centre, their triangles in all."""
    import cdae

    def sample(east, north):
        lat, lon, _ = frame.enu_to_geodetic(east, north, np.zeros(east.size))
        heights = np.asarray(elev(lat, lon), np.float64)
        return np.ascontiguousarray(frame.geodetic_to_enu(lat, lon, heights)[2], np.float64)

    return _ef.patch_build(tuple(box), str(prefix), step, sample, cdae.write)
