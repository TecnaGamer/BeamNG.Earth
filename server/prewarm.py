"""One small shape listing every material the server's own shapes use (buildings, road meshes, sidewalks, bridges,
tunnels, wires, runway markings), loaded once by the mod when it connects (hello.prewarm).

The first shape in a game session that uses a material sets it up (its shaders): a tunnel's first tile took 65 ms
to load, every later one ~2 ms; one shape with a triangle per material took 117 ms once, after which the tunnel's
first tile took 2.9 ms (this PC, 2026-10-20; a Steam Deck is ~2.5x slower). Loaded while the level starts, those
first uses no longer stall the frames of a drive.

    vfs = prewarm.write(out_dir, vfs_dir)     # "<vfs_dir>/prewarm.cdae"
"""
import os

import fast

NAME = "prewarm.cdae"
NAME_X = "prewarm_x.cdae"     # the road meshes' other vertex format (road_materials); the mod loads it beside NAME
# materials the code names at run time, not in a constant the scan below finds
EXTRA = ("line_yellow", "line_white", "bne_wire", "bne_cat_wire_copper", "bne_cat_wire_bronze", "bne_cat_wire_steel", "bne_cat_wire_ins", "bne_cable_steel", "bne_cable_reflector")   # (the median cable barrier's: medians.py)


def _native():
    fast.require(703, "material prewarm")
    if getattr(fast._ef, "PREWARM_ABI", None) != 1:
        raise fast.NativeMissing(f"prewarm needs PREWARM_ABI 1: {fast.REBUILD}")
    return fast._ef


def _lists(plain, extended):
    """Pass the live tables to Rust. Keep lazy imports visible to the app packager."""
    import airportgrade
    import junctions
    import roadmesh
    import roads
    import roadwear

    tables = plazas = None
    if plain:
        import bgsigns
        import buildings
        import exitsigns
        import mergesigns
        import milemarkers
        import rails
        import railways
        import sidewalks
        import speedsigns
        # Only explicit building materials. Its "bne_bld_fac_..." looks add tints to a base material.
        tables = ((buildings.MATERIALS, sidewalks.MATERIALS, exitsigns.GUIDE_MATERIALS,
                   milemarkers.MATERIALS, mergesigns.MATERIALS, speedsigns.MATERIALS,
                   bgsigns.MATERIALS),      # (Bulgaria's bend boards and rail beacons, in the speed signs' mesh)
                  rails, railways)
    if extended:
        import plazas
    return _native().prewarm_materials((roads, junctions, airportgrade), roadmesh,
                                       (roads.DIRT_MATERIALS, roadwear.MATERIALS), EXTRA, tables, plazas)


def materials():
    """The sorted material names the server's shapes may use."""
    return _lists(True, False)[0]


def road_materials():
    """Sorted materials for the roads' second-UV and colour vertex format."""
    return _lists(False, True)[1]


def _shape(path, mats, extra=False):
    """A tiny triangle per material, optionally with a second UV and a colour."""
    import cdae
    positions, tris, uv, ids, uv2, colors = _native().prewarm_geometry(len(mats), extra)
    kw = dict(uvs2=uv2, colors=colors) if extra else {}
    cdae.write(path, positions, tris, close=False, uvs=uv, material=mats, tri_materials=ids,
               object_name="prewarm", **kw)


def write(out_dir, vfs_dir):
    """The shape written to out_dir (and, with the dirt strips on, its NAME_X sibling); returns its vfs path."""
    import roads
    extended = roads.DIRT_STRIPS
    plain, road = _lists(True, extended)
    _shape(os.path.join(out_dir, NAME), plain)
    if extended:
        _shape(os.path.join(out_dir, NAME_X), road, extra=True)
    else:
        try:
            os.remove(os.path.join(out_dir, NAME_X))
        except OSError:
            pass
    return f"{vfs_dir}/{NAME}"
