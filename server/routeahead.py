"""Temporary bindings to the Rust route and tile planner. earthd owns the fetch loop."""
import fast

fast.require(703, "route and terrain prefetch")
if getattr(fast._ef, "ROUTE_AHEAD_ABI", None) != 1:
    raise fast.NativeMissing(f"route and terrain prefetch needs ROUTE_AHEAD_ABI 1: {fast.REBUILD}")

_native = fast._ef.routeahead
arc_length_points = _native.arc_length_points
need = _native.need
done_count = _native.done_count
keys_around = _native.keys_around
cells_near_points = _native.cells_near_points
