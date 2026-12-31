//! railways.profile (version 525, the full port's r2a20): per rail part, its bed heights from the ground under it, the
//! bridge decks' approach levels, the road tunnels' clearance under the decks and the decks' heights run out along the
//! track at GRADE (two Dijkstra runs over the parts' chain graph). The Python laid each railprofile lattice node's
//! window part by part in numpy (~1.2 % of a cold road-tile build's busy CPU, the r2a19 profile). The ground stays the
//! caller's (a Python function, its memo and its reads): the glue asks it for the parts' points, the approach rays
//! (rail_approach_rays) and the tunnels' mouths in the Python's order and hands the heights in. Every sum, product and
//! comparison in the Python's order: numpy's maximum / minimum / clip ties and NaNs, its pairwise mean, its median,
//! Python's max() and heapq's order (bit for bit, no FMA, no libm but the kernels' hypot).
use crate::chaingraph::EndJoin;
use crate::dm::Dm;
use crate::railbeds::bed_heights;

use std::collections::BTreeMap;

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// np.maximum(a, b): a NaN either side wins, else a when a > b, else b (numpy's tie: b).
pub(crate) fn np_max(a: f64, b: f64) -> f64 {
    if a.is_nan() { a } else if b.is_nan() { b } else if a > b { a } else { b }
}
/// np.minimum(a, b): a NaN either side wins, else a when a < b, else b.
pub(crate) fn np_min(a: f64, b: f64) -> f64 {
    if a.is_nan() { a } else if b.is_nan() { b } else if a < b { a } else { b }
}
/// np.clip(x, lo, hi) for floats: x on a tie with lo, NaN through.
fn np_clip(x: f64, lo: f64, hi: f64) -> f64 {
    if x.is_nan() {
        return x;
    }
    let v = if lo > x { lo } else { x };
    if hi < v { hi } else { v }
}
/// Python's max(a, b): a unless b > a.
pub(crate) fn py_max(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// numpy's pairwise sum of a float64 line (add.reduce from 0.0: fewer than 8 values in order, else 8 partial sums ...).
fn pairwise(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut r = 0.0f64;
        for &x in a {
            r += x;
        }
        r
    } else if n <= 128 {
        let mut r = [a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]];
        let mut i = 8;
        while i < n - (n % 8) {
            for j in 0..8 {
                r[j] += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        while i < n {
            res += a[i];
            i += 1;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise(&a[..n2]) + pairwise(&a[n2..])
    }
}

/// np.mean of a non-empty float64 line.
fn np_mean(a: &[f64]) -> f64 {
    pairwise(a) / a.len() as f64
}

/// np.median of finite values: the middle one (or the mean of the middle two) of the sorted values.
fn np_median(seg: &[f64]) -> f64 {
    let mut v = seg.to_vec();
    v.sort_by(|a, b| a.total_cmp(b));
    let h = v.len() / 2;
    if v.len() % 2 == 1 { np_mean(&v[h..h + 1]) } else { np_mean(&v[h - 1..h + 1]) }
}

/// railways._envelope(s, req, grade): the lowest line over every req climbing at most grade (forward, then backward).
fn envelope(s: &[f64], req: &[f64], grade: f64) -> Vec<f64> {
    let mut out = req.to_vec();
    let m = s.len().min(out.len());
    let rise: Vec<f64> = (1..m).map(|k| grade * (s[k] - s[k - 1])).collect();
    for k in 1..=rise.len() {
        let v = out[k - 1] - rise[k - 1];
        if v > out[k] {
            out[k] = v;
        }
    }
    for k in (0..rise.len()).rev() {
        let v = out[k + 1] - rise[k];
        if v > out[k] {
            out[k] = v;
        }
    }
    out
}

/// The highest line under every cap (s ascending) falling or rising at most grade: envelope's mirror (forward, then
/// backward). An infinite cap holds nothing down; a NaN one is no cap.
fn floor_envelope(s: &[f64], cap: &[f64], grade: f64) -> Vec<f64> {
    let mut out: Vec<f64> = cap.iter().map(|&v| if v.is_nan() { f64::INFINITY } else { v }).collect();
    let m = s.len().min(out.len());
    for k in 1..m {
        let v = out[k - 1] + grade * (s[k] - s[k - 1]);
        if v < out[k] {
            out[k] = v;
        }
    }
    for k in (0..m.saturating_sub(1)).rev() {
        let v = out[k + 1] + grade * (s[k + 1] - s[k]);
        if v < out[k] {
            out[k] = v;
        }
    }
    out
}

/// A rail tunnel's bed (BNE_RAIL_TUNNELS; the user's report #8, 2026-11-28, the Howard Street Tunnel in Baltimore drawn
/// at the street as an open trench): its tube (need: the vault's top plus its cover over the bed) under the ground (g)
/// wherever it can be. An end at a portal (a ground or bridge part's end there) is held at that part's bed (za / zb)
/// and the bed leaves it at the grade at most; an end at nothing (the window's clip, another tunnel part) holds
/// nothing, so a long tunnel seen in part is not a chord between two points of the street. Between two portals it is
/// the straight chord where the chord has its cover (a tunnel through a hill as before), lower where the ground over it
/// is not high enough (a valley over it, a river), at the grade (or the chord's own, if steeper). Where the cover cannot
/// be had at all (the cut-and-cover approach next to a portal in flat ground), the bed runs down from the portal at the
/// grade. Pure, point by point in order.
fn tunnel_bed(s: &[f64], g: &[f64], za: Option<f64>, zb: Option<f64>, grade: f64, need: f64) -> Vec<f64> {
    let n = s.len();
    let last = s[n - 1];
    let l = py_max(last, 1e-9);
    // (both portals: the chord's own grade where it is steeper than the line's)
    let ge = match (za, zb) {
        (Some(a), Some(b)) => py_max(grade, (b - a).abs() / l),
        _ => grade,
    };
    // the lowest the bed can be (down from each portal at ge) and the highest (up from each)
    let lo: Vec<f64> = s.iter().map(|&si| {
        let a = za.map_or(f64::NEG_INFINITY, |a| a - ge * si);
        let b = zb.map_or(f64::NEG_INFINITY, |b| b - ge * (last - si));
        if b > a { b } else { a }
    }).collect();
    let hi: Vec<f64> = s.iter().map(|&si| {
        let a = za.map_or(f64::INFINITY, |a| a + ge * si);
        let b = zb.map_or(f64::INFINITY, |b| b + ge * (last - si));
        if b < a { b } else { a }
    }).collect();
    // the caps: the ground less the tube and its cover where that is reachable, under the chord between two portals;
    // where the full cover cannot be had from the portals, the deepest bed their grades allow (lo, under the chord: a
    // flat tunnel between two portals too near each other for the full cover still buries what it can of its vault,
    // Codex's review of 61fc2e899); the chord where the ground is unknown (none without one)
    let cap: Vec<f64> = (0..n).map(|i| {
        let chord = match (za, zb) {
            (Some(a), Some(b)) => a + ((b - a) * s[i]) / l,
            _ => f64::INFINITY,
        };
        let t = g[i] - need;
        if t.is_nan() {
            chord
        } else if t < lo[i] {
            if lo[i] < chord { lo[i] } else { chord }
        } else if t < chord {
            t
        } else {
            chord
        }
    }).collect();
    let f = floor_envelope(s, &cap, ge);
    (0..n).map(|i| {
        let v = f[i];
        if !v.is_finite() {
            // (no cap anywhere: a portal's ground a whole tunnel long, flat; down from the portal(s), else the ground)
            return if lo[i].is_finite() { lo[i] } else { g[i] - need };
        }
        let v = if lo[i] > v { lo[i] } else { v };
        if hi[i] < v { hi[i] } else { v }
    }).collect()
}

/// tunnel_bed for Python (railprofile.tunnel_beds: a whole tunnel chain laid once for every window): s (n,) the arcs
/// ascending, g (n,) the ground under each point, za / zb the portals' beds at its first / last point (None: no
/// portal there), grade, need (railways.TUNNEL_NEED_M). (662)
#[pyfunction]
#[pyo3(signature = (s, g, za, zb, grade, need))]
pub fn rail_tunnel_bed<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                            za: Option<f64>, zb: Option<f64>, grade: f64, need: f64)
                            -> PyResult<Bound<'py, PyArray1<f64>>> {
    let s: Vec<f64> = s.as_array().iter().copied().collect();
    let g: Vec<f64> = g.as_array().iter().copied().collect();
    if s.is_empty() || s.len() != g.len() {
        return Err(PyValueError::new_err("rail_tunnel_bed: a ground height per arc, at least one"));
    }
    if s.windows(2).any(|w| !(w[1] >= w[0])) {
        return Err(PyValueError::new_err("rail_tunnel_bed: the arcs ascending"));
    }
    Ok(tunnel_bed(&s, &g, za, zb, grade, need).into_pyarray(py))
}

/// The tunnel parts as chains, each [(part, reversed)] in order along it: parts joined end to end at a node where two
/// tunnel parts end and nothing else does (one tunnel split into several segments, a window's clip between them) make
/// one chain, laid as one by tunnel_bed (each part on its own stepped at the joint: its own ground's demand and ramps).
/// In the parts' order, each chain from its lowest-numbered part, walked forward then backward: deterministic.
fn tunnel_chains(edges: &[(usize, usize, Vec<f64>)], kinds: &[u8], n_nodes: usize) -> Vec<Vec<(usize, bool)>> {
    let mut tun: Vec<Vec<usize>> = vec![Vec::new(); n_nodes];
    let mut other = vec![false; n_nodes];
    for (q, e) in edges.iter().enumerate() {
        for node in [e.0, e.1] {
            if kinds[q] == TUNNEL {
                tun[node].push(q);
            } else {
                other[node] = true;
            }
        }
    }
    let through = |node: usize| !other[node] && tun[node].len() == 2 && tun[node][0] != tun[node][1];
    let mut done = vec![false; edges.len()];
    let mut out = Vec::new();
    for p in 0..edges.len() {
        if kinds[p] != TUNNEL || done[p] {
            continue;
        }
        done[p] = true;
        // forward from p's end b, then backward from its end a
        let mut fwd: Vec<(usize, bool)> = vec![(p, false)];
        let mut node = edges[p].1;
        let mut cur = p;
        while through(node) {
            let q = if tun[node][0] == cur { tun[node][1] } else { tun[node][0] };
            if done[q] {
                break;
            }
            done[q] = true;
            let rev = edges[q].1 == node && edges[q].0 != node;
            fwd.push((q, rev));
            node = if rev { edges[q].0 } else { edges[q].1 };
            cur = q;
        }
        let mut back: Vec<(usize, bool)> = Vec::new();
        node = edges[p].0;
        cur = p;
        while through(node) {
            let q = if tun[node][0] == cur { tun[node][1] } else { tun[node][0] };
            if done[q] {
                break;
            }
            done[q] = true;
            // (walking backward: the part runs into node forward when its end b is node)
            let rev = !(edges[q].1 == node);
            back.push((q, rev));
            node = if rev { edges[q].1 } else { edges[q].0 };
            cur = q;
        }
        back.reverse();
        back.extend(fwd);
        out.push(back);
    }
    out
}

/// heapq's (distance, node) tuple order: the distances by ==, then the nodes.
fn lt(a: (f64, usize), b: (f64, usize)) -> bool {
    if a.0 == b.0 { a.1 < b.1 } else { a.0 < b.0 }
}

fn sift_down(h: &mut [(f64, usize)], start: usize, mut pos: usize) {
    let item = h[pos];
    while pos > start {
        let parent = (pos - 1) >> 1;
        if lt(item, h[parent]) {
            h[pos] = h[parent];
            pos = parent;
            continue;
        }
        break;
    }
    h[pos] = item;
}

fn sift_up(h: &mut [(f64, usize)], mut pos: usize) {
    let end = h.len();
    let start = pos;
    let item = h[pos];
    let mut child = 2 * pos + 1;
    while child < end {
        let right = child + 1;
        if right < end && !lt(h[child], h[right]) {
            child = right;
        }
        h[pos] = h[child];
        pos = child;
        child = 2 * pos + 1;
    }
    h[pos] = item;
    sift_down(h, start, pos);
}

/// roads._dijkstra(adj, seeds) with heapq's own heap (the seeds in their dict's order).
pub(crate) fn dijkstra(adj: &[Vec<(usize, f64)>], seeds: &[(usize, f64)]) -> Vec<f64> {
    let mut d = vec![f64::INFINITY; adj.len()];
    let mut q: Vec<(f64, usize)> = Vec::new();
    for &(n, d0) in seeds {
        if d0 < d[n] {
            d[n] = d0;
            q.push((d0, n));
        }
    }
    for i in (0..q.len() / 2).rev() {
        sift_up(&mut q, i);
    }
    while let Some(last) = q.pop() {
        let (dd, u) = if q.is_empty() {
            last
        } else {
            let top = q[0];
            q[0] = last;
            sift_up(&mut q, 0);
            top
        };
        if dd > d[u] {
            continue;
        }
        for &(v, w) in &adj[u] {
            let nd = dd + w;
            if nd < d[v] {
                d[v] = nd;
                q.push((nd, v));
                let at = q.len() - 1;
                sift_down(&mut q, 0, at);
            }
        }
    }
    d
}

/// Python's max() over values in order (the first of equals; a NaN first stays).
fn py_max_of(v: &[(usize, f64)]) -> f64 {
    let mut cur = v[0].1;
    for &(_, x) in &v[1..] {
        if x > cur {
            cur = x;
        }
    }
    cur
}

/// The parts end to end: points (N, 2) and offsets (P + 1).
struct Parts {
    pts: Vec<[f64; 2]>,
    off: Vec<usize>,
}

impl Parts {
    fn of(xy: &PyReadonlyArray2<'_, f64>, off: &PyReadonlyArray1<'_, i64>, what: &str) -> PyResult<Parts> {
        let v = xy.as_array();
        if v.ncols() != 2 {
            return Err(PyValueError::new_err(format!("{what}: the parts' points must be (n, 2)")));
        }
        let pts: Vec<[f64; 2]> = v.rows().into_iter().map(|r| [r[0], r[1]]).collect();
        let o: Vec<i64> = off.as_array().iter().copied().collect();
        if o.is_empty() || o[0] != 0 || *o.last().unwrap() as usize != pts.len() || o.windows(2).any(|w| w[1] <= w[0]) {
            return Err(PyValueError::new_err(format!("{what}: inconsistent part offsets (a part of no points?)")));
        }
        Ok(Parts { pts, off: o.iter().map(|&x| x as usize).collect() })
    }
    fn n(&self) -> usize {
        self.off.len() - 1
    }
    fn xy(&self, p: usize) -> &[[f64; 2]] {
        &self.pts[self.off[p]..self.off[p + 1]]
    }
}

/// The approach rays of one deck part xy: per end (start, end), the unit direction on along its last segment, or None
/// (fewer than 2 points, a segment shorter than 1e-6 m). railways.approach_levels_many's rays.
fn ray_dirs(xy: &[[f64; 2]]) -> [Option<([f64; 2], [f64; 2])>; 2] {
    if xy.len() < 2 {
        return [None, None];
    }
    let k = xy.len();
    let one = |end: [f64; 2], nxt: [f64; 2]| {
        let u = [end[0] - nxt[0], end[1] - nxt[1]];
        let n = u[0].dhypot(u[1]);
        if n > 1e-6 { Some((end, [u[0] / n, u[1] / n])) } else { None }
    };
    [one(xy[0], xy[1]), one(xy[k - 1], xy[k - 2])]
}

/// m a bridge's end may be raised to the track's level beyond it where the track lies at that level past both ends
/// (APPROACH_RAISE_MAX_M else): a deep cutting. The track over Interstate 71 in Columbus runs at 254.5 m either side of
/// it and the cutting's floor is 8.4 m lower: past the 8 m the deck went down into the road (GitHub #1761).
const CUT_RAISE_MAX_M: f64 = 16.0;

const GROUND: u8 = 0;
const BRIDGE: u8 = 1;
const TUNNEL: u8 = 2;

/// A part's kind ("ground", "bridge", "tunnel"; anything else, a str or not, is none of them).
fn kind_of(k: &Bound<'_, PyAny>) -> u8 {
    match k.extract::<String>().as_deref() {
        Ok("ground") => GROUND,
        Ok("bridge") => BRIDGE,
        Ok("tunnel") => TUNNEL,
        _ => 3,
    }
}

/// railways.approach_levels_many's ground points: every bridge part's (kinds) two rays (end + dir * d), end to end, as
/// (m, 2), the rays of no direction left out.
#[pyfunction]
#[pyo3(signature = (xy, off, kinds, d))]
pub fn rail_approach_rays<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                               kinds: Vec<Bound<'py, PyAny>>, d: PyReadonlyArray1<'py, f64>)
                               -> PyResult<Bound<'py, PyArray2<f64>>> {
    let parts = Parts::of(&xy, &off, "rail_approach_rays")?;
    if kinds.len() != parts.n() {
        return Err(PyValueError::new_err("rail_approach_rays: one kind per part"));
    }
    let dv: Vec<f64> = d.as_array().iter().copied().collect();
    let mut out: Vec<f64> = Vec::new();
    for (p, k) in kinds.iter().enumerate() {
        if kind_of(k) != BRIDGE {
            continue;
        }
        for (end, u) in ray_dirs(parts.xy(p)).into_iter().flatten() {
            for &di in &dv {
                out.push(end[0] + u[0] * di);
                out.push(end[1] + u[1] * di);
            }
        }
    }
    let rows = out.len() / 2;
    Ok(numpy::ndarray::Array2::from_shape_vec((rows, 2), out).expect("rays").into_pyarray(py))
}

/// The constants of railways.profile, in the glue's order.
struct Consts {
    step: f64,
    grade: f64,
    smooth_r: usize,
    from_i: usize,
    flat_w: usize,
    flat_m: f64,
    tol: f64,
    amin: f64,
    araise: f64,
    uclear: f64,
    deck_d: f64,
    ballast_h: f64,
    deck_raise: f64,
    seed_lift: f64,
    tunnel_need: f64,
}

/// railways.profile of the parts (points xy end to end, off; kinds and classes per part): (the beds, one array per
/// part; per part whether its bed IS the ground the glue handed in (a ground part of fewer than 3 points no level or
/// deck lifted: the Python returned that very array)). zg: the ground at every point; base: the ground parts' heights
/// before the level lifts (railxing's shared corridor ground, or zg); ray_z: the ground along rail_approach_rays' rays;
/// d: the rays' distances; (ti, pi, ki, fr): rail_underpass_hits of the parts and the underpasses; mouth_z: the
/// ground at the first and last point of each underpass that has hits (ascending), end to end. counts: (the bed's
/// smoothing half width, the first approach step, the level stretch's steps); consts: STEP_M, GRADE, APPROACH_FLAT_M,
/// APPROACH_TOL_M, APPROACH_MIN_M, APPROACH_RAISE_MAX_M, UNDERPASS_CLEAR_M, DECK_D, BALLAST_H, DECK_RAISE_MAX_M,
/// SEED_LIFT_MAX_M, TUNNEL_NEED_M (a rail tunnel's vault top and cover over its bed: tunnel_bed; 662).
#[pyfunction]
#[pyo3(signature = (xy, off, kinds, classes, line_grade, zg, base, ray_z, d, ti, pi, ki, fr, mouth_z, counts, consts))]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn rail_profile<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                         kinds: Vec<Bound<'py, PyAny>>, classes: Vec<Bound<'py, PyAny>>,
                         line_grade: BTreeMap<String, f64>,
                         zg: PyReadonlyArray1<'py, f64>, base: PyReadonlyArray1<'py, f64>,
                         ray_z: PyReadonlyArray1<'py, f64>, d: PyReadonlyArray1<'py, f64>,
                         ti: PyReadonlyArray1<'py, i64>, pi: PyReadonlyArray1<'py, i64>, ki: PyReadonlyArray1<'py, i64>,
                         fr: PyReadonlyArray1<'py, f64>, mouth_z: PyReadonlyArray1<'py, f64>,
                         counts: (usize, usize, usize), consts: Vec<f64>)
                         -> PyResult<(Vec<Bound<'py, PyArray1<f64>>>, Vec<bool>)> {
    let parts = Parts::of(&xy, &off, "rail_profile")?;
    let np_ = parts.n();
    if kinds.len() != np_ || classes.len() != np_ {
        return Err(PyValueError::new_err("rail_profile: one kind and class per part"));
    }
    let n_pts = parts.pts.len();
    let zg: Vec<f64> = zg.as_array().iter().copied().collect();
    let base: Vec<f64> = base.as_array().iter().copied().collect();
    if zg.len() != n_pts || base.len() != n_pts {
        return Err(PyValueError::new_err("rail_profile: a ground height per point"));
    }
    let ray_z: Vec<f64> = ray_z.as_array().iter().copied().collect();
    let dv: Vec<f64> = d.as_array().iter().copied().collect();
    let ti: Vec<i64> = ti.as_array().iter().copied().collect();
    let pi: Vec<i64> = pi.as_array().iter().copied().collect();
    let ki: Vec<i64> = ki.as_array().iter().copied().collect();
    let fr: Vec<f64> = fr.as_array().iter().copied().collect();
    let mz: Vec<f64> = mouth_z.as_array().iter().copied().collect();
    if pi.len() != ti.len() || ki.len() != ti.len() || fr.len() != ti.len() {
        return Err(PyValueError::new_err("rail_profile: the underpass hits' columns differ in length"));
    }
    if consts.len() != 12 {
        return Err(PyValueError::new_err("rail_profile: 12 constants"));
    }
    let c = Consts {
        smooth_r: counts.0, from_i: counts.1, flat_w: counts.2, step: consts[0], grade: consts[1], flat_m: consts[2],
        tol: consts[3], amin: consts[4], araise: consts[5], uclear: consts[6], deck_d: consts[7], ballast_h: consts[8],
        deck_raise: consts[9], seed_lift: consts[10], tunnel_need: consts[11],
    };
    let kc: Vec<u8> = kinds.iter().map(kind_of).collect();
    // (LINE_GRADE.get(class, GRADE): a class that is no str has no grade of its own)
    let grades: Vec<f64> = classes.iter()
        .map(|cl| cl.extract::<String>().ok().and_then(|k| line_grade.get(&k).copied()).unwrap_or(c.grade))
        .collect();
    let got = py.detach(|| profile(&parts, &kc, &grades, &zg, &base, &ray_z, &dv, (&ti, &pi, &ki, &fr), &mz, &c));
    let (zb, alias) = got.map_err(PyValueError::new_err)?;
    Ok((zb.into_iter().map(|z| z.into_pyarray(py)).collect(), alias))
}

#[allow(clippy::too_many_arguments)]
fn profile(parts: &Parts, kinds: &[u8], grades: &[f64], zg_all: &[f64], base: &[f64], ray_z: &[f64], d: &[f64],
           hits: (&[i64], &[i64], &[i64], &[f64]), mouth_z: &[f64], c: &Consts)
           -> Result<(Vec<Vec<f64>>, Vec<bool>), String> {
    let np_ = parts.n();
    let zgs = |n: usize| &zg_all[parts.off[n]..parts.off[n + 1]];
    // roads._chain_graph: nodes (ends joined within 0.5 m), edges (a, b, the arc), adjacency (in the edges' order)
    let mut join = EndJoin::new(0.5);
    let mut n_nodes = 0usize;
    let mut edges: Vec<(usize, usize, Vec<f64>)> = Vec::with_capacity(np_);
    for p in 0..np_ {
        let xy = parts.xy(p);
        let mut s = Vec::with_capacity(xy.len());
        let mut acc = 0.0f64;
        s.push(0.0);
        for i in 1..xy.len() {
            acc += (xy[i][0] - xy[i - 1][0]).dhypot(xy[i][1] - xy[i - 1][1]);
            s.push(acc);
        }
        let mut ab = [0usize; 2];
        for (e, at) in [0usize, xy.len() - 1].into_iter().enumerate() {
            let (nd, new) = join.join(xy[at][0], xy[at][1]);
            if new {
                n_nodes += 1;
            }
            ab[e] = nd;
        }
        edges.push((ab[0], ab[1], s));
    }
    let mut adj: Vec<Vec<(usize, f64)>> = vec![Vec::new(); n_nodes];
    for (i, j, s) in &edges {
        let w = s[s.len() - 1];
        adj[*i].push((*j, w));
        adj[*j].push((*i, w));
    }
    // the decks' approach levels: node -> (level, reach), the higher level of the ends meeting there
    let mut level: Vec<Option<(f64, f64)>> = vec![None; n_nodes];
    let nd = d.len();
    let mut k = 0usize;
    for p in 0..np_ {
        if kinds[p] != BRIDGE {
            continue;
        }
        let grade = grades[p];
        let rays = ray_dirs(parts.xy(p));
        let ends = [edges[p].0, edges[p].1];
        let mut levels: [Option<(f64, f64)>; 2] = [None; 2];
        let mut deep = [false; 2];
        for (e, ray) in rays.iter().enumerate() {
            if ray.is_none() {
                continue;
            }
            if k + nd > ray_z.len() {
                return Err("rail_profile: fewer ray heights than rays".into());
            }
            let z = &ray_z[k..k + nd];
            k += nd;
            let mut got: Option<(f64, f64)> = None;
            if z.iter().all(|v| v.is_finite()) {
                let lim = grade * c.flat_m + c.tol;
                let mut i = c.from_i;
                while i + c.flat_w < nd {
                    let seg = &z[i..i + c.flat_w + 1];
                    let (mut lo, mut hi) = (seg[0], seg[0]);
                    for &v in &seg[1..] {
                        if v < lo {
                            lo = v;
                        }
                        if v > hi {
                            hi = v;
                        }
                    }
                    if hi - lo <= lim {
                        let lv = np_median(seg);
                        let rise = lv - z[0];
                        if c.amin <= rise && rise <= CUT_RAISE_MAX_M {
                            got = Some((lv, d[i]));
                            deep[e] = rise > c.araise;
                        }
                        break;
                    }
                    i += 1;
                }
            }
            levels[e] = got;
        }
        // (an end raised by more than araise: only where the track lies as high past the other end)
        if deep[0] || deep[1] {
            let across = match levels {
                [Some(a), Some(b)] => (a.0 - b.0).abs() <= grade * (edges[p].2[edges[p].2.len() - 1] + a.1 + b.1) + c.tol,
                _ => false,
            };
            for e in 0..2 {
                if deep[e] && !across {
                    levels[e] = None;
                }
            }
        }
        for e in 0..2 {
            if let Some(g) = levels[e] {
                let node = ends[e];
                if g.0 > level[node].map_or(f64::NEG_INFINITY, |l| l.0) {
                    level[node] = Some(g);
                }
            }
        }
    }
    if k != ray_z.len() {
        return Err("rail_profile: more ray heights than rays".into());
    }
    // the beds: the ground parts' lifted to the levels and smoothed (bed_heights), the others the ground
    let mut zb: Vec<Vec<f64>> = Vec::with_capacity(np_);
    let mut alias = vec![false; np_];
    for p in 0..np_ {
        let zg = zgs(p);
        if kinds[p] != GROUND {
            zb.push(zg.to_vec());
            continue;
        }
        let (a, b, s) = (&edges[p].0, &edges[p].1, &edges[p].2);
        let mut lifted = base[parts.off[p]..parts.off[p + 1]].to_vec();
        let mut lifted_any = false;
        let last = s[s.len() - 1];
        for (e, node) in [*a, *b].into_iter().enumerate() {
            if let Some((lv, reach)) = level[node] {
                lifted_any = true;
                let lim = reach + c.step;
                for (i, v) in lifted.iter_mut().enumerate() {
                    let dist = if e == 0 { s[i] } else { last - s[i] };
                    if dist <= lim {
                        *v = np_max(*v, lv);
                    }
                }
            }
        }
        if lifted.len() < 3 {
            alias[p] = !lifted_any;
            zb.push(lifted);
        } else {
            zb.push(bed_heights(&lifted, c.smooth_r));
        }
    }
    // the underpasses with hits (ascending), each {part: its run of (point, fraction)}: the last run of a pair wins
    let (ti, pi, ki, fr) = hits;
    let mut cross: Vec<usize> = Vec::new();
    let mut runs: BTreeMap<(usize, usize), (usize, usize)> = BTreeMap::new();
    let mut a0 = 0usize;
    while a0 < ti.len() {
        let mut b0 = a0 + 1;
        while b0 < ti.len() && ti[b0] == ti[a0] && pi[b0] == pi[a0] {
            b0 += 1;
        }
        if ti[a0] < 0 || pi[a0] < 0 || pi[a0] as usize >= np_ {
            return Err("rail_profile: an underpass hit out of range".into());
        }
        runs.insert((ti[a0] as usize, pi[a0] as usize), (a0, b0));
        a0 = b0;
    }
    for &(t, _) in runs.keys() {
        if cross.last() != Some(&t) {
            cross.push(t);
        }
    }
    if mouth_z.len() != 2 * cross.len() {
        return Err("rail_profile: two mouth heights per underpass with hits".into());
    }
    // the ground parts' beds at each node (their ends)
    let mut ends: Vec<Vec<f64>> = vec![Vec::new(); n_nodes];
    for p in 0..np_ {
        if kinds[p] == GROUND {
            let z = &zb[p];
            ends[edges[p].0].push(z[0]);
            ends[edges[p].1].push(z[z.len() - 1]);
        }
    }
    let end_z = |node: usize, or: f64| if ends[node].is_empty() { or } else { np_mean(&ends[node]) };
    // the tunnels' beds, a chain of tunnel parts at a time (tunnel_chains, tunnel_bed)
    let mut tunnel_z: Vec<Option<Vec<f64>>> = vec![None; np_];
    for chain in tunnel_chains(&edges, kinds, n_nodes) {
        let mut cs: Vec<f64> = Vec::new();
        let mut cg: Vec<f64> = Vec::new();
        let mut at = 0.0f64;
        for &(q, rev) in &chain {
            let (s, g) = (&edges[q].2, zgs(q));
            let last = s[s.len() - 1];
            for i in 0..s.len() {
                let k = if rev { s.len() - 1 - i } else { i };
                cs.push(at + if rev { last - s[k] } else { s[k] });
                cg.push(g[k]);
            }
            at += last;
        }
        let (q0, r0) = chain[0];
        let (q1, r1) = chain[chain.len() - 1];
        let n0 = if r0 { edges[q0].1 } else { edges[q0].0 };
        let n1 = if r1 { edges[q1].0 } else { edges[q1].1 };
        let portal = |node: usize| (0..np_).any(|q| kinds[q] != TUNNEL && (edges[q].0 == node || edges[q].1 == node));
        let za = portal(n0).then(|| end_z(n0, cg[0]));
        let zb_ = portal(n1).then(|| end_z(n1, cg[cg.len() - 1]));
        // (the chain's grade: its first part's class; a chain is one line)
        let z = tunnel_bed(&cs, &cg, za, zb_, grades[q0], c.tunnel_need);
        let mut k = 0usize;
        for &(q, rev) in &chain {
            let m = edges[q].2.len();
            let mut part: Vec<f64> = z[k..k + m].to_vec();
            if rev {
                part.reverse();
            }
            tunnel_z[q] = Some(part);
            k += m;
        }
    }
    // decks between their ends, over the ground, clear of the roads under
    let mut seeds: Vec<(usize, f64)> = Vec::new();
    let mut seed_at: Vec<Option<usize>> = vec![None; n_nodes];
    for p in 0..np_ {
        let kind = kinds[p];
        if kind != TUNNEL && kind != BRIDGE {
            continue;
        }
        let (a, b) = (edges[p].0, edges[p].1);
        let s = &edges[p].2;
        let g = zgs(p);
        let za = end_z(a, g[0]);
        let zb_ = end_z(b, g[g.len() - 1]);
        let last = s[s.len() - 1];
        if kind == TUNNEL {
            if let Some(z) = tunnel_z[p].take() {
                zb[p] = z;
            }
            continue;
        }
        let za = if let Some((lv, _)) = level[a] { py_max(za, lv) } else { za };
        let zb_ = if let Some((lv, _)) = level[b] { py_max(zb_, lv) } else { zb_ };
        // deck_heights
        let l = py_max(last, 1e-9);
        let req: Vec<f64> = s.iter().zip(g).map(|(&si, &gi)| {
            let chord = za + ((zb_ - za) * si) / l;
            np_min(np_max(chord, gi), chord + c.deck_raise)
        }).collect();
        let mut z = envelope(s, &req, c.grade);
        for (ci, &t) in cross.iter().enumerate() {
            if let Some(&(r0, r1)) = runs.get(&(t, p)) {
                let (z0, z1) = (mouth_z[2 * ci], mouth_z[2 * ci + 1]);
                let mut req = z.clone();
                let mut vals = Vec::with_capacity(r1 - r0);
                for j in r0..r1 {
                    let i = ki[j];
                    if i < 0 || i as usize >= z.len() {
                        return Err("rail_profile: an underpass hit's point out of range".into());
                    }
                    let need = (((z0 + (z1 - z0) * fr[j]) + c.uclear) + c.deck_d) - c.ballast_h;
                    vals.push((i as usize, np_max(z[i as usize], need)));
                }
                for (i, v) in vals {
                    req[i] = v;
                }
                z = envelope(s, &req, c.grade);
            }
        }
        for (node, h) in [(a, z[0]), (b, z[z.len() - 1])] {
            match seed_at[node] {
                Some(at) => seeds[at].1 = py_max(seeds[at].1, h),
                None => {
                    seed_at[node] = Some(seeds.len());
                    seeds.push((node, py_max(f64::NEG_INFINITY, h)));
                }
            }
        }
        zb[p] = z;
    }
    if !seeds.is_empty() {
        let grade = c.grade;
        let top = py_max_of(&seeds);
        let dd = dijkstra(&adj, &seeds.iter().map(|&(n, h)| (n, (top - h) / grade)).collect::<Vec<_>>());
        let lifts: Vec<(usize, f64)> = seeds.iter().filter(|&&(n, _)| !ends[n].is_empty())
            .map(|&(n, h)| (n, h - np_mean(&ends[n]))).filter(|&(_, v)| v > 0.0).collect();
        let lift_d = if lifts.is_empty() {
            None
        } else {
            let ltop = py_max_of(&lifts);
            Some((ltop, dijkstra(&adj, &lifts.iter().map(|&(n, v)| (n, (ltop - v) / grade)).collect::<Vec<_>>())))
        };
        for p in 0..np_ {
            let (a, b, s) = (edges[p].0, edges[p].1, &edges[p].2);
            let last = s[s.len() - 1];
            let reach = |i: usize| np_max(top - grade * (dd[a] + s[i]), top - grade * ((dd[b] + last) - s[i]));
            if kinds[p] == BRIDGE {
                let req: Vec<f64> = (0..s.len()).map(|i| np_max(zb[p][i], reach(i))).collect();
                zb[p] = envelope(s, &req, grade);
            } else if let Some((ltop, dl)) = &lift_d {
                let z = &zb[p];
                let out: Vec<f64> = (0..s.len()).map(|i| {
                    let lift = np_max(ltop - grade * (dl[a] + s[i]), ltop - grade * ((dl[b] + last) - s[i]));
                    np_min(z[i] + np_clip(lift, 0.0, c.seed_lift), np_max(z[i], reach(i)))
                }).collect();
                zb[p] = out;
                alias[p] = false;
            }
        }
    }
    Ok((zb, alias))
}

/// One road under a deck: the deck's part, the arc along it where the road crosses, how far either side of that the road
/// reaches, and the road's points at the crossing and `out` m along it either way.
struct Over {
    part: usize,
    arc: f64,
    reach: f64,
    at: [[f64; 2]; 3],
}

/// The road crossed almost along the track reaches under it a long way: the least sine its reach is taken with.
const OVER_SIN_MIN: f64 = 0.25;

/// The point of line w `out` m on from the point p of its segment k, on along it (or back); its end where it ends sooner.
fn along(w: &[[f64; 2]], k: usize, p: [f64; 2], out: f64, back: bool) -> [f64; 2] {
    let (mut at, mut left) = (p, out);
    let mut j = if back { k as i64 } else { k as i64 + 1 };
    while j >= 0 && (j as usize) < w.len() {
        let q = w[j as usize];
        let d = (q[0] - at[0]).dhypot(q[1] - at[1]);
        if d >= left {
            let t = if d > 0.0 { left / d } else { 0.0 };
            return [at[0] + (q[0] - at[0]) * t, at[1] + (q[1] - at[1]) * t];
        }
        left -= d;
        at = q;
        j += if back { -1 } else { 1 };
    }
    at
}

/// Segments of a deck looked at together, by the box round them (overs).
const OVER_RUN: usize = 32;
/// m that box is wider than its points: more than rounding could move a crossing.
const OVER_NEAR_M: f64 = 1.0;

/// Every crossing of a bridge part with a road (line, half width), by part, then road, then along the part.
/// By boxes first: 32 of the deck's segments with the road's, then one with one. A window in the middle of Tokyo has 30,000
/// segments of decks and 4,000 of roads, and each pair of them worked out took 0.4 s a window.
fn overs(parts: &Parts, kinds: &[u8], roads: &Parts, half: &[f64], margin: f64, out: f64) -> Vec<Over> {
    let boxed = |l: &[[f64; 2]]| l.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                                               |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])]);
    let wide = |b: [f64; 4]| [b[0] - OVER_NEAR_M, b[1] - OVER_NEAR_M, b[2] + OVER_NEAR_M, b[3] + OVER_NEAR_M];
    let meet = |a: &[f64; 4], b: &[f64; 4]| a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3];
    let boxes: Vec<[f64; 4]> = (0..roads.n()).map(|r| boxed(roads.xy(r))).collect();
    let mut got = Vec::new();
    for p in (0..parts.n()).filter(|&p| kinds[p] == BRIDGE) {
        let xy = parts.xy(p);
        let pb = boxed(xy);
        let mut arcs = vec![0.0f64];
        for v in xy.windows(2) {
            arcs.push(arcs[arcs.len() - 1] + (v[1][0] - v[0][0]).dhypot(v[1][1] - v[0][1]));
        }
        // (segment i: from point i - 1 to point i)
        let runs: Vec<_> = (1..xy.len()).step_by(OVER_RUN).map(|a| {
            let b = (a + OVER_RUN).min(xy.len());
            (a..b, wide(boxed(&xy[a - 1..b])))
        }).collect();
        for r in (0..roads.n()).filter(|&r| meet(&boxes[r], &pb)) {
            let w = roads.xy(r);
            let near: Vec<(usize, [f64; 4])> = (1..w.len()).map(|j| (j, boxed(&w[j - 1..=j])))
                .filter(|(_, b)| meet(b, &pb)).collect();
            for (run, rb) in runs.iter().filter(|(_, b)| meet(&boxes[r], b)) {
                let close: Vec<&(usize, [f64; 4])> = near.iter().filter(|(_, b)| meet(b, rb)).collect();
                if close.is_empty() {
                    continue;
                }
                for i in run.clone() {
                    let (a, b) = (xy[i - 1], xy[i]);
                    let ib = wide(boxed(&xy[i - 1..=i]));
                    let u = [b[0] - a[0], b[1] - a[1]];
                    for &&(j, _) in close.iter().filter(|(_, b)| meet(b, &ib)) {
                        let (c, d) = (w[j - 1], w[j]);
                        let v = [d[0] - c[0], d[1] - c[1]];
                        let den = u[0] * v[1] - u[1] * v[0];
                        let (lu, lv) = (u[0].dhypot(u[1]), v[0].dhypot(v[1]));
                        if den == 0.0 || lu == 0.0 || lv == 0.0 {
                            continue;
                        }
                        let e = [c[0] - a[0], c[1] - a[1]];
                        let (t, q) = ((e[0] * v[1] - e[1] * v[0]) / den, (e[0] * u[1] - e[1] * u[0]) / den);
                        // (half open, so a crossing at a vertex is one)
                        if !((0.0..1.0).contains(&t) && (0.0..1.0).contains(&q)) {
                            continue;
                        }
                        let sin = den.abs() / (lu * lv);
                        let at = [c[0] + v[0] * q, c[1] + v[1] * q];
                        got.push(Over { part: p, arc: arcs[i - 1] + lu * t,
                                        reach: (half[r] + margin) / if sin > OVER_SIN_MIN { sin } else { OVER_SIN_MIN },
                                        at: [at, along(w, j - 1, at, out, true), along(w, j - 1, at, out, false)] });
                    }
                }
            }
        }
    }
    got
}

/// A deck z (at arcs s) risen over the roads under it ((arc, reach, the bed height that clears it)) as far as its grade
/// allows from its two ends, which stay where they are: the track beyond it is not moved. A 1.1 km viaduct laid straight
/// between its ends' ground lay 1.5 m over a motorway in the middle of it (GitHub #1789); an 8 m culvert's deck rises
/// 8 cm at most.
fn room(s: &[f64], z: &[f64], over: &[(f64, f64, f64)], grade: f64) -> Vec<f64> {
    let n = z.len();
    if n < 3 || over.is_empty() {
        return z.to_vec();
    }
    let last = s[n - 1];
    let req: Vec<f64> = (0..n).map(|i| {
        let need = over.iter().filter(|o| (s[i] - o.0).abs() <= o.1 && o.2.is_finite())
            .fold(f64::NEG_INFINITY, |m, o| if o.2 > m { o.2 } else { m });
        let (up, down) = (z[0] + grade * s[i], z[n - 1] + grade * (last - s[i]));
        let most = if up < down { up } else { down };
        let v = if need < most { need } else { most };
        if v > z[i] { v } else { z[i] }
    }).collect();
    envelope(s, &req, grade)
}

fn roads_of(way_xy: &PyReadonlyArray2<'_, f64>, way_off: &PyReadonlyArray1<'_, i64>, half: &[f64]) -> PyResult<Parts> {
    let ways = Parts::of(way_xy, way_off, "rail_over_roads")?;
    if half.len() != ways.n() {
        return Err(PyValueError::new_err("rail_over_roads: one half width per road"));
    }
    Ok(ways)
}

/// The roads crossed by the bridge parts (kinds) of the rail parts xy / off: (part, arc, reach, road) columns and the
/// points (3 a crossing, (3 m, 2)) whose ground says how high the road lies: rail_deck_room's.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn rail_over_roads<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                            kinds: Vec<Bound<'py, PyAny>>, way_xy: PyReadonlyArray2<'py, f64>,
                            way_off: PyReadonlyArray1<'py, i64>, half: Vec<f64>, margin: f64, out: f64)
                            -> PyResult<(Vec<usize>, Vec<f64>, Vec<f64>, Bound<'py, PyArray2<f64>>)> {
    let parts = Parts::of(&xy, &off, "rail_over_roads")?;
    let ways = roads_of(&way_xy, &way_off, &half)?;
    if kinds.len() != parts.n() {
        return Err(PyValueError::new_err("rail_over_roads: one kind per part"));
    }
    let kc: Vec<u8> = kinds.iter().map(kind_of).collect();
    let got = py.detach(|| overs(&parts, &kc, &ways, &half, margin, out));
    let pts: Vec<f64> = got.iter().flat_map(|o| o.at.iter().flat_map(|p| [p[0], p[1]])).collect();
    let pts = numpy::ndarray::Array2::from_shape_vec((3 * got.len(), 2), pts)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((got.iter().map(|o| o.part).collect(), got.iter().map(|o| o.arc).collect(), got.iter().map(|o| o.reach).collect(),
        pts.into_pyarray(py)))
}

/// Per point (n, 2) the lowest of vals over the lines (end to end as xy / off, 2 points or more) that pass within near
/// m of it, inf where none does: railways.limit_near asked for every point and line at once, its distances to the bit
/// (roads._seg_dist). A long elevated railway asked 54 s of single calls at Chicago, under a profiler.
fn lowest(pts: &[[f64; 2]], lines: &Parts, vals: &[f64], near: f64) -> Vec<f64> {
    let boxes: Vec<[f64; 4]> = (0..lines.n()).map(|i| lines.xy(i).iter().fold(
        [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
        |b, v| [b[0].min(v[0]), b[1].min(v[1]), b[2].max(v[0]), b[3].max(v[1])])).collect();
    let reach = near + 1.0;     // (well past what the distance's rounding could move)
    pts.iter().map(|p| {
        let mut out = f64::INFINITY;
        for (i, b) in boxes.iter().enumerate() {
            if !(vals[i] < out) || p[0] < b[0] - reach || p[0] > b[2] + reach || p[1] < b[1] - reach || p[1] > b[3] + reach {
                continue;
            }
            let on = lines.xy(i).windows(2).any(|w| {
                let (a, ab) = (w[0], [w[1][0] - w[0][0], w[1][1] - w[0][1]]);
                let l2 = (ab[0] * ab[0] + ab[1] * ab[1]).max(1e-12);
                let t = (((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / l2).max(0.0).min(1.0);
                (p[0] - (a[0] + t * ab[0])).dhypot(p[1] - (a[1] + t * ab[1])) <= near
            });
            if on { out = vals[i]; }
        }
        out
    }).collect()
}

/// lowest, for Python.
#[pyfunction]
pub fn rail_lowest_limits(py: Python<'_>, pts: PyReadonlyArray2<'_, f64>, xy: PyReadonlyArray2<'_, f64>,
                          off: PyReadonlyArray1<'_, i64>, vals: Vec<f64>, near: f64) -> PyResult<Vec<f64>> {
    let lines = Parts::of(&xy, &off, "rail_lowest_limits")?;
    if pts.as_array().ncols() != 2 || vals.len() != lines.n() || !(near >= 0.0) {
        return Err(PyValueError::new_err("rail_lowest_limits: the columns do not fit together"));
    }
    let p: Vec<[f64; 2]> = pts.as_array().rows().into_iter().map(|r| [r[0], r[1]]).collect();
    Ok(py.detach(|| lowest(&p, &lines, &vals, near)))
}

/// A deck part that leaves another deck (a switch on a viaduct): its end lies this near the other's line, farther than
/// SWITCH_INTERIOR_M from the other's own ends (railprofile.JOIN_INTERIOR_M: the same for tracks on the ground), and runs
/// along it there (the cosine between the two): no track that only starts under it. (The rounding of a bend moves a line off
/// its switch, 3.2 m in Jersey City. The shorter bridge of two tracks side by side is as near, but its track goes on.)
const SWITCH_M: f64 = 3.6;
const SWITCH_INTERIOR_M: f64 = 3.0;
const SWITCH_COS: f64 = 0.9;
/// m two ends of tracks may lie apart to be one joint.
const JOINT_M: f64 = 0.5;

/// The arc and distance of the point p on the line xy (arcs s), and the line's direction there.
fn on_line(p: [f64; 2], xy: &[[f64; 2]], s: &[f64]) -> (f64, f64, [f64; 2]) {
    let mut best = (0.0, f64::INFINITY, [0.0, 0.0]);
    for i in 0..xy.len().saturating_sub(1) {
        let (a, l) = (xy[i], s[i + 1] - s[i]);
        if !(l > 1e-9) { continue; }
        let u = [(xy[i + 1][0] - a[0]) / l, (xy[i + 1][1] - a[1]) / l];
        let t = ((p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1]).max(0.0).min(l);
        let d = (p[0] - a[0] - t * u[0]).dhypot(p[1] - a[1] - t * u[1]);
        if d < best.1 { best = (s[i] + t, d, u); }
    }
    best
}

/// The height at arc x of z at arcs s.
fn at_arc(s: &[f64], z: &[f64], x: f64) -> f64 {
    let k = s.partition_point(|&v| v < x).max(1).min(s.len() - 1);
    let l = s[k] - s[k - 1];
    let t = if l > 1e-9 { ((x - s[k - 1]) / l).max(0.0).min(1.0) } else { 0.0 };
    z[k - 1] + t * (z[k] - z[k - 1])
}

/// The beds z of the short decks that leave a longer one (SWITCH_*) and of the decks joined to those end to end, each such
/// group solved as one: at the longer deck's height where they leave it, at their own z (the ground's) where a track or
/// nothing goes on, free at the joints between them, over the roads under them (over: per part room's) as far as their
/// grades allow; never lower than z. Each was lifted between its own two ends, taken for abutments: the branches of a light
/// rail viaduct in Jersey City began at the ground beside it and lay 1.3 m over a street.
fn branches(parts: &Parts, z: &mut [f64], decks: &[bool], over: &BTreeMap<usize, Vec<(f64, f64, f64)>>, grades: &[f64]) {
    let n = parts.n();
    let arcs: Vec<Vec<f64>> = (0..n).map(|p| {
        let mut s = vec![0.0f64];
        for w in parts.xy(p).windows(2) { s.push(s[s.len() - 1] + (w[1][0] - w[0][0]).dhypot(w[1][1] - w[0][1])); }
        s
    }).collect();
    let len = |p: usize| arcs[p][arcs[p].len() - 1];
    let deck = |p: usize| decks[p] && parts.xy(p).len() >= 3;
    let end = |p: usize, e: usize| { let v = parts.xy(p); let k = v.len() - 1; if e == 0 { (v[0], v[1.min(k)]) } else { (v[k], v[k.saturating_sub(1)]) } };
    let near = |a: [f64; 2], b: [f64; 2]| (a[0] - b[0]).dhypot(a[1] - b[1]) <= JOINT_M;
    // (per part and end the height and the length of the longer deck it leaves, and that deck)
    let leaves = |z: &[f64], p: usize, e: usize| -> Option<(f64, f64, usize)> {
        let (a, b) = end(p, e);
        let l = (a[0] - b[0]).dhypot(a[1] - b[1]);
        if (0..n).any(|q| !decks[q] && (0..2).any(|f| near(a, end(q, f).0))) { return None; }       // (its track goes on)
        let mut got: Option<(f64, f64, f64, usize)> = None;
        for q in (0..n).filter(|&q| q != p && deck(q) && len(q) > len(p)) {
            let (x, d, u) = on_line(a, parts.xy(q), &arcs[q]);
            let c = ((a[0] - b[0]) * u[0] + (a[1] - b[1]) * u[1]).abs();
            if d <= SWITCH_M && x > SWITCH_INTERIOR_M && x < len(q) - SWITCH_INTERIOR_M && c >= SWITCH_COS * l {
                let h = at_arc(&arcs[q], &z[parts.off[q]..parts.off[q + 1]], x);
                // (the nearest; of two as near the higher, whatever their order)
                if got.is_none_or(|g| d < g.0 || (d == g.0 && h > g.1)) { got = Some((d, h, len(q), q)); }
            }
        }
        got.map(|g| (g.1, g.2, g.3))
    };
    let mut left: Vec<bool> = (0..n).map(deck).collect();
    // (the branches of the longest deck first, but none before a branch it leaves: that one's own branches leave it at its
    // new height, and a group's size is the same whichever of its decks comes first)
    let mut firsts: Vec<(f64, usize, Vec<usize>)> = (0..n).filter(|&p| deck(p)).filter_map(|p| {
        let of = [leaves(z, p, 0), leaves(z, p, 1)];
        let main = of.iter().flatten().fold(0.0f64, |m, o| m.max(o.1));
        (main > 0.0).then(|| (main, p, of.iter().flatten().map(|o| o.2).collect()))
    }).collect();
    firsts.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
    while !firsts.is_empty() {
        let waits = |f: &(f64, usize, Vec<usize>)| f.2.iter().any(|&q| left[q] && firsts.iter().any(|g| g.1 == q));
        let next = firsts.iter().position(|f| !waits(f)).unwrap_or(0);
        let (main, first, _) = firsts.remove(next);
        if !left[first] { continue; }
        // the group: the decks joined to this one end to end, shorter than the one it leaves
        let mut group = vec![first];
        left[first] = false;
        let mut k = 0;
        while k < group.len() {
            let p = group[k];
            k += 1;
            for q in 0..n {
                if left[q] && len(q) < main && (0..2).any(|e| (0..2).any(|f| near(end(p, e).0, end(q, f).0))) {
                    left[q] = false;
                    group.push(q);
                }
            }
        }
        group.sort_unstable();
        let on: Vec<[Option<(f64, f64, usize)>; 2]> = group.iter().map(|&p| [leaves(z, p, 0), leaves(z, p, 1)]).collect();
        let mut start = Vec::new();
        let mut size = 0;
        for &p in &group { start.push(size); size += arcs[p].len(); }
        let mut adj: Vec<Vec<(usize, f64)>> = vec![Vec::new(); size];
        for (&p, &o) in group.iter().zip(&start) {
            for i in 1..arcs[p].len() {
                let w = grades[p] * (arcs[p][i] - arcs[p][i - 1]);
                adj[o + i - 1].push((o + i, w));
                adj[o + i].push((o + i - 1, w));
            }
        }
        let node = |g: usize, e: usize| if e == 0 { start[g] } else { start[g] + arcs[group[g]].len() - 1 };
        let mut held: Vec<(usize, f64)> = Vec::new();       // the ends whose height is given
        for (g, &p) in group.iter().enumerate() {
            for e in 0..2 {
                let a = end(p, e).0;
                let mut free = false;
                for (h, &q) in group.iter().enumerate() {
                    for f in 0..2 {
                        if (h, f) != (g, e) && near(a, end(q, f).0) {
                            adj[node(g, e)].push((node(h, f), 0.0));
                            free = true;
                        }
                    }
                }
                // (a track that goes on there beside the group's: its height is the ground's)
                let track = (0..n).any(|q| !group.contains(&q) && (0..2).any(|f| near(a, end(q, f).0)));
                if let Some((v, ..)) = on[g][e] {
                    held.push((node(g, e), v));
                } else if !free || track {
                    held.push((node(g, e), z[parts.off[p] + if e == 0 { 0 } else { arcs[p].len() - 1 }]));
                }
            }
        }
        // (steeper only where two of the ends ask it, on the way between them; twice, for a way round that is the shorter then)
        for _ in 0..2 {
            let from: Vec<Vec<f64>> = held.iter().map(|&(a, _)| dijkstra(&adj, &[(a, 0.0)])).collect();
            let mut by: Vec<Vec<f64>> = adj.iter().map(|v| vec![1.0; v.len()]).collect();
            for (i, &(_, za)) in held.iter().enumerate() {
                for (j, &(b, zb)) in held.iter().enumerate() {
                    let d = from[i][b];
                    let r = (zb - za).abs() / d;
                    if !(d > 1e-6 && d.is_finite() && r > 1.0) { continue; }
                    for (u, v) in adj.iter().enumerate() {
                        for (k, &(to, w)) in v.iter().enumerate() {
                            if (from[i][u] + w + from[j][to] - d).abs() < 1e-9 && r > by[u][k] { by[u][k] = r; }
                        }
                    }
                }
            }
            for (v, f) in adj.iter_mut().zip(&by) { for (e, f) in v.iter_mut().zip(f) { e.1 *= f; } }
        }
        let most = dijkstra(&adj, &held);
        let mut seeds: Vec<(usize, f64)> = Vec::new();
        for (&p, &o) in group.iter().zip(&start) {
            for (i, &x) in arcs[p].iter().enumerate() {
                let own = z[parts.off[p] + i];
                let need = over.get(&p).map_or(f64::NEG_INFINITY, |v| v.iter()
                    .filter(|r| (x - r.0).abs() <= r.1 && r.2.is_finite()).fold(f64::NEG_INFINITY, |m, r| if r.2 > m { r.2 } else { m }));
                let want = if need > own { need } else { own };
                seeds.push((o + i, -(if want < most[o + i] { want } else { most[o + i] })));
            }
        }
        for &(a, v) in &held { seeds.push((a, -v)); }
        let low = dijkstra(&adj, &seeds);
        for (&p, &o) in group.iter().zip(&start) {
            for i in 0..arcs[p].len() {
                let v = &mut z[parts.off[p] + i];
                if -low[o + i] > *v { *v = -low[o + i]; }
            }
        }
    }
}

/// The beds zb (end to end as xy / off) with each deck risen over the roads under it (room). part, arc, reach:
/// rail_over_roads' columns; road_z: the ground at its points; need: m from each road to the bed over it.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn rail_deck_room<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                           zb: PyReadonlyArray1<'py, f64>, part: Vec<usize>, arc: Vec<f64>, reach: Vec<f64>,
                           road_z: PyReadonlyArray1<'py, f64>, need: Vec<f64>, grades: Vec<f64>)
                           -> PyResult<Bound<'py, PyArray1<f64>>> {
    rail_deck_rooms(py, xy, off, zb, part, arc, reach, road_z, need, grades, Vec::new())
}

/// rail_deck_room, and the decks (per part: a bridge) that leave a longer one risen with it (branches).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn rail_deck_rooms<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                           zb: PyReadonlyArray1<'py, f64>, part: Vec<usize>, arc: Vec<f64>, reach: Vec<f64>,
                           road_z: PyReadonlyArray1<'py, f64>, need: Vec<f64>, grades: Vec<f64>,
                            decks: Vec<bool>)
                           -> PyResult<Bound<'py, PyArray1<f64>>> {
    let parts = Parts::of(&xy, &off, "rail_deck_room")?;
    let mut z: Vec<f64> = zb.as_array().iter().copied().collect();
    let rz: Vec<f64> = road_z.as_array().iter().copied().collect();
    let m = part.len();
    if z.len() != parts.pts.len() || grades.len() != parts.n() || arc.len() != m || reach.len() != m || need.len() != m
        || rz.len() != 3 * m || !(decks.is_empty() || decks.len() == parts.n()) || part.iter().any(|&p| p >= parts.n()) {
        return Err(PyValueError::new_err("rail_deck_room: the columns do not fit together"));
    }
    let mut by: BTreeMap<usize, Vec<(f64, f64, f64)>> = BTreeMap::new();
    for k in 0..m {
        // (a surface model holds the deck itself at the crossing: the road is no higher there than at both its sides)
        let (at, a, b) = (rz[3 * k], rz[3 * k + 1], rz[3 * k + 2]);
        let side = if a > b { a } else { b };
        by.entry(part[k]).or_default().push((arc[k], reach[k], (if side < at { side } else { at }) + need[k]));
    }
    for (&p, over) in &by {
        let (a, b) = (parts.off[p], parts.off[p + 1]);
        let mut s = vec![0.0f64];
        for w in parts.xy(p).windows(2) {
            s.push(s[s.len() - 1] + (w[1][0] - w[0][0]).dhypot(w[1][1] - w[0][1]));
        }
        let lifted = room(&s, &z[a..b], over, grades[p]);
        z[a..b].copy_from_slice(&lifted);
    }
    if !decks.is_empty() {
        branches(&parts, &mut z, &decks, &by, &grades);
    }
    Ok(z.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn heap_matches_sorted_pops() {
        let adj = vec![vec![(1, 1.0)], vec![(0, 1.0), (2, 2.0)], vec![(1, 2.0)]];
        let d = dijkstra(&adj, &[(2, 0.0)]);
        assert_eq!(d, vec![3.0, 2.0, 0.0]);
    }

    #[test]
    fn pairwise_small() {
        assert_eq!(pairwise(&[1.0, 2.0, 3.0]), 6.0);
        assert!(!np_mean(&[-0.0]).is_sign_negative());
    }

    /// (Jersey City) A viaduct 6 m up in its middle, a crossover of two pieces leaving it there and a branch from the joint
    /// of the two down to the ground 100 m on, all three over the ground (0 m) so far.
    #[test]
    fn a_branch_leaves_a_viaduct_at_its_height() {
        let straight = |a: [f64; 2], b: [f64; 2], n: usize| -> Vec<[f64; 2]> {
            (0..=n).map(|i| { let t = i as f64 / n as f64; [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])] }).collect()
        };
        let lines = [straight([-300.0, 0.0], [300.0, 0.0], 300), straight([-24.0, 0.5], [0.0, 3.0], 12),
                     straight([0.0, 3.0], [130.0, 60.0], 60), straight([0.0, 3.0], [140.0, 30.0], 60)];
        let mut off = vec![0];
        for l in &lines { off.push(off[off.len() - 1] + l.len()); }
        let parts = Parts { pts: lines.concat(), off: off.clone() };
        let mut base = vec![0.0; off[4]];
        for (i, v) in base[..off[1]].iter_mut().enumerate() { *v = (6.0 - 0.05 * ((i as f64 * 2.0 - 300.0).abs() - 40.0).max(0.0)).max(0.0); }
        let over = BTreeMap::from([(3usize, vec![(40.0, 8.0, 5.0)])]);
        let run = |decks: &[bool]| { let mut z = base.clone(); branches(&parts, &mut z, decks, &over, &[0.05; 4]); z };
        let z = run(&[true; 4]);
        let part = |p: usize| &z[off[p]..off[p + 1]];
        assert_eq!(part(0), &base[..off[1]], "the viaduct stays");
        assert!((part(1)[0] - 6.0).abs() < 1e-9, "the crossover leaves at its height: {}", part(1)[0]);
        assert_eq!((part(1)[12], part(2)[0]), (part(3)[0], part(3)[0]), "one height at the joint");
        assert!(part(3)[0] > 4.7, "{:?}", part(3));
        assert!(part(3)[60].abs() < 1e-9 && part(2)[60].abs() < 1e-9, "the ground's where they come down");
        let last = part(3).windows(2).fold(0.0f64, |m, w| m.max((w[1] - w[0]).abs()));
        assert!(last < 0.13, "no step: {last} {:?}", part(3));
        assert!(part(3)[18] > 3.0, "over the street: {}", part(3)[18]);
        // (the shorter bridge of a track beside the viaduct, its track going on at both ends, keeps its own height)
        let twin = [lines[0].clone(), straight([-50.0, 3.5], [50.0, 3.5], 50), straight([50.0, 3.5], [90.0, 3.5], 20),
                    straight([-90.0, 3.5], [-50.0, 3.5], 20)];
        let mut o2 = vec![0];
        for l in &twin { o2.push(o2[o2.len() - 1] + l.len()); }
        let two = Parts { pts: twin.concat(), off: o2.clone() };
        let mut flat = vec![0.0; o2[4]];
        flat[..off[1]].copy_from_slice(&base[..off[1]]);
        let kept = flat.clone();
        branches(&two, &mut flat, &[true, true, false, false], &BTreeMap::new(), &[0.05; 4]);
        assert_eq!(flat, kept, "a bridge beside it");
        assert_eq!(run(&[true, false, false, false]), base, "tracks on the ground are not decks");
        assert_eq!(run(&[false, true, true, true]), base, "nor is there anything to leave");
    }

    /// A branch that leaves a branch in its middle goes with it, and what comes out does not depend on the order of the parts.
    #[test]
    fn a_branch_of_a_branch_goes_with_it() {
        let straight = |a: [f64; 2], b: [f64; 2], n: usize| -> Vec<[f64; 2]> {
            (0..=n).map(|i| { let t = i as f64 / n as f64; [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])] }).collect()
        };
        // (0: the viaduct, 6 m up; 1: leaves it; 2: leaves 1 half way)
        let lines = [straight([-300.0, 0.0], [300.0, 0.0], 300), straight([0.0, 0.0], [240.0, 40.0], 120),
                     straight([120.0, 20.0], [220.0, 50.0], 50)];
        let run = |order: [usize; 3]| {
            let mut off = vec![0];
            for &p in &order { off.push(off[off.len() - 1] + lines[p].len()); }
            let parts = Parts { pts: order.iter().flat_map(|&p| lines[p].clone()).collect(), off: off.clone() };
            let mut z: Vec<f64> = order.iter().flat_map(|&p| vec![if p == 0 { 6.0 } else { 0.0 }; lines[p].len()]).collect();
            branches(&parts, &mut z, &[true; 3], &BTreeMap::new(), &[0.02; 3]);
            let of = |p: usize| { let k = order.iter().position(|&q| q == p).unwrap(); z[off[k]..off[k + 1]].to_vec() };
            [of(0), of(1), of(2)]
        };
        let z = run([0, 1, 2]);
        assert!((z[1][0] - 6.0).abs() < 1e-9 && z[1][60] > 0.5, "{:?}", z[1]);
        assert!((z[2][0] - z[1][60]).abs() < 0.05, "one height where the second leaves the first: {} {}", z[2][0], z[1][60]);
        for o in [[0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]] { assert_eq!(run(o), z, "{o:?}"); }
    }

    /// A crossover from a long viaduct into a branch of a shorter one waits for that branch.
    #[test]
    fn a_crossover_waits_for_the_branch_it_leaves() {
        let straight = |a: [f64; 2], b: [f64; 2], n: usize| -> Vec<[f64; 2]> {
            (0..=n).map(|i| { let t = i as f64 / n as f64; [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])] }).collect()
        };
        // (600 m at 0 m; 400 m, 6 m up; the branch of the second; the crossover between the first and that branch)
        let lines = [straight([-300.0, 60.0], [300.0, 60.0], 300), straight([-200.0, 0.0], [200.0, 0.0], 200),
                     straight([0.0, 0.0], [240.0, 30.0], 120), straight([120.0, 15.0], [250.0, 60.0], 65)];
        let mut off = vec![0];
        for l in &lines { off.push(off[off.len() - 1] + l.len()); }
        let parts = Parts { pts: lines.concat(), off: off.clone() };
        let mut z = vec![0.0; off[4]];
        for v in &mut z[off[1]..off[2]] { *v = 6.0; }
        branches(&parts, &mut z, &[true; 4], &BTreeMap::new(), &[0.02; 4]);
        assert!(z[off[2] + 60] > 0.5 && (z[off[3]] - z[off[2] + 60]).abs() < 0.05, "{} {}", z[off[2] + 60], z[off[3]]);
    }

    fn line(n: usize) -> Vec<f64> { (0..n).map(|i| 2.0 * i as f64).collect() }

    #[test]
    fn a_long_deck_clears_the_road_under_it() {
        let s = line(301);
        let z = room(&s, &vec![0.0; 301], &[(300.0, 15.0, 5.0)], 0.02);
        assert_eq!((z[0], z[300]), (0.0, 0.0));
        assert!(z[143..=157].iter().all(|&v| (v - 5.0).abs() < 1e-9), "{:?}", &z[140..160]);
        assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() <= 0.04 + 1e-9));
    }

    #[test]
    fn a_short_deck_rises_no_more_than_its_grade_from_its_ends() {
        let s = line(11);
        let z = room(&s, &[0.0; 11], &[(10.0, 6.0, 5.8)], 0.02);
        assert_eq!((z[0], z[10]), (0.0, 0.0));
        assert!((z[5] - 0.2).abs() < 1e-9);
        // clear already, and no road's height known: as it was
        assert_eq!(room(&s, &[9.0; 11], &[(10.0, 6.0, 5.8)], 0.02), vec![9.0; 11]);
        assert_eq!(room(&s, &[0.0; 11], &[(10.0, 6.0, f64::NAN)], 0.02), vec![0.0; 11]);
    }

    #[test]
    fn crossings_are_found_once_with_the_road_beside_them() {
        let parts = Parts { pts: vec![[0.0, 0.0], [50.0, 0.0], [100.0, 0.0], [0.0, 5.0], [100.0, 5.0]], off: vec![0, 3, 5] };
        let ways = Parts { pts: vec![[50.0, -30.0], [50.0, 0.0], [50.0, 6.0]], off: vec![0, 3] };
        let got = overs(&parts, &[BRIDGE, GROUND], &ways, &[4.0], 1.0, 12.0);
        assert_eq!(got.len(), 1);
        assert_eq!((got[0].part, got[0].arc, got[0].reach), (0, 50.0, 5.0));
        assert_eq!(got[0].at, [[50.0, 0.0], [50.0, -12.0], [50.0, 6.0]]);
    }

    /// The boxes leave no crossing out and change none, nor their order: the same as every pair of segments worked out.
    #[test]
    fn crossings_by_boxes_are_those_of_every_pair() {
        fn every(parts: &Parts, kinds: &[u8], roads: &Parts, half: &[f64], margin: f64, out: f64) -> Vec<Over> {
            let mut got = Vec::new();
            for p in (0..parts.n()).filter(|&p| kinds[p] == BRIDGE) {
                for r in 0..roads.n() {
                    let (xy, w, mut s) = (parts.xy(p), roads.xy(r), 0.0f64);
                    for i in 1..xy.len() {
                        let (a, u) = (xy[i - 1], [xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]]);
                        let lu = u[0].dhypot(u[1]);
                        for j in 1..w.len() {
                            let (c, v) = (w[j - 1], [w[j][0] - w[j - 1][0], w[j][1] - w[j - 1][1]]);
                            let (den, lv) = (u[0] * v[1] - u[1] * v[0], v[0].dhypot(v[1]));
                            if den == 0.0 || lu == 0.0 || lv == 0.0 { continue; }
                            let e = [c[0] - a[0], c[1] - a[1]];
                            let (t, q) = ((e[0] * v[1] - e[1] * v[0]) / den, (e[0] * u[1] - e[1] * u[0]) / den);
                            if !((0.0..1.0).contains(&t) && (0.0..1.0).contains(&q)) { continue; }
                            let sin = den.abs() / (lu * lv);
                            let at = [c[0] + v[0] * q, c[1] + v[1] * q];
                            got.push(Over { part: p, arc: s + lu * t,
                                            reach: (half[r] + margin) / if sin > OVER_SIN_MIN { sin } else { OVER_SIN_MIN },
                                            at: [at, along(w, j - 1, at, out, true), along(w, j - 1, at, out, false)] });
                        }
                        s += lu;
                    }
                }
            }
            got
        }
        let mut seed = 7u64;
        let mut next = |m: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 33) as f64 / (1u64 << 31) as f64 * m
        };
        // (winding decks of 2 m steps, 1 to 300 points, and roads of a few points; some of them along a deck, on its points)
        let mut lines = |n: usize, most: f64, step: f64, on: &[[f64; 2]]| {
            let (mut pts, mut off) = (Vec::new(), vec![0]);
            for k in 0..n {
                let (mut at, mut way) = ([next(400.0), next(400.0)], next(6.28));
                if k % 5 == 0 && !on.is_empty() { at = on[next(on.len() as f64) as usize]; }
                for _ in 0..1 + next(most) as usize {
                    pts.push(at);
                    way += next(0.6) - 0.3;
                    at = [at[0] + step * way.dcos(), at[1] + step * way.dsin()];
                }
                off.push(pts.len());
            }
            Parts { pts, off }
        };
        let mut found = 0;
        for _ in 0..20 {
            let decks = lines(12, 300.0, 2.0, &[]);
            let roads = lines(60, 12.0, 25.0, &decks.pts);
            let kinds: Vec<u8> = (0..12).map(|k| if k % 4 == 3 { GROUND } else { BRIDGE }).collect();
            let rows = |v: Vec<Over>| v.iter().map(|o| (o.part, o.arc, o.reach, o.at)).collect::<Vec<_>>();
            let want = rows(every(&decks, &kinds, &roads, &[4.0; 60], 1.0, 12.0));
            found += want.len();
            assert_eq!(rows(overs(&decks, &kinds, &roads, &[4.0; 60], 1.0, 12.0)), want);
        }
        assert!(found > 1000, "{found}");
    }
}
