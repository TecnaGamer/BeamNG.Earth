//! Where the roads' lines cross, join and run beside each other, for the rules of the level ranges (core.rs) and their
//! other users. Pure: the numbers of the numpy code they replaced, bit for bit. The native server compiles this same file
//! (world-server's terrain/roads/decks.rs).
use crate::dm::Dm;

/// numpy's interp for one x over increasing xp (binary search for the last xp[j] <= x; x at xp[j] exactly: fp[j]; the
/// slope form, tried from the other end when it is NaN; below xp[0]: fp[0], above or at the last: fp[last]).
pub fn np_interp(x: f64, xp: &[f64], fp: &[f64]) -> f64 {
    let n = xp.len();
    if n == 0 {
        return f64::NAN;
    }
    if x.is_nan() {
        return x;
    }
    if !(x >= xp[0]) {
        return fp[0];
    }
    if !(x < xp[n - 1]) {
        return fp[n - 1];
    }
    // (the last j with xp[j] <= x, x < xp[n - 1]: j < n - 1)
    let (mut lo, mut hi) = (0usize, n - 1);
    while hi - lo > 1 {
        let mid = (lo + hi) / 2;
        if xp[mid] <= x {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    let j = lo;
    if x == xp[j] {
        return fp[j];
    }
    let slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j]);
    let mut r = slope * (x - xp[j]) + fp[j];
    if r.is_nan() {
        r = slope * (x - xp[j + 1]) + fp[j + 1];
        if r.is_nan() && fp[j] == fp[j + 1] {
            r = fp[j];
        }
    }
    r
}

/// (line index, arc m along ma, sin of the angle) where each of the polylines ga (gs (L + 1,): where each begins,
/// the last: its length) crosses polyline ma; per line, per segment of ma, per segment of the line in order:
/// numpy's float64 arithmetic of the Python it replaced (roads._bridge_reach's crossings, 2026-10-25;
/// levelrules.rs).
pub fn seg_hits_core(ma: &[[f64; 2]], ga: &[[f64; 2]], gs: &[usize]) -> Vec<(usize, f64, f64)> {
    let nm = ma.len();
    let ng = gs.len().saturating_sub(1);
    let mut out = Vec::new();
    if nm < 2 { return out; }
    let mut sm = vec![0.0f64; nm];
    for k in 1..nm {
        sm[k] = sm[k - 1] + (ma[k][0] - ma[k - 1][0]).dhypot(ma[k][1] - ma[k - 1][1]);
    }
    let (mut mx0, mut my0, mut mx1, mut my1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for k in 0..nm {
        mx0 = mx0.min(ma[k][0]); mx1 = mx1.max(ma[k][0]);
        my0 = my0.min(ma[k][1]); my1 = my1.max(ma[k][1]);
    }
    for g in 0..ng {
        let (j0, j1) = (gs[g], gs[g + 1]);
        if j1 < j0 + 2 { continue; }
        let (mut gx0, mut gy0, mut gx1, mut gy1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for k in j0..j1 {
            gx0 = gx0.min(ga[k][0]); gx1 = gx1.max(ga[k][0]);
            gy0 = gy0.min(ga[k][1]); gy1 = gy1.max(ga[k][1]);
        }
        if gx1 < mx0 || gx0 > mx1 || gy1 < my0 || gy0 > my1 { continue; }
        for k in 0..nm - 1 {
            let (px, py_) = (ma[k][0], ma[k][1]);
            let (rx, ry) = (ma[k + 1][0] - px, ma[k + 1][1] - py_);
            for n in j0..j1 - 1 {
                let (cx, cy) = (ga[n][0], ga[n][1]);
                let (sx, sy) = (ga[n + 1][0] - cx, ga[n + 1][1] - cy);
                let den = rx * sy - ry * sx;
                if !(den.abs() > 1e-12) { continue; }
                let (wx, wy) = (cx - px, cy - py_);
                let t = (wx * sy - wy * sx) / den;
                let u = (wx * ry - wy * rx) / den;
                if t >= 0.0 && t <= 1.0 && u >= 0.0 && u <= 1.0 {
                    let sin = den.abs() / (rx.dhypot(ry) * sx.dhypot(sy)).max(1e-12);
                    out.push((g, sm[k] + t * (sm[k + 1] - sm[k]), sin));
                }
            }
        }
    }
    out
}

/// Which points p lie within (tx, ty) of a target t along both axes (a box test, through a grid of the targets):
/// roads._skew_decks' pre-check of the features' ends against the bridges' ends (lon / lat; levelrules.rs).
pub fn ends_near_core(p: &[[f64; 2]], t: &[[f64; 2]], tx: f64, ty: f64) -> Vec<bool> {
    let n = p.len();
    if t.is_empty() || !(tx > 0.0 && ty > 0.0) { return vec![false; n]; }
    let mut map: std::collections::HashMap<(i64, i64), Vec<usize>> = Default::default();
    for (j, q) in t.iter().enumerate() {
        let (x, y) = (q[0], q[1]);
        if !(x.is_finite() && y.is_finite()) { continue; }
        map.entry(((x / tx).floor() as i64, (y / ty).floor() as i64)).or_default().push(j);
    }
    (0..n).map(|i| {
        let (x, y) = (p[i][0], p[i][1]);
        if !(x.is_finite() && y.is_finite()) { return false; }
        let (kx, ky) = ((x / tx).floor() as i64, (y / ty).floor() as i64);
        for gx in kx - 1..=kx + 1 {
            for gy in ky - 1..=ky + 1 {
                if let Some(v) = map.get(&(gx, gy)) {
                    if v.iter().any(|&j| (t[j][0] - x).abs() <= tx && (t[j][1] - y).abs() <= ty) { return true; }
                }
            }
        }
        false
    }).collect()
}

/// The ground gaps of one road between decks made deck (roads.level_ranges: a few metres of a viaduct the map leaves
/// untagged between two bridges are drawn on the ground, each deck eased down to them and up again). line (k, 2): the
/// road's line in m; bridges (r, 2): its bridge ranges, m along it (ascending, apart); end_deck[0 / 1]: a deck goes on
/// from its start / end (another road's bridge ends there and nothing else meets it); others (m, 2): the ends of the
/// other roads near it (junctions). A ground piece shorter than gap_m with a deck on both sides (a bridge range of its
/// own, or end_deck at a road end) becomes bridge unless another road's end lies within junction_m of it (a junction
/// at grade between two bridges: kept on the ground). Pure. (r', 2): the bridge ranges after, in m, ascending.
pub fn fill_gaps(line: &[[f64; 2]], bridges: &[[f64; 2]], end_deck: [bool; 2], others: &[[f64; 2]], gap_m: f64,
                 junction_m: f64) -> Vec<[f64; 2]> {
    let n = line.len();
    let mut s = vec![0.0f64; n];
    for v in 1..n {
        s[v] = s[v - 1] + (line[v][0] - line[v - 1][0]).dhypot(line[v][1] - line[v - 1][1]);
    }
    let total = if n > 0 { s[n - 1] } else { 0.0 };
    if n < 2 || total <= 0.0 {
        return bridges.to_vec();
    }
    // the distance from point p to the line between arcs a and b
    let near = |p: [f64; 2], a: f64, b: f64| -> f64 {
        let mut best = f64::INFINITY;
        let at = |t: f64| -> [f64; 2] {
            let v = s.partition_point(|&x| x < t).clamp(1, n - 1);
            let seg = (s[v] - s[v - 1]).max(1e-12);
            let u = ((t - s[v - 1]) / seg).clamp(0.0, 1.0);
            [line[v - 1][0] + u * (line[v][0] - line[v - 1][0]), line[v - 1][1] + u * (line[v][1] - line[v - 1][1])]
        };
        let mut pts = vec![at(a)];
        for v in 0..n {
            if s[v] > a && s[v] < b {
                pts.push(line[v]);
            }
        }
        pts.push(at(b));
        for w in pts.windows(2) {
            let (px, py) = (w[0][0], w[0][1]);
            let (abx, aby) = (w[1][0] - px, w[1][1] - py);
            let l2 = (abx * abx + aby * aby).max(1e-12);
            let t = (((p[0] - px) * abx + (p[1] - py) * aby) / l2).clamp(0.0, 1.0);
            best = best.min((p[0] - (px + t * abx)).dhypot(p[1] - (py + t * aby)));
        }
        best
    };
    // the ground pieces (a, b, deck before, deck after)
    let mut pieces: Vec<(f64, f64, bool, bool)> = Vec::new();
    let mut at = 0.0;
    let mut deck_before = end_deck[0];
    for r in bridges {
        if r[0] > at {
            pieces.push((at, r[0], deck_before, true));
        }
        at = at.max(r[1]);
        deck_before = true;
    }
    if total > at {
        pieces.push((at, total, deck_before, end_deck[1]));
    }
    let mut out: Vec<[f64; 2]> = bridges.to_vec();
    for (a, b, d0, d1) in pieces {
        if !(d0 && d1) || b - a >= gap_m {
            continue;
        }
        // (a junction at either end of the road was ruled out by end_deck; inside it, any road ending on the piece)
        let (ia, ib) = (if a <= 0.0 { junction_m } else { 0.0 }, if b >= total { junction_m } else { 0.0 });
        let lo = a + ia;
        let hi = (b - ib).max(lo);
        if others.iter().any(|&p| near(p, lo, hi) < junction_m) {
            continue;
        }
        out.push([a, b]);
    }
    out.sort_by(|x, y| x[0].partial_cmp(&y[0]).unwrap_or(std::cmp::Ordering::Equal));
    let mut merged: Vec<[f64; 2]> = Vec::new();
    for r in out {
        if let Some(last) = merged.last_mut() {
            if r[0] <= last[1] + 1e-9 {
                last[1] = last[1].max(r[1]);
                continue;
            }
        }
        merged.push(r);
    }
    merged
}

/// roads._deck_gaps' look round feature i of a layer, in lon / lat (2026-11-08: a numpy pass over the whole layer per
/// road near a bridge, ~3/4 of _deck_gaps on a Midtown tile; levelrules.rs calls it since the rules moved there). ring (k, 2): i's line; ends (n, 4): each feature's
/// first ring's ends (first_ring_ends); boxes (n, 4): their lon / lat boxes (lon0, lat0, lon1, lat1); spec (n,): 1 for
/// a road with a spec; kx, ky: m per degree. Returns (hits (4,): for ring's first and its last point the (feature,
/// end 0 / 1) of the one other feature's end within join_m m of it, -1 / -1 for none or for more than one; others
/// (m, 2): the ends of the other roads with a spec whose boxes come within pad_m m of ring's box (by feature, then
/// end), in m from ring's first point). numpy's numbers: np.hypot's distance, np.min / np.max's box.
#[allow(clippy::too_many_arguments)]
pub fn deck_gaps_round(ring: &[[f64; 2]], ends: &[[f64; 4]], boxes: &[[f64; 4]], spec: &[u8], i: i64, kx: f64,
                              ky: f64, join_m: f64, pad_m: f64) -> ([i64; 4], Vec<[f64; 2]>) {
    let n = ends.len();
    let k = ring.len();
    let mut hits = [-1i64; 4];
    if k == 0 {
        return (hits, Vec::new());
    }
    for (e, p) in [ring[0], ring[k - 1]].iter().enumerate() {
        let mut found: Option<(usize, usize)> = None;
        let mut count = 0;
        'all: for j in 0..n {
            if j as i64 == i {
                continue;
            }
            for end in 0..2 {
                let a = (ends[j][2 * end] - p[0]) * kx;
                let b = (ends[j][2 * end + 1] - p[1]) * ky;
                // (np.hypot's d < join_m; hypot is never under the larger of |a| and |b|: a cheap test first)
                if a.abs() >= join_m || b.abs() >= join_m {
                    continue;
                }
                if a.dhypot(b) < join_m {
                    count += 1;
                    found = Some((j, end));
                    if count > 1 {
                        break 'all;
                    }
                }
            }
        }
        if count == 1 {
            let (j, end) = found.expect("hit");
            hits[2 * e] = j as i64;
            hits[2 * e + 1] = end as i64;
        }
    }
    // ring's box (np.min / np.max: NaN if any is) grown by pad_m
    let (mut lo, mut hi) = (ring[0], ring[0]);
    for v in ring.iter().skip(1) {
        for c in 0..2 {
            let x = v[c];
            lo[c] = if lo[c].is_nan() || x.is_nan() { f64::NAN } else if x < lo[c] { x } else { lo[c] };
            hi[c] = if hi[c].is_nan() || x.is_nan() { f64::NAN } else if x > hi[c] { x } else { hi[c] };
        }
    }
    let pad = [pad_m / kx, pad_m / ky];
    let (lo, hi) = ([lo[0] - pad[0], lo[1] - pad[1]], [hi[0] + pad[0], hi[1] + pad[1]]);
    let (r0x, r0y) = (ring[0][0], ring[0][1]);
    let mut others: Vec<[f64; 2]> = Vec::new();
    for j in 0..n {
        if !(boxes[j][0] <= hi[0] && boxes[j][2] >= lo[0] && boxes[j][1] <= hi[1] && boxes[j][3] >= lo[1]) {
            continue;
        }
        if j as i64 == i || spec[j] == 0 {
            continue;
        }
        for end in 0..2 {
            let (x, y) = (ends[j][2 * end], ends[j][2 * end + 1]);
            if x.is_finite() && y.is_finite() {
                others.push([(x - r0x) * kx, (y - r0y) * ky]);
            }
        }
    }
    (hits, others)
}

/// Points of a line looked at together (hits), and m two boxes may lie apart and still be tested.
const HITS_RUN: usize = 32;
const HITS_PAD_M: f64 = 1.0;

/// (least x, least y, greatest x, greatest y) of a line.
pub fn bounds(l: &[[f64; 2]]) -> [f64; 4] {
    l.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                  |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])
}

/// Arc positions along polyline a (with arc lengths sa) where it crosses polyline b, and the sine of the angle there.
pub fn hits(a: &[[f64; 2]], sa: &[f64], b: &[[f64; 2]]) -> Vec<(f64, f64)> {
    let mut out = Vec::new();
    // (the tunnel's line in runs: one whose box is clear of the road's has no crossing. A 24 km tunnel's 6,000 points
    // against every road round it were half a second)
    let bb = bounds(b);
    for i in (0..a.len().saturating_sub(1)).step_by(HITS_RUN).filter(|&i| {
        let ab = bounds(&a[i..=(i + HITS_RUN).min(a.len() - 1)]);
        ab[0] <= bb[2] + HITS_PAD_M && ab[2] >= bb[0] - HITS_PAD_M && ab[1] <= bb[3] + HITS_PAD_M && ab[3] >= bb[1] - HITS_PAD_M
    }).flat_map(|i| i..(i + HITS_RUN).min(a.len() - 1)) {
        let (p, r) = (a[i], [a[i + 1][0] - a[i][0], a[i + 1][1] - a[i][1]]);
        let rl = (r[0] * r[0] + r[1] * r[1]).sqrt().max(1e-12);
        for j in 0..b.len().saturating_sub(1) {
            let (q, t) = (b[j], [b[j + 1][0] - b[j][0], b[j + 1][1] - b[j][1]]);
            let den = r[0] * t[1] - r[1] * t[0];
            if den.abs() < 1e-12 {
                continue;
            }
            let u = ((q[0] - p[0]) * t[1] - (q[1] - p[1]) * t[0]) / den;
            let v = ((q[0] - p[0]) * r[1] - (q[1] - p[1]) * r[0]) / den;
            if (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v) {
                let tl = (t[0] * t[0] + t[1] * t[1]).sqrt().max(1e-12);
                let sin = (den / (rl * tl)).abs();
                out.push((sa[i] + u * (sa[i + 1] - sa[i]), sin));
            }
        }
    }
    out
}

/// m: a tunnel's last piece at least this long keeps its portal beside a road's carriageway (tunnel_reach_core)
const KEEP_PIECE_M: f64 = 30.0;

/// How far along a tunnel (half width tube) a road of half width half reaches either side of where their centre lines
/// cross at an angle of sine sin (at least min_sin).
pub fn askew_reach(half: f64, tube: f64, sin: f64, min_sin: f64) -> f64 {
    let sin = sin.clamp(min_sin, 1.0);
    (half + tube * (1.0 - sin * sin).sqrt()) / sin
}

/// roads.level_ranges: a road's tunnel ranges (lo, hi m along its line a, arc lengths s) grown at their portals over
/// the ground roads crossing the road there (lines p[st[k]..st[k + 1]], half widths hw[k]; a crossing within prm[4] m
/// of the other line's end is a junction, left out): a crossing whose carriageway and prm[0] m past it (along the
/// road: / max(sin, prm[1])) reaches over a portal, within prm[2] m outside it, moves that portal past it, prm[3] m at
/// most, never past the line's ends. OSM often ends an underpass's tunnel inside the carriageway over it: the
/// portal's approach cut ran through the A-7's lanes near Malaga, a 2.7 m dip (GitHub #450). tube: the road's own half width
/// (askew_reach). on: each range's ends that are no portal, for the road goes on in another tunnel there: they stay,
/// whatever runs over them. Pure (levelrules.rs).
#[allow(clippy::too_many_arguments)]
pub fn tunnel_reach_core(a: &[[f64; 2]], s: &[f64], ranges: &[[f64; 2]], p: &[[f64; 2]], st: &[usize],
                                hw: &[f64], prm: &[f64], tube: f64, on: &[[bool; 2]]) -> Vec<[f64; 2]> {
    let (clear, min_sin, reach, grow, end_m) = (prm[0], prm[1], prm[2], prm[3], prm[4]);
    let (shrink, min_len) = (prm[5], prm[6]);
    let total = s.last().copied().unwrap_or(0.0);
    let mut crossings = Vec::new();         // (arc on the road, half reach along it)
    for r in 0..hw.len() {
        let (b0, b1) = (st[r], st[r + 1].min(p.len()));
        if b1 < b0 + 2 {
            continue;
        }
        let (e0, e1) = (p[b0], p[b1 - 1]);
        for (sc, sin) in hits(&a, &s, &p[b0..b1]) {
            // (the crossing point, to tell a junction: the other line ends there)
            let at = point_at(&a, &s, sc);
            let d = |e: [f64; 2]| ((e[0] - at[0]).sq() + (e[1] - at[1]).sq()).sqrt();
            if d(e0) < end_m || d(e1) < end_m {
                continue;
            }
            crossings.push((sc, askew_reach(hw[r] + clear, tube, sin, min_sin)));
        }
    }
    let mut out = vec![[0.0f64; 2]; ranges.len()];
    for r in 0..ranges.len() {
        let (lo0, hi0) = (ranges[r][0], ranges[r][1]);
        let (mut lo, mut hi) = (lo0, hi0);
        for &(sc, ext) in &crossings {
            if sc >= lo0 - reach && sc - ext < lo0 {
                lo = lo.min(sc - ext);
            }
            if sc <= hi0 + reach && sc + ext > hi0 {
                hi = hi.max(sc + ext);
            }
        }
        let (mut lo, mut hi) = (lo.max(lo0 - grow).max(0.0), hi.min(hi0 + grow).min(total));
        // a portal inside the carriageway of a road running along the tunnel (not across it: the map's ground stretch
        // of a service tunnel laid in a motorway's lanes, its portal there; the Gotthard road tunnel's service gallery
        // at Goeschenen stood as an arch and a mound in the A2's lanes): moved into the tunnel until clear, at most
        // shrink m; less than min_len of tunnel left: none (lo = hi)
        let (lo_start, hi_start) = (lo, hi);
        let on = on.get(r).copied().unwrap_or([false; 2]);
        let trim = |on: [bool; 2]| -> [f64; 2] {
            let (mut lo, mut hi) = (lo_start, hi_start);
            while !on[0] && lo < hi - min_len && lo - lo_start < shrink && alongside(a, s, lo, p, st, hw, clear, min_sin) {
                lo += 1.0;
            }
            while !on[1] && hi > lo + min_len && hi_start - hi < shrink && alongside(a, s, hi, p, st, hw, clear, min_sin) {
                hi -= 1.0;
            }
            let none = hi - lo <= min_len
                && !(on[0] && on[1])
                && (!on[0] && alongside(a, s, lo, p, st, hw, clear, min_sin)
                    || !on[1] && alongside(a, s, hi, p, st, hw, clear, min_sin));
            [lo, if none { lo } else { hi }]
        };
        [lo, hi] = trim(on);
        // (a short piece with one portal, none without the tunnel it joins: none as well. It climbs from that tunnel's floor
        // to the ground in its few metres: with 41 m of one the whole network under a fjord had no solution)
        if on[0] != on[1] {
            let own = trim([false; 2]);
            if own[1] <= own[0] {
                hi = lo;
            }
            // (but with the portal beside that road's carriageway, not in it, the map's own: without the piece the tunnel
            // behind it has its portal at the joint, under the streets there, and the mound over it stood across them, 5.6 m
            // high, in a dense city centre)
            let p0 = if on[0] { hi_start } else { lo_start };
            if hi <= lo && hi_start - lo_start >= KEEP_PIECE_M && !alongside(a, s, p0, p, st, hw, 0.0, min_sin) {
                (lo, hi) = (lo_start, hi_start);
            }
        }
        out[r] = [lo, hi];
    }
    out
}

/// Does the point at arc t of polyline a lie inside the carriageway (half width + clear) of one of the lines p (starts
/// st, half widths hw) running along a there (the sine of the angle under min_sin)?
#[allow(clippy::too_many_arguments)]
pub fn alongside(a: &[[f64; 2]], s: &[f64], t: f64, p: &[[f64; 2]], st: &[usize], hw: &[f64], clear: f64, min_sin: f64) -> bool {
    let at = point_at(a, s, t);
    let (t0, t1) = (point_at(a, s, (t - 1.0).max(0.0)), point_at(a, s, t + 1.0));
    let (dx, dy) = (t1[0] - t0[0], t1[1] - t0[1]);
    let dl = (dx * dx + dy * dy).sqrt();
    if dl < 1e-9 {
        return false;
    }
    let (ux, uy) = (dx / dl, dy / dl);
    for r in 0..hw.len() {
        let (b0, b1) = (st[r], st[r + 1].min(p.len()));
        for j in b0..b1.saturating_sub(1) {
            let (q, w) = (p[j], p[j + 1]);
            let (ex, ey) = (w[0] - q[0], w[1] - q[1]);
            let el2 = ex * ex + ey * ey;
            if el2 < 1e-12 {
                continue;
            }
            let u = (((at[0] - q[0]) * ex + (at[1] - q[1]) * ey) / el2).clamp(0.0, 1.0);
            let d = ((q[0] + u * ex - at[0]).sq() + (q[1] + u * ey - at[1]).sq()).sqrt();
            if d < hw[r] + clear && (ux * ey - uy * ex).abs() / el2.sqrt() < min_sin {
                return true;
            }
        }
    }
    false
}

/// The point at arc length t along polyline a (arc lengths s).
pub fn point_at(a: &[[f64; 2]], s: &[f64], t: f64) -> [f64; 2] {
    for i in 0..a.len().saturating_sub(1) {
        if t <= s[i + 1] || i + 2 == a.len() {
            let f = ((t - s[i]) / (s[i + 1] - s[i]).max(1e-12)).clamp(0.0, 1.0);
            return [a[i][0] + f * (a[i + 1][0] - a[i][0]), a[i][1] + f * (a[i + 1][1] - a[i][1])];
        }
    }
    a.first().copied().unwrap_or([0.0, 0.0])
}
