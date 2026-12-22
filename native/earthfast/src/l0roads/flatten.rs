//! L0 roads ("fake it until it loads", retro_optimization_study I): a provisional block's road corridors flattened
//! into its own heights before any road plan exists, so the roads painted into it can be driven without the
//! elevation data's bumps and side slopes for the 20-120 s until the graded block (grading.py's plans) replaces it.
//! A cheap stand-in for the grading, not a copy: each road's profile is its own centreline's heights in the block
//! (a running median, then a Gaussian-weighted local line of the grading's per-class sigma), its core (carriageway +
//! shoulder) laid flat across at that profile, the ground eased back over T_MIN..T_MAX (1:SLOPE_RUN) beyond. A side
//! road ending at a main road takes its height at the main road's edge, eased in along it (the grading's junction
//! snap); where cores overlap the higher class rank wins; the targets are rounded over a few metres last (the
//! junctions' kinks). Measured against the graded blocks (Pittsburgh's South Side Slopes, Genoa, 2026-11-11): bumps on
//! the roads 4.5 / 1.3 a km raw, 0.6 / 0.3 here, 0.9 / 0.5 graded; side slope 6.6 / 3.3 % raw, 1.1 / 0.7 % here.
//! Order-independent and local: a sample's value depends only on the roads within T_MAX of it and their heights within
//! 3 sigma (plus a junction's taper) along them, so two overlapping blocks agree except within that reach of their
//! edges.

/// An ordered polyline in local metres. The caller omits bridges and
/// tunnels and supplies the same class parameters used for road grading.
pub struct Road {
    pub points: Vec<[f64; 2]>,
    pub core: f64,
    pub sigma: f64,
    pub median_m: f64,
    pub rank: f64,
}

#[derive(Clone, Copy)]
pub struct Settings {
    pub x0: f64,
    pub y0: f64,
    pub sq: f64,
    pub t_min: f64,
    pub t_max: f64,
    pub slope_run: f64,
    pub step: f64,
    pub join_reach: f64,
    pub join_max_dz: f64,
    pub join_grade: f64,
    pub join_taper: f64,
    pub join_ease_min: f64,
    pub blend_r: f64,
    pub blend_pow: f64,
    pub blur_m: f64,
}

fn square(x: f64) -> f64 {
    x * x
}

fn bilinear(u: &[f64], nx: usize, gx: f64, gy: f64) -> f64 {
    let ny = u.len() / nx;
    if !(gx >= 0.0 && gy >= 0.0 && gx <= (nx - 1) as f64 && gy <= (ny - 1) as f64) {
        return f64::NAN;
    }
    let i0 = (gx.floor() as usize).min(nx - 1);
    let j0 = (gy.floor() as usize).min(ny - 1);
    let i1 = (i0 + 1).min(nx - 1);
    let j1 = (j0 + 1).min(ny - 1);
    let (fx, fy) = (gx - i0 as f64, gy - j0 as f64);
    let a = u[j0 * nx + i0] * (1.0 - fx) + u[j0 * nx + i1] * fx;
    let b = u[j1 * nx + i0] * (1.0 - fx) + u[j1 * nx + i1] * fx;
    a * (1.0 - fy) + b * fy
}

/// The smoothed profile of one polyline: stations every `step` m of arc from its start (and its end), their heights
/// from the grid (NaN off it), a running median over `median_m`, then a Gaussian of `sigma` (both over the valid
/// stations only). Returns (station arc positions, heights).
fn profile(
    u: &[f64],
    nx: usize,
    road: &Road,
    cum: &[f64],
    settings: Settings,
) -> Result<(Vec<f64>, Vec<f64>), &'static str> {
    let Settings {
        x0, y0, sq, step, ..
    } = settings;
    let (pts, median_m, sigma) = (&road.points, road.median_m, road.sigma);
    let total = *cum.last().unwrap_or(&0.0);
    let n = ((total / step).floor() as usize)
        .checked_add(1)
        .ok_or("l0_flatten: too many stations")?;
    let mut s = Vec::new();
    s.try_reserve_exact(n.saturating_add(1))
        .map_err(|_| "l0_flatten: too many stations")?;
    for k in 0..n {
        s.push(k as f64 * step);
    }
    if total - s[n - 1] > 1e-6 {
        s.push(total);
    }
    let mut z = Vec::with_capacity(s.len());
    let mut seg = 0usize;
    for &sk in &s {
        while seg + 2 < pts.len() && cum[seg + 1] < sk {
            seg += 1;
        }
        let l = (cum[seg + 1] - cum[seg]).max(1e-12);
        let t = ((sk - cum[seg]) / l).clamp(0.0, 1.0);
        let x = pts[seg][0] + t * (pts[seg + 1][0] - pts[seg][0]);
        let y = pts[seg][1] + t * (pts[seg + 1][1] - pts[seg][1]);
        z.push(bilinear(u, nx, (x - x0) / sq, (y - y0) / sq));
    }
    // running median (a deck or a car left in the elevation data: a spike a few samples wide)
    let m = s.len();
    let half_m = (median_m / 2.0).max(0.0);
    let mut med = vec![f64::NAN; m];
    let mut buf: Vec<f64> = Vec::new();
    let (mut lo, mut hi) = (0usize, 0usize);
    for k in 0..m {
        while lo < m && s[lo] < s[k] - half_m - 1e-9 {
            lo += 1;
        }
        while hi < m && s[hi] <= s[k] + half_m + 1e-9 {
            hi += 1;
        }
        buf.clear();
        buf.extend(z[lo..hi].iter().copied().filter(|v| v.is_finite()));
        if buf.is_empty() {
            continue;
        }
        buf.sort_by(|a, b| a.partial_cmp(b).unwrap());
        let c = buf.len();
        med[k] = if c % 2 == 1 {
            buf[c / 2]
        } else {
            0.5 * (buf[c / 2 - 1] + buf[c / 2])
        };
    }
    // a Gaussian-weighted local linear fit over 3 sigma: the plain weighted mean of a road ending on a slope (one-sided
    // window) was pulled up or down the hill by ~0.8 sigma x the grade (a side road 0.7 m off the main road it joins)
    if sigma <= 1e-6 {
        return Ok((s, med));
    }
    let mut out = vec![f64::NAN; m];
    let reach = 3.0 * sigma;
    let inv = 1.0 / (2.0 * sigma * sigma);
    let (mut lo, mut hi) = (0usize, 0usize);
    for k in 0..m {
        while lo < m && s[lo] < s[k] - reach {
            lo += 1;
        }
        while hi < m && s[hi] <= s[k] + reach {
            hi += 1;
        }
        let (mut s0, mut s1, mut s2, mut t0, mut t1) = (0.0, 0.0, 0.0, 0.0, 0.0);
        for q in lo..hi {
            let v = med[q];
            if !v.is_finite() {
                continue;
            }
            let d = s[q] - s[k];
            let w = libm::exp(-d * d * inv);
            s0 += w;
            s1 += w * d;
            s2 += w * d * d;
            t0 += w * v;
            t1 += w * d * v;
        }
        if s0 <= 0.0 {
            continue;
        }
        let det = s0 * s2 - s1 * s1;
        out[k] = if det > 1e-9 * s0 * s0 * step * step {
            let b = (s0 * t1 - s1 * t0) / det;
            (t0 - b * s1) / s0
        } else {
            t0 / s0
        };
    }
    Ok((s, out))
}

fn smoothstep(e: f64) -> f64 {
    let e = e.clamp(0.0, 1.0);
    e * e * (3.0 - 2.0 * e)
}

/// A running box sum of 2h + 1 samples along each row of v (nx x ny), in place (outside the grid: 0).
fn box_rows(v: &mut [f64], nx: usize, ny: usize, h: usize, line: &mut Vec<f64>) {
    let h = h.min(nx);
    for r in 0..ny {
        let row = &mut v[r * nx..(r + 1) * nx];
        if row.iter().all(|&x| x == 0.0) {
            continue;
        }
        line.clear();
        line.extend_from_slice(row);
        let mut acc: f64 = line[..h.min(nx)].iter().sum();
        for c in 0..nx {
            if c + h < nx {
                acc += line[c + h];
            }
            if c > h {
                acc -= line[c - h - 1];
            }
            row[c] = acc;
        }
    }
}

/// Keep each overwritten row only until it leaves the column sum. A
/// full-height window never needs to subtract an outgoing row. Add
/// before subtracting, in the same order as the original full copy.
fn box_cols(v: &mut [f64], nx: usize, ny: usize, h: usize, line: &mut Vec<f64>) {
    let h = h.min(ny);
    let slots = if h + 1 < ny { h + 1 } else { 0 };
    line.resize((slots + 1) * nx, 0.);
    let (acc, past) = line.split_at_mut(nx);
    acc.fill(0.);
    for row in v.chunks_exact(nx).take(h) {
        for (a, &x) in acc.iter_mut().zip(row) {
            *a += x;
        }
    }
    for r in 0..ny {
        if r + h < ny {
            let add = &v[(r + h) * nx..(r + h + 1) * nx];
            for (a, &x) in acc.iter_mut().zip(add) {
                *a += x;
            }
        }
        let row = &mut v[r * nx..(r + 1) * nx];
        if slots != 0 {
            let pos = (r % slots) * nx;
            let outgoing = &mut past[pos..pos + nx];
            if r > h {
                for (a, &x) in acc.iter_mut().zip(outgoing.iter()) {
                    *a -= x;
                }
            }
            if r + slots < ny {
                outgoing.copy_from_slice(row);
            }
        }
        row.copy_from_slice(acc);
    }
}

/// The profile height at arc position s (linear between stations; NaN where both neighbours are).
fn at(st: &[f64], prof: &[f64], s: f64) -> f64 {
    let pos = st.partition_point(|&v| v <= s);
    if pos == 0 {
        return prof[0];
    }
    if pos >= st.len() {
        return prof[st.len() - 1];
    }
    let (s0, s1, h0, h1) = (st[pos - 1], st[pos], prof[pos - 1], prof[pos]);
    if !h0.is_finite() {
        return h1;
    }
    if !h1.is_finite() {
        return h0;
    }
    let f = if s1 > s0 { (s - s0) / (s1 - s0) } else { 0.0 };
    h0 + f * (h1 - h0)
}

/// The point at arc position s of polyline p (cum: its vertices' arc positions).
fn point_at(p: &[[f64; 2]], cum: &[f64], s: f64) -> (f64, f64) {
    let i = cum.partition_point(|&v| v <= s).clamp(1, p.len() - 1) - 1;
    let l = cum[i + 1] - cum[i];
    let t = if l > 1e-12 {
        ((s - cum[i]) / l).clamp(0.0, 1.0)
    } else {
        0.0
    };
    (
        p[i][0] + t * (p[i + 1][0] - p[i][0]),
        p[i][1] + t * (p[i + 1][1] - p[i][1]),
    )
}

/// (distance, arc position of the foot) from (x, y) to polyline p (cum: its vertices' arc positions).
fn nearest(p: &[[f64; 2]], cum: &[f64], x: f64, y: f64) -> (f64, f64) {
    let mut best = (f64::MAX, 0.0);
    for i in 0..p.len() - 1 {
        let (ax, ay, dx, dy) = (
            p[i][0],
            p[i][1],
            p[i + 1][0] - p[i][0],
            p[i + 1][1] - p[i][1],
        );
        let l2 = dx * dx + dy * dy;
        let t = if l2 > 1e-12 {
            (((x - ax) * dx + (y - ay) * dy) / l2).clamp(0.0, 1.0)
        } else {
            0.0
        };
        let d = (square(x - ax - t * dx) + square(y - ay - t * dy)).sqrt();
        if d < best.0 {
            best = (d, cum[i] + t * (cum[i + 1] - cum[i]));
        }
    }
    best
}

// Project expanded road boxes onto 32 bins of each grid axis. Intersect
// two bitsets per endpoint before the exact distance test. Bit positions
// follow live order, including when off-grid roads were skipped, so ties
// are resolved exactly as in the small-layer scan.
struct Junctions {
    origin: [f64; 2],
    scale: [f64; 2],
    words: usize,
    bits: Vec<u64>,
}

impl Junctions {
    const BINS: usize = 32;

    fn bin(&self, axis: usize, value: f64) -> usize {
        // Saturation sends off-grid ends and boxes to their edge bins.
        let pos = ((value - self.origin[axis]) * self.scale[axis]) as usize;
        axis * Self::BINS + pos.min(Self::BINS - 1)
    }

    fn new(
        live: &[usize],
        roads: &[Road],
        boxes: &[[f64; 4]],
        settings: Settings,
        size: [usize; 2],
    ) -> Option<Self> {
        if live.len() <= 128
            || !settings.join_reach.is_finite()
            || !settings.x0.is_finite()
            || !settings.y0.is_finite()
            || !settings.sq.is_finite()
        {
            return None;
        }
        let words = live.len().div_ceil(64);
        let mut index = Self {
            origin: [settings.x0, settings.y0],
            scale: size.map(|n| Self::BINS as f64 / (n as f64 * settings.sq)),
            words,
            bits: vec![0; words * Self::BINS * 2],
        };
        for (i, &j) in live.iter().enumerate() {
            let r = roads[j].core + settings.join_reach;
            let b = boxes[j];
            for axis in 0..2 {
                let lo = index.bin(axis, b[axis] - r);
                let hi = index.bin(axis, b[axis + 2] + r);
                for bin in lo..=hi {
                    index.bits[bin * words + i / 64] |= 1 << (i % 64);
                }
            }
        }
        Some(index)
    }

    fn select<'a>(&self, q: [f64; 2], live: &'a [usize], out: &'a mut Vec<usize>) -> &'a [usize] {
        if !q[0].is_finite() || !q[1].is_finite() {
            return live;
        }
        out.clear();
        let x = self.bin(0, q[0]) * self.words;
        let y = self.bin(1, q[1]) * self.words;
        for i in 0..self.words {
            let mut matches = self.bits[x + i] & self.bits[y + i];
            while matches != 0 {
                out.push(live[i * 64 + matches.trailing_zeros() as usize]);
                matches &= matches - 1;
            }
        }
        out
    }
}

/// Flatten south-first row-major heights in place. The result reports
/// changed samples, maximum absolute change in metres and ends joined.
pub fn flatten(
    u: &mut [f64],
    shape: (usize, usize),
    roads: &[Road],
    settings: Settings,
) -> Result<(usize, f64, usize), &'static str> {
    let Settings {
        x0,
        y0,
        sq,
        t_min,
        t_max,
        slope_run,
        step,
        join_reach,
        join_max_dz,
        join_grade,
        join_taper,
        join_ease_min,
        blend_r,
        blend_pow,
        blur_m,
    } = settings;
    let (ny, nx) = shape;
    if ny.checked_mul(nx) != Some(u.len()) {
        return Err("l0_flatten: invalid grid shape");
    }
    if sq.is_nan() || sq <= 0. || step.is_nan() || step <= 0. {
        return Err("l0_flatten: sq and step must be > 0");
    }
    if roads.is_empty() || u.is_empty() {
        return Ok((0, 0., 0));
    }
    let nk = roads.len();
    // All profiles and targets use the original lattice. The final pass
    // reads and writes each sample once, so no source copy is needed.
    let gx_max = (nx - 1) as f64 * sq + x0;
    let gy_max = (ny - 1) as f64 * sq + y0;
    // the roads that reach the grid, their profiles and vertices' arc positions
    let mut live: Vec<usize> = Vec::new();
    let mut boxes = vec![[0.0f64; 4]; nk];
    let mut cums: Vec<Vec<f64>> = vec![Vec::new(); nk];
    let mut profs: Vec<(Vec<f64>, Vec<f64>)> = vec![(Vec::new(), Vec::new()); nk];
    for k in 0..nk {
        let p = &roads[k].points;
        if p.len() < 2 || roads[k].core.is_nan() || roads[k].core <= 0. {
            continue;
        }
        let reach = roads[k].core + t_max;
        let (mut bx0, mut by0, mut bx1, mut by1) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
        for q in p {
            bx0 = bx0.min(q[0]);
            by0 = by0.min(q[1]);
            bx1 = bx1.max(q[0]);
            by1 = by1.max(q[1]);
        }
        if bx1 + reach < x0 || by1 + reach < y0 || bx0 - reach > gx_max || by0 - reach > gy_max {
            continue;
        }
        boxes[k] = [bx0, by0, bx1, by1];
        let mut cum = vec![0.0f64; p.len()];
        for i in 1..p.len() {
            cum[i] =
                cum[i - 1] + (square(p[i][0] - p[i - 1][0]) + square(p[i][1] - p[i - 1][1])).sqrt();
        }
        cums[k] = cum;
        if roads[k].rank.is_nan() {
            return Err("l0_flatten: invalid road rank");
        }
        profs[k] = profile(u, nx, &roads[k], &cums[k], settings)?;
        live.push(k);
    }
    // junctions: each end of a road in a higher rank's core takes its height (the highest ranks first, so the
    // height taken is that road's final one). Its stations inside that core lie on the other road's flat
    // carriageway (the overlay below lays it there anyway): they take its height; from the first one outside (the
    // junction's edge) the road eases from that height back to its own profile, at join_grade over join_taper m at
    // most. Measured at the edge, not at the end: a steep side road's first metres flattened by the main road's
    // core and its own grade beyond made a 20 % ramp at the core's edge (Genoa, 2026-11-11).
    if live.is_empty() {
        return Ok((0, 0., 0));
    }
    let mut by_rank = live.clone();
    by_rank.sort_by(|&a, &b| {
        roads[b]
            .rank
            .partial_cmp(&roads[a].rank)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.cmp(&b))
    });
    let index = Junctions::new(&live, roads, &boxes, settings, [nx, ny]);
    let mut nearby = Vec::new();
    let mut joined = 0usize;
    for &k in &by_rank {
        let total = *cums[k].last().unwrap();
        if total <= 1e-6 {
            continue;
        }
        for end in 0..2 {
            let q = if end == 0 {
                roads[k].points[0]
            } else {
                roads[k].points[roads[k].points.len() - 1]
            };
            let mut best: Option<(f64, f64, usize, f64)> = None; // (rank, distance, road, its height there)
            let candidates = match &index {
                Some(ix) => ix.select(q, &live, &mut nearby),
                None => &live,
            };
            for &j in candidates {
                if j == k || roads[j].rank < roads[k].rank {
                    continue;
                }
                let r = roads[j].core + join_reach;
                let b = boxes[j];
                if q[0] < b[0] - r || q[0] > b[2] + r || q[1] < b[1] - r || q[1] > b[3] + r {
                    continue;
                }
                let (d, s) = nearest(&roads[j].points, &cums[j], q[0], q[1]);
                if d > r {
                    continue;
                }
                // (an equal rank only where this road ends on its side: not where the two meet end to end, one
                // street going on as the next or the arms of a crossing, whose ends share their height already)
                let tj = *cums[j].last().unwrap();
                if roads[j].rank == roads[k].rank && (s < r || s > tj - r) {
                    continue;
                }
                let h = at(&profs[j].0, &profs[j].1, s);
                if !h.is_finite() {
                    continue;
                }
                if best.is_none_or(|(br, bd, _, _)| {
                    roads[j].rank > br || (roads[j].rank == br && d < bd)
                }) {
                    best = Some((roads[j].rank, d, j, h));
                }
            }
            let Some((_, _, j, h_end)) = best else {
                continue;
            };
            // (another level where they meet: an end under a road, a driveway's ramp, bad data; measured at the
            // end itself, where they meet: at the core's edge a steep side road is already its grade x the core
            // above the main road, 1.6 m up an 18 % street in Pittsburgh)
            let own_end = at(&profs[k].0, &profs[k].1, if end == 0 { 0.0 } else { total });
            if !own_end.is_finite() || (h_end - own_end).abs() > join_max_dz {
                continue;
            }
            let (stj, prj) = &profs[j];
            let st = &profs[k].0;
            let n = st.len();
            let cap = 3.0 * roads[j].core + join_reach; // (still inside past this: beside it, not joining it)
            let mut inside: Vec<(usize, f64)> = Vec::new();
            let mut edge: Option<(f64, f64, f64)> = None; // (arc from this end, the other's height there, own)
            for m in 0..n {
                let i = if end == 0 { m } else { n - 1 - m };
                let from_end = if end == 0 { st[i] } else { total - st[i] };
                if from_end > cap {
                    break;
                }
                let (x, y) = point_at(&roads[k].points, &cums[k], st[i]);
                let (d, sj) = nearest(&roads[j].points, &cums[j], x, y);
                let hj = at(stj, prj, sj);
                if !hj.is_finite() {
                    break;
                }
                if d <= roads[j].core {
                    inside.push((i, hj));
                    continue;
                }
                let own = profs[k].1[i];
                if own.is_finite() {
                    edge = Some((from_end, hj, own));
                }
                break;
            }
            let Some((fe, he, own_e)) = edge else {
                continue;
            };
            let dz = he - own_e;
            // past the edge the other road's flat carriageway carried on level, eased into this road's own
            // profile (its grade too, not only its height); the other road's grade along this one taken from the
            // stations inside overshot where the nearest point on it jumped between its vertices
            let (st, prof) = &mut profs[k];
            for &(i, hj) in &inside {
                prof[i] = hj;
            }
            if join_taper.is_nan() || step > join_taper {
                return Err("l0_flatten: invalid junction taper");
            }
            let len = (dz.abs() / join_grade.max(1e-3))
                .max(join_ease_min)
                .clamp(step, join_taper)
                .min(((total - fe) * 0.5).max(step));
            for i in 0..n {
                let from_end = if end == 0 { st[i] } else { total - st[i] };
                if from_end < fe || !prof[i].is_finite() {
                    continue;
                }
                let t = (from_end - fe) / len;
                if t >= 1.0 {
                    continue;
                }
                prof[i] += (he - prof[i]) * (1.0 - smoothstep(t));
            }
            joined += 1;
        }
    }
    drop((index, nearby, by_rank));
    // the corridors raster, the roads by rank, lowest first: each rank's roads blended among themselves (weights
    // a^2), then laid over what the lower ranks made by their ease a
    let mut order = live;
    order.sort_by(|&a, &b| {
        roads[a]
            .rank
            .partial_cmp(&roads[b].rank)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.cmp(&b))
    });
    // A sample only depends on its own accumulators until the final
    // blur. Preserve source order within each rank, but recycle the
    // three working planes after each band instead of after a full grid.
    const ROWS: usize = 128;
    let band_size = nx * ny.min(ROWS);
    let mut sw = vec![0.0f64; band_size];
    let mut swh = vec![0.0f64; band_size];
    let mut amax = vec![0.0f32; band_size];
    let mut tgt = vec![0.0f64; nx * ny]; // the target height so far
    let mut alpha = vec![0.0f32; nx * ny]; // how much of it the ground takes (0: untouched)
    let mut touched: Vec<usize> = Vec::new();
    for bottom in (0..ny).step_by(ROWS) {
        let top = (bottom + ROWS).min(ny) - 1;
        let offset = bottom * nx;
        let mut g = 0usize;
        while g < order.len() {
            let mut g_end = g + 1;
            while g_end < order.len() && roads[order[g_end]].rank == roads[order[g]].rank {
                g_end += 1;
            }
            touched.clear();
            for &k in &order[g..g_end] {
                let p = &roads[k].points;
                let reach = roads[k].core + t_max;
                let b = boxes[k];
                if ((b[3] + reach - y0) / sq).ceil() < bottom as f64
                    || ((b[1] - reach - y0) / sq).floor() > top as f64
                {
                    continue;
                }
                let (st, prof) = (&profs[k].0, &profs[k].1);
                let cum = &cums[k];
                for i in 0..p.len() - 1 {
                    let (ax, ay, bx, by) = (p[i][0], p[i][1], p[i + 1][0], p[i + 1][1]);
                    let (dx, dy) = (bx - ax, by - ay);
                    let l2 = dx * dx + dy * dy;
                    let (sa, l) = (cum[i], cum[i + 1] - cum[i]);
                    let cmin = (((ax.min(bx) - reach - x0) / sq).floor() as i64).max(0);
                    let cmax = (((ax.max(bx) + reach - x0) / sq).ceil() as i64).min(nx as i64 - 1);
                    let rmin = (((ay.min(by) - reach - y0) / sq).floor() as i64).max(bottom as i64);
                    let rmax = (((ay.max(by) + reach - y0) / sq).ceil() as i64).min(top as i64);
                    if cmin > cmax || rmin > rmax {
                        continue;
                    }
                    for r in rmin..=rmax {
                        let py_ = y0 + r as f64 * sq;
                        for c in cmin..=cmax {
                            let px = x0 + c as f64 * sq;
                            let (qx, qy) = (px - ax, py_ - ay);
                            let t = if l2 > 1e-12 {
                                ((qx * dx + qy * dy) / l2).clamp(0.0, 1.0)
                            } else {
                                0.0
                            };
                            let (ex, ey) = (qx - t * dx, qy - t * dy);
                            let d2 = ex * ex + ey * ey;
                            if d2 > reach * reach {
                                continue;
                            }
                            let d = d2.sqrt();
                            let h = at(st, prof, sa + t * l); // the profile at the foot of the perpendicular
                            if !h.is_finite() {
                                continue;
                            }
                            let idx = r as usize * nx + c as usize;
                            let z0 = u[idx];
                            let a = if d <= roads[k].core {
                                1.0
                            } else {
                                if t_min.is_nan() || t_max.is_nan() || t_min > t_max {
                                    return Err("l0_flatten: invalid transition bounds");
                                }
                                let tw = (slope_run * (h - z0).abs()).clamp(t_min, t_max);
                                let e = (d - roads[k].core) / tw;
                                if e >= 1.0 {
                                    continue;
                                }
                                1.0 - smoothstep(e)
                            };
                            let idx = idx - offset;
                            if sw[idx] == 0.0 {
                                touched.push(idx);
                            }
                            let w = (a * a / (1.0 + libm::pow(d / blend_r, blend_pow))).max(1e-12);
                            sw[idx] += w;
                            swh[idx] += w * h;
                            if a as f32 > amax[idx] {
                                amax[idx] = a as f32;
                            }
                        }
                    }
                }
            }
            for &local in &touched {
                let idx = offset + local;
                let h = swh[local] / sw[local];
                let a = amax[local];
                if alpha[idx] <= 0.0 {
                    tgt[idx] = h;
                    alpha[idx] = a;
                } else {
                    tgt[idx] += a as f64 * (h - tgt[idx]);
                    if a > alpha[idx] {
                        alpha[idx] = a;
                    }
                }
                sw[local] = 0.0;
                swh[local] = 0.0;
                amax[local] = 0.0;
            }
            g = g_end;
        }
    }
    drop((swh, amax, touched, order, boxes, profs, cums));
    // the target and its share rounded over blur_m (a Gaussian, normalised by the share): the rank overlays and
    // junction edges left kinks in the carriageways (a grade change in a metre), now a curve over a few metres;
    // a flat cross-section stays flat and the ground's own bumps do not come back (only the target is blurred)
    if blur_m > 0.0 {
        // three box passes of 2h + 1 samples a way (~ a Gaussian of blur_m, O(1) a sample whatever its width)
        let h = (((4.0 * square(blur_m / sq) + 1.0).sqrt() - 1.0) / 2.0)
            .round()
            .max(1.0) as usize;
        // Blur the weights first so the original target is only needed
        // at samples whose normalizer is too small to divide by. Reuse
        // the target plane for the numerator. Never blur the input DEM.
        let mut line = Vec::new();
        let mut blur = |values: &mut [f64]| {
            for _ in 0..3 {
                box_rows(values, nx, ny, h, &mut line);
                box_cols(values, nx, ny, h, &mut line);
            }
        };
        sw.resize(nx * ny, 0.);
        for (weight, &share) in sw.iter_mut().zip(&alpha) {
            *weight = f64::from(share);
        }
        blur(&mut sw);
        let mut original = Vec::new();
        for idx in 0..nx * ny {
            if alpha[idx] > 0. {
                if sw[idx] <= 1e-12 {
                    original.push(tgt[idx]);
                }
                tgt[idx] *= f64::from(alpha[idx]);
            } else {
                tgt[idx] = 0.;
            }
        }
        blur(&mut tgt);
        let mut saved = original.into_iter();
        for idx in 0..nx * ny {
            if alpha[idx] > 0. {
                if sw[idx] <= 1e-12 {
                    tgt[idx] = saved.next().unwrap();
                } else {
                    tgt[idx] /= sw[idx];
                }
            }
        }
    }
    let mut n = 0usize;
    let mut dmax = 0.0f64;
    for r in 0..ny {
        for c in 0..nx {
            let idx = r * nx + c;
            if alpha[idx] <= 0.0 {
                continue;
            }
            let z0 = u[idx];
            let dz = alpha[idx] as f64 * (tgt[idx] - z0);
            if dz != 0.0 {
                u[idx] = z0 + dz;
                n += 1;
                dmax = dmax.max(dz.abs());
            }
        }
    }
    Ok((n, dmax, joined))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn settings((ny, nx): (usize, usize), sq: f64, blur_m: f64) -> Settings {
        Settings {
            x0: -((nx / 2) as f64) * sq,
            y0: -((ny / 2) as f64) * sq,
            sq,
            t_min: 5.,
            t_max: 12.,
            slope_run: 2.,
            step: 2.,
            join_reach: 3.,
            join_max_dz: 1.5,
            join_grade: 0.04,
            join_taper: 40.,
            join_ease_min: 30.,
            blend_r: 4.,
            blend_pow: 2.,
            blur_m,
        }
    }

    fn roads() -> [Road; 3] {
        [
            Road {
                points: vec![[-90., 0.], [-8., 0.], [0., 0.], [14., 2.], [130., 0.]],
                core: 4.,
                sigma: 9.,
                median_m: 5.,
                rank: 7.,
            },
            Road {
                points: vec![[0., 0.], [0., 90.]],
                core: 3.,
                sigma: 4.,
                median_m: 7.,
                rank: 3.,
            },
            Road {
                points: vec![[8., -90.], [6.5, -2.5], [8., 87.]],
                core: 3.,
                sigma: 12.,
                median_m: 9.,
                rank: 3.,
            },
        ]
    }

    fn grid((ny, nx): (usize, usize)) -> Vec<f64> {
        (0..ny * nx)
            .map(|i| ((3 * (i % nx) + 7 * (i / nx) + (i * 137 + 3) % 31) as f64 - 11.) / 128.)
            .collect()
    }

    #[test]
    fn indexed_junctions_preserve_order_and_inclusive_edges() {
        let s = settings((87, 128), 1., 0.);
        let mut boxes = Vec::new();
        let mut roads = Vec::new();
        let mut live = Vec::new();
        for j in 0..341 {
            let x = (j % 27) as f64 * 8. - 100.;
            let y = ((17 * j) % 153) as f64 - 80.;
            boxes.push([x, y, x + 23., y + 11.]);
            roads.push(Road {
                points: vec![],
                core: 5.,
                sigma: 4.,
                median_m: 0.,
                rank: 1.,
            });
            if j % 4 != 0 {
                live.push(j);
            }
        }
        assert!(Junctions::new(&live[..128], &roads, &boxes, s, [128, 87]).is_none());
        let ix = Junctions::new(&live, &roads, &boxes, s, [128, 87]).unwrap();
        let mut out = Vec::new();
        for &[x, y, u, v] in &boxes {
            for q in [[x - 8., y - 8.], [u + 8., v + 8.], [x, y], [u, v]] {
                let inside = |&&j: &&usize| {
                    let b = boxes[j];
                    q[0] >= b[0] - 8. && q[0] <= b[2] + 8. && q[1] >= b[1] - 8. && q[1] <= b[3] + 8.
                };
                let got = ix.select(q, &live, &mut out);
                assert!(got.iter().filter(inside).eq(live.iter().filter(inside)));
            }
        }
    }

    #[test]
    fn development_corridors_and_output_bits() {
        // The original earthfast.l0_flatten on the same synthetic slope.
        // Compare change count, largest change, joins and all output bits.
        for (shape, sq, blur, peers, count, delta, checksum) in [
            (
                (79, 96),
                1.,
                3.,
                false,
                2855,
                0x3fe1702a98f99a48,
                0xa7b912321b898305,
            ),
            (
                (79, 96),
                1.,
                0.,
                false,
                2855,
                0x3fe65834e331c1dc,
                0xc3f8f461a77cdd9f,
            ),
            (
                (63, 111),
                2.,
                5.,
                true,
                1452,
                0x3fd401659b9ef509,
                0xd8b0209e55af6e48,
            ),
            (
                (8, 11),
                2.,
                21.,
                false,
                88,
                0x3fd49ea491d7ffc1,
                0xe372f4de25b5bd49,
            ),
            (
                (1, 17),
                1.,
                1.,
                false,
                17,
                0x3fc84f93e8ec5c0e,
                0x16b649222e0586d0,
            ),
        ] {
            let mut opts = settings(shape, sq, blur);
            let mut roads = roads();
            if peers {
                roads[0].sigma = 0.;
                roads[1].rank = 7.;
                roads[2].rank = 7.;
                opts.blend_pow = 1.5;
            }
            let mut u = grid(shape);
            let (n, d, joined) = flatten(&mut u, shape, &roads, opts).unwrap();
            assert_eq!((n, d.to_bits(), joined), (count, delta, 1));
            assert_eq!(
                u.iter()
                    .fold(0_u64, |s, h| s.wrapping_mul(37).wrapping_add(h.to_bits())),
                checksum
            );
        }
    }

    #[test]
    fn column_sums_match_full_copy_and_bound_scratch() {
        let (ny, nx) = (101, 31);
        let before: Vec<_> = (0..ny * nx)
            .map(|k| ((k * 123 % 171) as f64 - 65.) / 159.)
            .collect();
        for h in [0, 1, 3, 51, 99, 100, 101, 120] {
            let mut out = before.clone();
            let mut scratch = vec![f64::NAN; nx];
            box_cols(&mut out, nx, ny, h, &mut scratch);
            assert!(scratch.len() <= (h + 2) * nx);
            for col in 0..nx {
                let mut acc = 0.;
                for r in 0..h.min(ny) {
                    acc += before[r * nx + col];
                }
                for r in 0..ny {
                    if r + h < ny {
                        acc += before[(r + h) * nx + col];
                    }
                    if r > h {
                        acc -= before[(r - h - 1) * nx + col];
                    }
                    assert_eq!(out[r * nx + col].to_bits(), acc.to_bits());
                }
            }
        }
    }

    #[test]
    fn untouched_cells_and_bad_rank() {
        let shape = (160, 160);
        let mut opts = settings(shape, 1., 3.);
        let mut u = grid(shape);
        let before = u.clone();
        let mut roads = roads();
        opts.y0 = 900.;
        assert_eq!(flatten(&mut u, shape, &roads, opts), Ok((0, 0., 0)));
        assert_eq!(u, before);
        opts.y0 = -80.;
        roads[0].rank = f64::NAN;
        assert!(flatten(&mut u, shape, &roads, opts).is_err());
        assert_eq!(u, before);
        flatten(&mut u, shape, &roads[1..], opts).unwrap();
        for (a, b) in u.chunks(shape.1).zip(before.chunks(shape.1)) {
            assert_eq!(&a[..50], &b[..50]);
            assert_eq!(&a[110..], &b[110..]);
        }
    }
}
