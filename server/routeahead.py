"""Temporary bindings to the Rust route and tile planner. earthd owns the fetch loop."""
import fast

fast.require(718, "route and terrain prefetch")
if getattr(fast._ef, "ROUTE_AHEAD_ABI", None) != 2:
    raise fast.NativeMissing(f"route and terrain prefetch needs ROUTE_AHEAD_ABI 2: {fast.REBUILD}")

_native = fast._ef.routeahead
arc_length_points = _native.arc_length_points
need = _native.need
keys_around = _native.keys_around
cells_near_points = _native.cells_near_points


def done_count(dem, mapdata, dem_keys, cell_layer_pairs):
    """How many of need()'s keys are already on disk (dem.has / mapdata.has: no tile or cell is fetched). Python: the
    first dem.has of a session reads Mapterhorn's file list, which may be a download, and no Rust frame may be on the
    thread then (tests/test_exit_network.py)."""
    return (sum(1 for k in dem_keys if dem.has(*k)) +
            sum(1 for key, layer in cell_layer_pairs if mapdata.has(key, layer)))
