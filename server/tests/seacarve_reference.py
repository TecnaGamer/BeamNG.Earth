"""seacarve.py's water rasters as the Python that earthfast's searaster and seapolygons replaced (#1966, #1976), copied
unchanged from a5dc53468: test_sea_canopy_port.py compares both bit for bit. Not part of the server."""
import seacarve
from polygon import Path

globals().update({k: v for k, v in vars(seacarve).items() if not k.startswith("__")})


def _touches(m, other, k):
    """Are pixels of `other` within k pixels (shore_steps) of the mask m (its box only)?"""
    jm, im = np.nonzero(m)
    if len(jm) == 0:
        return False
    j0, j1 = max(0, int(jm.min()) - k - 1), min(m.shape[0], int(jm.max()) + k + 2)
    i0, i1 = max(0, int(im.min()) - k - 1), min(m.shape[1], int(im.max()) + k + 2)
    near = shore_steps(~m[j0:j1, i0:i1], k + 1) <= k
    return bool((near & other[j0:j1, i0:i1]).any())


def _box_mean(v, w, r):
    """The w-weighted mean of v over the (2r+1)^2 box around each cell (integral images); NaN where the
    box has no weight."""
    def box(a):
        c = np.pad(np.cumsum(np.cumsum(a, 0), 1), ((1, 0), (1, 0)))
        n, m = a.shape
        j, i = np.arange(n), np.arange(m)
        j0, j1 = np.clip(j - r, 0, n), np.clip(j + r + 1, 0, n)
        i0, i1 = np.clip(i - r, 0, m), np.clip(i + r + 1, 0, m)
        return c[j1][:, i1] - c[j0][:, i1] - c[j1][:, i0] + c[j0][:, i0]
    sw = box(w)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(sw > 0, box(v * w) / sw, np.nan)


def _components(mask):
    """The 8-connected components of a boolean grid: a list of (rows, cols) index arrays."""
    seen = np.zeros(mask.shape, bool)
    n, m = mask.shape
    out = []
    for j0, i0 in zip(*np.nonzero(mask)):
        if seen[j0, i0]:
            continue
        stack, rows, cols = [(j0, i0)], [], []
        seen[j0, i0] = True
        while stack:
            j, i = stack.pop()
            rows.append(j)
            cols.append(i)
            for dj in (-1, 0, 1):
                for di in (-1, 0, 1):
                    a, b = j + dj, i + di
                    if 0 <= a < n and 0 <= b < m and mask[a, b] and not seen[a, b]:
                        seen[a, b] = True
                        stack.append((a, b))
        out.append((np.array(rows), np.array(cols)))
    return out


class OldCarver(seacarve.SeaCarver):
    def _build_cell(self, x, y, with_bathy):
        """_build's work: (its answer, the bathymetry-less steps kept for the full build or None)."""
        own = self._water((mapcells.ZOOM, x, y))
        if own is None or not (self._sea_rows(own).size
                               or (self.dem is not None and (self._lake_rows(own).size
                                                             or self._river_rows(own).size))):
            return None, None           # no water in the cell itself: nothing to carve here
        n = CELL_PX + 2 * PAD_PX
        ox, oy = x * CELL_PX - PAD_PX, y * CELL_PX - PAD_PX      # z16 pixel of the raster's corner
        sea = np.zeros((n, n), bool)
        river = np.zeros((n, n), bool)
        lake = np.full((n, n), -1, np.int32)
        lake_ids = []
        around = [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx, dy) != (0, 0)]
        got = dict(zip(around, self._waters([(mapcells.ZOOM, x + dx, y + dy) for dx, dy in around])))    # (side by side)
        got[(0, 0)] = own
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                f = got[(dx, dy)]
                if f is None:
                    continue
                for i in self._sea_rows(f):
                    if self.dem is not None and str(f.attrs["subtype"][i]) not in SEA_SUBTYPES:
                        m = np.zeros((n, n), bool)
                        self._rasterise(f, i, m, ox, oy)
                        if not self._near_sea_level(m, ox, oy):
                            continue    # a lake's harbour or bay (the lake rows take it)
                        sea |= m
                        continue
                    self._rasterise(f, i, sea, ox, oy)
                if self.dem is not None:
                    for i in self._river_rows(f):
                        self._rasterise(f, i, river, ox, oy)
                    for i in self._lake_rows(f):
                        gid = str(f.ids[i])
                        if gid not in lake_ids:
                            lake_ids.append(gid)
                        m = np.zeros((n, n), bool)
                        self._rasterise(f, i, m, ox, oy)
                        lake[m] = lake_ids.index(gid)
        lat_c = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (y + 0.5) / (1 << mapcells.ZOOM)))))
        px = _px_m(lat_c)
        level = np.full((n, n), np.nan, np.float32)
        depth = np.zeros((n, n), np.float32)
        lake[sea] = -1                  # the sea wins where they overlap
        river &= ~sea & (lake < 0)
        outline = river.copy()          # every river outline (riverlines.py measures widths across it)
        through = self._river_line_px(x, y, ox, oy, n) if (self.dem is not None and lake_ids) else None
        for k in range(len(lake_ids)):
            m = lake == k
            if through is not None and (m & through).any():
                river |= m              # a river runs through it (a pool behind a dam, water=river): it
                continue                # flows, as the river (River objects), not a still lake tile
            lv = self._lake_level(m, ox, oy, px, wet=sea | river | (lake >= 0))
            if lv is None:
                continue
            if SEA_LO <= lv <= SEA_HI and _touches(m, sea, JOIN_SEA_PX):
                sea |= m                # a lagoon, a tidal pond: part of the sea
                continue
            if abs(lv - SEA_E) < 0.01:  # a lake at sea level away from the sea (the Netherlands'): not the sea's
                lv = SEA_E + LAKE_NOT_SEA_M     # tiles (sea_at), which flooded every town round it (GitHub #8)
            m &= ~self._lake_dry(m, lv, ox, oy)
            kmax = int(math.ceil(LAKE_DEPTH_CAP / DEPTH_SLOPE / px)) + 2
            st = shore_steps(m, kmax).astype(np.float32)
            depth[m] = np.minimum(LAKE_DEPTH_CAP, DEPTH_SLOPE * (st[m] - 0.5) * px)
            if natural.BATHY:           # the depth bands' floor where deeper (natural.py)
                band = self._bands(x, y, ox, oy, n)
                deep = m & np.isfinite(band) & (band > LAKE_DEPTH_CAP) if band is not None else None
                if deep is not None and deep.any():
                    kb = int(math.ceil(BATHY_MAX / SHORE_SLOPE / px)) + 2
                    sb = shore_steps(m, kb).astype(np.float32)
                    floor = np.minimum(np.minimum(band[deep], BATHY_MAX), SHORE_SLOPE * (sb[deep] - 0.5) * px)
                    depth[deep] = np.maximum(depth[deep], floor)
            level[m] = lv
        if river.any():
            rl = self._river_levels(river, ox, oy)
            if rl is not None:
                # (a river at sea level with no sea near: an inland one, the Vecht at Maarssen 50 km from the coast)
                tidal = river & (rl >= SEA_LO) & (rl <= SEA_HI) & sea.any()
                sea |= tidal            # a tidal river: the sea
                outline &= ~tidal
                river &= ~tidal & np.isfinite(rl)
                kmax = int(math.ceil(RIVER_DEPTH_CAP / DEPTH_SLOPE / px)) + 2
                st = shore_steps(river, kmax).astype(np.float32)
                depth[river] = np.minimum(RIVER_DEPTH_CAP, DEPTH_SLOPE * (st[river] - 0.5) * px)
                level[river] = rl[river]
                # wide stretches (a half width of WIDE_RIVER_M / 2 or more somewhere: the Susquehanna) are
                # area water like a lake, tiles fitted to its fall; one River ribbon that wide folded over
                # itself at bends and islands (holes, 2026-10-13). Narrow ones stay Rivers (the outline).
                core_k = int(math.ceil(WIDE_RIVER_M / 2 / px))
                wide = shore_steps(river, core_k) >= core_k
                for _ in range(core_k):                 # the core grown back over its own river
                    q = np.pad(wide, 1)
                    wide = (q[1:-1, 1:-1] | q[:-2, 1:-1] | q[2:, 1:-1] | q[1:-1, :-2] | q[1:-1, 2:]) & river
                outline &= ~wide
        if self.dem is not None:        # streams and the rivers the DEM does not flatten: their lines
            self._carve_lines(x, y, ox, oy, n, px, depth, level, outline)
        pre = None
        if not with_bathy and sea.any():
            # (kept for the build with the bathymetry, land_raster's in the background: only the sea's floor is left to
            # do, not the whole cell twice; _build keeps it unless its heights read short)
            pre = (sea.copy(), depth.copy(), level.copy(), outline.copy(), ox, oy, n, px)
        return self._finish(sea, depth, level, outline, ox, oy, n, px, with_bathy), pre

    def _finish(self, sea, depth, level, outline, ox, oy, n, px, with_bathy):
        """_build's last steps: the sea's floor (with its bathymetry when with_bathy and it can be had), the outline
        and level pads, the cell cut out. (depth, level, outline, complete) or None."""
        complete = True
        if sea.any():
            bathy = self._bathy(ox, oy, n) if with_bathy else None
            if bathy is None:           # no bathymetry (offline, refused): the generic floor, not cached
                complete = False
                kmax = int(math.ceil(DEPTH_CAP / DEPTH_SLOPE / px)) + 2
                st = shore_steps(sea, kmax).astype(np.float32)
                depth[sea] = np.minimum(DEPTH_CAP, DEPTH_SLOPE * (st[sea] - 0.5) * px)
            else:
                kmax = int(math.ceil(BATHY_MAX / SHORE_SLOPE / px)) + 2
                st = shore_steps(sea, kmax).astype(np.float32)
                # where the mosaic has no sea floor (its land DEM over Sydney Harbour: 2-6 m up) the generic floor,
                # not BATHY_MIN: 1 m of clear water showed the aerial photo's bridge shadow on the bed, 2026-10-18
                generic = np.minimum(DEPTH_CAP, DEPTH_SLOPE * (st - 0.5) * px)
                if natural.BATHY:       # where the mosaic has no sea floor: the depth bands' (natural.py)
                    band = self._bands(ox // CELL_PX + 1, oy // CELL_PX + 1, ox, oy, n)
                    if band is not None:
                        generic = np.where(np.isfinite(band) & (band >= BATHY_MIN),
                                           np.clip(band, BATHY_MIN, BATHY_MAX), generic).astype(generic.dtype)
                target = np.where(np.isfinite(bathy) & (bathy < -BATHY_MIN), np.clip(-bathy, BATHY_MIN, BATHY_MAX),
                                  generic)
                depth[sea] = np.minimum(target[sea], SHORE_SLOPE * (st[sea] - 0.5) * px)
            level[sea] = SEA_E
        for _ in range(OUTLINE_PAD_PX):  # the river mask a little wider than the water: a lookup next to a
            q = np.pad(outline, 1)      # river (the depth is bilinear) is never taken for a lake
            outline = q[1:-1, 1:-1] | q[:-2, 1:-1] | q[2:, 1:-1] | q[1:-1, :-2] | q[1:-1, 2:]
        inner = (slice(PAD_PX, -PAD_PX), slice(PAD_PX, -PAD_PX))
        if not (np.isfinite(level[inner]).any() or outline[inner].any()):
            return None
        for _ in range(LEVEL_PAD_PX):   # spread the levels onto the shore (bilinear lookups beside it)
            p = np.pad(level, 1, constant_values=np.nan)
            nb = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
            with np.errstate(all="ignore"):
                fill = np.nanmax(np.where(np.isfinite(nb), nb, -np.inf), axis=0)
            level = np.where(np.isnan(level) & np.isfinite(fill), fill, level).astype(np.float32)
        c = slice(PAD_PX - 1, PAD_PX + CELL_PX + 1)
        if natural.BATHY:               # (a neighbour's depth bands not at hand: built short, not kept)
            xy = (ox // CELL_PX + 1, oy // CELL_PX + 1)
            with self._lock:
                if xy in self._band_short:
                    self._band_short.discard(xy)
                    complete = False
        return depth[c, c].copy(), level[c, c].copy(), outline[c, c].copy(), complete

    @staticmethod
    def _river_rows(f):
        sub = f.attrs["subtype"]
        cls = f.attrs.get("class", np.full(len(sub), "", object))
        inter = f.attrs.get("is_intermittent", np.zeros(len(sub), bool))
        ok = np.isin(sub, RIVER_SUBTYPES) & ~np.isin(cls, RIVER_SKIP_CLASSES) & (f.kind == 3)
        return np.flatnonzero(ok & ~np.asarray(inter, bool))

    def _coarse_dem(self, m, ox, oy):
        """The DEM every RIVER_DEM_STEP pixels over m's bounding box: (grid, j0, i0), None without one."""
        jj, ii = np.nonzero(m)
        k = RIVER_DEM_STEP
        j0, j1 = jj.min() // k, jj.max() // k + 1
        i0, i1 = ii.min() // k, ii.max() // k + 1
        gj, gi = np.meshgrid(np.arange(j0, j1 + 1), np.arange(i0, i1 + 1), indexing="ij")
        lat, lon = _lonlat(ox + gi * k + k / 2, oy + gj * k + k / 2)
        try:
            e = np.asarray(self.dem.sample(lat.ravel(), lon.ravel(), LAKE_DEM_ZOOM), np.float64).reshape(gj.shape)
        except Exception as ex:
            log.debug("water levels: %s", ex)
            return None
        return e, j0, i0

    def _river_levels(self, m, ox, oy):
        """The water level of every river pixel (m): from the DEM every RIVER_DEM_STEP pixels, the lowest of
        the 3 x 3 samples around (the surface rather than a bank), quantised to LEVEL_Q. Only rivers whose
        surface the DEM flattens (US DEMs do for rivers wider than ~30 m): a connected river whose inner
        samples (away from its edge) stand more than RIVER_FLAT_M above that surface at their 90th
        percentile (a creek in a wide outline, a rough channel), or that has none, gets none (NaN: no
        water, no carving; riverlines.py draws it as River objects). NaN too where the DEM
        is more than WATER_BANK_M above the level. None without a DEM."""
        c = self._coarse_dem(m, ox, oy)
        if c is None:
            return None
        e, j0, i0 = c
        k = RIVER_DEM_STEP
        jj, ii = np.nonzero(m)
        cj, ci = jj // k - j0, ii // k - i0
        cm = np.zeros(e.shape, bool)
        cm[cj, ci] = True
        p = np.pad(np.where(cm, e, np.inf), 1, constant_values=np.inf)
        lo = np.min(np.stack([p[a:a + e.shape[0], b:b + e.shape[1]] for a in range(3) for b in range(3)]), axis=0)
        q = np.pad(cm, 1)
        inner = np.all(np.stack([q[a:a + e.shape[0], b:b + e.shape[1]] for a in range(3) for b in range(3)]), axis=0)
        flat = np.zeros(e.shape, bool)
        for comp in _components(cm):
            core = inner[comp]          # judged away from its edge (the outline's cells there read the banks)
            if core.any() and np.percentile((e[comp] - lo[comp])[core], 90) <= RIVER_FLAT_M:
                flat[comp] = True
        # the surface smoothed over the river's own samples (a flattened DEM still steps by ~0.6 m within
        # 128 m below a dam: tiles fitted to it split into dozens of small ones, 2026-10-13)
        sm = _box_mean(np.where(cm & np.isfinite(lo), lo, 0.0), (cm & np.isfinite(lo)).astype(np.float64),
                       RIVER_SMOOTH)
        lvl = np.round(sm[cj, ci] / LEVEL_Q) * LEVEL_Q
        ok = flat[cj, ci] & (e[cj, ci] <= lvl + WATER_BANK_M) & np.isfinite(lvl)
        out = np.full(m.shape, np.nan, np.float32)
        out[jj, ii] = np.where(ok, lvl, np.nan)
        return out

    def _lake_dry(self, m, level, ox, oy):
        """The pixels of a lake (m) whose DEM stands more than WATER_BANK_M above its level: banks and
        islands its outline includes, left dry."""
        c = self._coarse_dem(m, ox, oy)
        dry = np.zeros(m.shape, bool)
        if c is None:
            return dry
        e, j0, i0 = c
        k = RIVER_DEM_STEP
        jj, ii = np.nonzero(m)
        dry[jj, ii] = e[jj // k - j0, ii // k - i0] > level + WATER_BANK_M
        return dry

    @staticmethod
    def _sea_rows(f):
        """The rows of the sea: ocean polygons and water areas tagged as tidal ones (SEA_WATER_TAGS)."""
        sub = f.attrs["subtype"]
        ok = np.isin(sub, SEA_SUBTYPES)
        tags = f.attrs.get("tags")
        if tags is not None:
            ok |= np.array([any(t in str(v).replace(" ", "") for t in SEA_WATER_TAGS) for v in tags], bool)
        return np.flatnonzero(ok & (f.kind == 3))

    def _near_sea_level(self, m, ox, oy):
        """Is the DEM inside the pixels m (a water area tagged as the sea's: SEA_WATER_TAGS) near sea level (median at
        most TAG_SEA_MAX_M)? Lake Michigan's harbours, tagged harbour at 176 m, were carved as the sea down to 0 m:
        holes 180 m deep along Chicago's lakeshore (GitHub #45); Sydney Harbour's DEM reads 2-6 m. Yes without a DEM."""
        jj, ii = np.nonzero(m)
        if len(jj) == 0:
            return True
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:         # no DEM there yet: as tagged
            log.debug("tagged sea level: %s", ex)
            return True
        e = e[np.isfinite(e)]
        return not len(e) or float(np.median(e)) <= TAG_SEA_MAX_M

    @staticmethod
    def _lake_rows(f):
        sub = f.attrs["subtype"]
        cls = f.attrs.get("class", np.full(len(sub), "", object))
        inter = f.attrs.get("is_intermittent", np.zeros(len(sub), bool))
        name = f.attrs.get("name", np.full(len(sub), "", object))
        fountain = np.array(["fountain" in str(v).lower() for v in name], bool)
        ok = np.isin(sub, LAKE_SUBTYPES) & ~np.isin(cls, LAKE_SKIP_CLASSES) & (f.kind == 3) & ~fountain
        return np.flatnonzero(ok & ~np.asarray(inter, bool))

    def _lake_level(self, m, ox, oy, px, wet=None):
        """The water level of a lake (its pixels m): the median DEM height inside, away from the banks,
        quantised to LEVEL_Q, no higher than the ground round its shore
        (_shore_ground, away from the other water wet); None if it is too small or not flat (a river, bad data)."""
        cnt = int(m.sum())
        if cnt < LAKE_MIN_PX:
            return None
        inner = shore_steps(m, 3) >= 3
        jj, ii = np.nonzero(inner if inner.sum() >= 20 else m)
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)   # deterministic subsample
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:         # no DEM there yet: no lake for now
            log.debug("lake level: %s", ex)
            return None
        p10, p50, p90 = np.percentile(e, [10, 50, 90])
        if p90 - p10 > LAKE_FLAT_M:
            return None
        lv = p50
        shore = self._shore_ground(m, ox, oy, wet)
        if shore is not None:
            lv = min(lv, shore - SHORE_DROP_M)
        return float(round(lv / LEVEL_Q) * LEVEL_Q)     # (one at sea level and touching it joins the sea: raster)

    def _shore_ground(self, m, ox, oy, wet=None):
        """The SHORE_PCT percentile of the ground in a ring SHORE_RING_PX outside the lake's pixels m, but on the
        water wet (None: no ring in the raster or no DEM)."""
        jm, im = np.nonzero(m)
        if len(jm) == 0:
            return None
        r = SHORE_RING_PX[1] + 2                    # (the lake's box and the ring round it only)
        j0, j1 = max(0, int(jm.min()) - r), min(m.shape[0], int(jm.max()) + r + 1)
        i0, i1 = max(0, int(im.min()) - r), min(m.shape[1], int(im.max()) + r + 1)
        out = shore_steps(~m[j0:j1, i0:i1], SHORE_RING_PX[1] + 1)
        ring = (out >= SHORE_RING_PX[0]) & (out <= SHORE_RING_PX[1])
        if wet is not None:
            ring &= ~wet[j0:j1, i0:i1]
        jj, ii = np.nonzero(ring)
        jj, ii = jj + j0, ii + i0
        if len(jj) < 20:
            return None
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:
            log.debug("lake shore: %s", ex)
            return None
        e = e[np.isfinite(e)]
        return float(np.percentile(e, SHORE_PCT)) if len(e) >= 20 else None

    @staticmethod
    def _rasterise(f, i, water, ox, oy):
        n = water.shape[0]
        for part in f.parts(i):
            rings = []
            for ring in part:
                mx, my = _merc(ring[:, 1], ring[:, 0])
                rings.append(np.stack([mx - ox, my - oy], -1))
            allp = np.concatenate(rings)
            i0, j0 = max(0, int(np.floor(allp[:, 0].min()))), max(0, int(np.floor(allp[:, 1].min())))
            i1, j1 = min(n, int(np.ceil(allp[:, 0].max())) + 1), min(n, int(np.ceil(allp[:, 1].max())) + 1)
            if i1 <= i0 or j1 <= j0:
                continue
            gi, gj = np.meshgrid(np.arange(i0, i1) + 0.5, np.arange(j0, j1) + 0.5)
            pts = np.stack([gi.ravel(), gj.ravel()], -1)
            inside = np.zeros(len(pts), bool)
            for r in rings:             # even-odd: holes (islands) cut out
                inside ^= Path(r).contains_points(pts)
            water[j0:j1, i0:i1] |= inside.reshape(j1 - j0, i1 - i0)
