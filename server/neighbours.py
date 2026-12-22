"""A cell's eight neighbour cells' roads layers, for what reads past its own cell: lane flow, a road's home cell, the
regional classes (MapData.cell hooks a cell's roads layer with neighbours_hook as "_bnge_neighbours")."""
import threading
import weakref

import mapcells

_POOLS = {}                 # map_only -> the pool its reads run on (_neighbours)
_POOL_LOCK = threading.Lock()


def _mixed(joins, lays):
    """Fault the reader (revisit.fault(here=True)) when a layer of lays is of another join generation than joins (the
    owner's _bnge_joins; None: not checked): two generations read together are not kept (tq456 D, tq503)."""
    if joins is not None and any(f is not None and f.__dict__.get("_bnge_joins", joins) != joins for f in lays):
        import revisit
        revisit.fault(here=True)


def neighbours_hook(md, key, joins=None):
    """The callable a cell's roads layer carries (roads.lane_flow): the roads layers of the eight cells round it
    (_neighbours), held weakly: handed back while the map data (or a caller) still has them, asked again once gone; a
    cell without one is not asked again. A plain list made every layer keep its neighbours alive, and those theirs, so
    no roads layer a server process decoded was ever freed by MapData's memory cap (GitHub #893: 270 cells driven three
    times at MEM_MB 192, 647 layers alive for the 175 it kept and 500 MB of private memory, still growing; now 180 for
    180 and 241 MB, flat, in the same time). joins: the owner's join generation (mapdata._joins): a cell asked for whose
    layer is of another (one held from before the run's builds changed) faults the reader."""
    keys = _neighbour_keys(key)
    names = [str(k) for k in keys]
    # per mode (the build's roads, where the 3D solve put them in plan, or the map's own to the solve: roads.map_only,
    # MapData._planned): its lock and, per key, a weak reference to its roads layer, None (none there) or _UNREAD. A
    # lock each: the build's read of a neighbour waits for the 3D blocks under it, whose solve reads the map's own
    by_mode = {False: (threading.Lock(), [_UNREAD] * len(keys)), True: (threading.Lock(), [_UNREAD] * len(keys))}

    def run(want=None):
        """The eight layers (None where a cell has none); want: only the cells with these names are read (the others
        None unless at hand already): a caller that needs a few of them (a road's home cell, the cells a road
        crosses) does not have the rest decoded, and theirs (2026-11-11: most of a cold first block's halo)."""
        lock, refs = by_mode[_map_only()]
        with lock:
            got = [r() if r is not None and r is not _UNREAD else None for r in refs]
            # (a held stand-in past its time, or a layer marked short since STAND_IN_S, asked for, is read again:
            # mapdata._layer_stale; tq440 A, tq456 C1)
            todo = [i for i, r in enumerate(refs) if (r is _UNREAD or (r is not None and (got[i] is None or
                    _layer_stale(got[i]))))
                    and (want is None or names[i] in want)]
            if todo:
                for i, f in zip(todo, _neighbours(md, key, [keys[i] for i in todo])):
                    got[i] = f
                    refs[i] = weakref.ref(f) if f is not None else None
        # (a stand-in asked for, fresh or held, faults its reader on every read: its first taker's fault was the
        # pool task's, a held one had none; tq503 R1)
        asked = [f for i, f in enumerate(got) if want is None or names[i] in want]
        if any(f is not None and "_bnge_fallback" in f.__dict__ for f in asked):
            import revisit
            revisit.fault(here=True)
        _mixed(joins, asked)
        return got
    run.names = names
    return run


_UNREAD = object()
_NEAR = threading.local()


class map_neighbours:
    """In its with block this thread reads the cells round a cell (run, _neighbours) as the map has them (roads.map_only),
    whatever it reads its own cell as: a reader of a cell's decks asks the neighbours only for the lines its pairing and
    flow read, which the 3D solve's plan moves by a metre or two at most, and not for the blocks under them."""

    def __enter__(self):
        self.was = getattr(_NEAR, "on", False)
        _NEAR.on = True

    def __exit__(self, *exc):
        _NEAR.on = self.was


def _map_only():
    import roads
    return bool(roads.in_map_only() or getattr(_NEAR, "on", False))


def in_map_neighbours():
    """Whether this thread is in map_neighbours (#804: the decks reader's own layer planned, its neighbours the map's own)."""
    return getattr(_NEAR, "on", False)


def _layer_stale(f):
    import mapdata
    return mapdata._layer_stale(f)


def _neighbour_keys(key):
    """The keys of the eight cells round key (fewer at the map's top and bottom rows)."""
    return [mapcells.CellKey(key.z, (key.x + dx) % key.n, key.y + dy)
            for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx or dy) and 0 <= key.y + dy < key.n]


def _neighbours(md, key, keys=None):
    """The roads layers of the eight cells round key (or of keys), asked at once (one after another, cold, they held a
    fresh place's first road tile ~7 s: 2026-10-27 A/B)."""
    import roads
    keys = _neighbour_keys(key) if keys is None else keys
    # (the caller's view on the pool's threads: the solve reads the map's own, map_only. A pool each: the build's read
    # of a cell waits for the 3D blocks under it, whose solve reads its cells' neighbours on the map's pool)
    mine = _map_only()
    with _POOL_LOCK:
        pool = _POOLS.get(mine)
        if pool is None:
            from runtimeprofiler import ThreadPoolExecutor
            pool = _POOLS[mine] = ThreadPoolExecutor(8, thread_name_prefix="neighbour-cells" + ("-map" if mine else ""))

    def read(k):
        if mine:
            with roads.map_only():
                return md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        return md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
    futs = [pool.submit(read, k) for k in keys]
    import jobtrace
    if jobtrace.ON:     # (BNGE_JOBTRACE, tq449: a plan window's wait for them named, not the bound future's f_read)
        return [jobtrace.fut_result("f_neighbour_cells", f) for f in futs]
    return [f.result() for f in futs]
