//! Power plants (earthfast 663): the plant index's box query, a mapped cooling tower's / chimney's dimensions and its
//! shell mesh for the building pipeline, and the generic plant kit for plants nothing of which is mapped.
//!
//! The generic layout is devo343's Earth Power Plants add-on's `M.layout` (used with the author's permission,
//! 2026-11-27), ported from Lua with its seeded Park-Miller stream in integer arithmetic and every angle through the
//! libm crate, so a plant's kit is the same on Linux, Windows and ARM. Its pylons are left out: the server's power
//! lines draw the real ones.

mod stream;

use numpy::{IntoPyArray, PyArray3, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// Indices of the index's rows in the box [la0, la1] x [lo0, lo1] (1e-6 degree integers, inclusive; lo0 > lo1 wraps
/// the antimeridian). lat must be sorted ascending. rank (optional): the rows are ordered by it, largest first (NaN
/// last), ties by index, and cut to max; without it they come in index order, cut to max.
#[pyfunction]
#[pyo3(signature = (lat, lon, la0, lo0, la1, lo1, rank=None, max=usize::MAX))]
pub fn pp_box(lat: PyReadonlyArray1<'_, i32>, lon: PyReadonlyArray1<'_, i32>, la0: i32, lo0: i32, la1: i32, lo1: i32,
              rank: Option<PyReadonlyArray1<'_, f32>>, max: usize) -> PyResult<Vec<u32>> {
    let lat = lat.as_slice()?;
    let lon = lon.as_slice()?;
    if lat.len() != lon.len() {
        return Err(PyValueError::new_err("pp_box: lat and lon of different lengths"));
    }
    let i0 = lat.partition_point(|&v| v < la0);
    let i1 = lat.partition_point(|&v| v <= la1);
    let wrap = lo0 > lo1;
    let mut out: Vec<u32> = (i0..i1.max(i0))
        .filter(|&i| { let o = lon[i]; if wrap { o >= lo0 || o <= lo1 } else { o >= lo0 && o <= lo1 } })
        .map(|i| i as u32)
        .collect();
    if let Some(r) = rank {
        let r = r.as_slice()?;
        if r.len() != lat.len() {
            return Err(PyValueError::new_err("pp_box: rank of another length"));
        }
        let key = |i: u32| { let v = r[i as usize]; if v.is_nan() { f32::NEG_INFINITY } else { v } };
        out.sort_by(|&a, &b| key(b).partial_cmp(&key(a)).unwrap_or(std::cmp::Ordering::Equal).then(a.cmp(&b)));
    }
    out.truncate(max);
    Ok(out)
}

// --- mapped towers and chimneys ---------------------------------------------------------------------------------------

/// The add-on's real-structure rules (M.REAL), as the building pipeline applies them to a mapped footprint.
const TOWER_D: (f64, f64) = (30.0, 260.0);      // m across: a natural-draft cooling tower's footprint (with its basin)
const TOWER_ROUND: f64 = 0.8;                   // 4 pi A / P^2 at least
const TOWER_H_PER_D: f64 = 1.25;                // an unmapped height: this x the base (Drax: 114 m on ~91 m)
const TOWER_H: (f64, f64) = (40.0, 210.0);
const TOWER_RATIO: (f64, f64) = (0.6, 2.4);     // a mapped height outside this x the base: not a hyperbolic tower
const STACK_D: (f64, f64) = (1.5, 40.0);
const STACK_H_PER_D: f64 = 8.0;                 // an unmapped height: modest (a guess never gets the aviation bands)
const STACK_H: (f64, f64) = (25.0, 45.0);
const STACK_MIN_H: f64 = 8.0;                   // a mapped height under this: no chimney (a house's, a typo)

fn clamp(x: f64, a: f64, b: f64) -> f64 { if x < a { a } else if x > b { b } else { x } }

/// A mapped structure's shape: kind 0 (cooling tower) / 1 (chimney); d: its footprint's diameter (m), circ its
/// roundness, h its mapped height (NaN: none). -> (kind, height, r_base, r_throat, z_throat share, r_top) or None
/// where the footprint is no such structure (a mechanical-draft cell bank, a square block: left as a building).
#[pyfunction]
pub fn pp_structure(kind: u8, d: f64, circ: f64, h: f64) -> Option<(u8, f64, f64, f64, f64, f64)> {
    match kind {
        0 => {
            if !(d >= TOWER_D.0 && d <= TOWER_D.1) || circ < TOWER_ROUND {
                return None;
            }
            let h = if h.is_finite() && h > 0.0 {
                if h < TOWER_RATIO.0 * d || h > TOWER_RATIO.1 * d { return None; }
                h
            } else {
                clamp(TOWER_H_PER_D * d, TOWER_H.0, TOWER_H.1)
            };
            // (a footprint wider than the tower its height allows maps the basin round it too: Cattenom's 165 m
            // towers on 208-216 m cadastre rings, plain 165 m drums in game 2026-11-27; the shell's base is then the
            // height's, centred in it)
            let rb = d.min(h / TOWER_H_PER_D) / 2.0;
            // (the add-on's tower: base 57, top 38.1 of 150 m: the throat at ~0.8 of the height, ~0.6 of the base)
            Some((0, h, rb, rb * 0.6, 0.78, rb * 0.668))
        }
        1 => {
            if !(d >= STACK_D.0 && d <= STACK_D.1) {
                return None;
            }
            if h.is_finite() && h > 0.0 && h < STACK_MIN_H {
                return None;
            }
            let h = if h.is_finite() && h > 0.0 { h } else { clamp(STACK_H_PER_D * d, STACK_H.0, STACK_H.1) };
            let rb = d / 2.0;
            Some((1, h, rb, rb, 0.5, rb * if h >= 80.0 { 0.7 } else { 0.85 }))
        }
        _ => None,
    }
}

/// The radius of a natural-draft tower's hyperbolic shell at share s of its height: r^2 = a^2 + b^2 (z - zt)^2
/// through (0, r_base), (zt, r_throat), (1, r_top) (the lower and upper hyperbolas meet at the throat).
fn tower_r(s: f64, rb: f64, rt: f64, zt: f64, rtop: f64) -> f64 {
    let (r_end, span) = if s <= zt { (rb, zt) } else { (rtop, 1.0 - zt) };
    let u = (s - zt) / span;
    let k = r_end * r_end - rt * rt;
    (rt * rt + k * u * u).sqrt()
}

/// The shell of a mapped cooling tower (kind 0: hyperbolic, open at the top, an inner wall, a dark rim) or chimney
/// (kind 1: a tapered drum, red-and-white bands at the top on tall ones, a lid) at (cx, cy) from z0, height h:
/// (quads (n, 4, 3), uvs (n, 4, 2), per-quad material slot (n,): 0 the main concrete, 1 the bands / rim, 2 the
/// inside). segs: the ring's corners; uv_m: metres per texture repeat. Pure: the same IEEE operations everywhere.
#[pyfunction]
#[pyo3(signature = (kind, cx, cy, z0, h, rb, rt, zt, rtop, segs=32, uv_m=8.0, bands=true))]
pub fn pp_shell<'py>(py: Python<'py>, kind: u8, cx: f64, cy: f64, z0: f64, h: f64, rb: f64, rt: f64, zt: f64,
                     rtop: f64, segs: usize, uv_m: f64, bands: bool)
                     -> PyResult<(Bound<'py, PyArray3<f64>>, Bound<'py, PyArray3<f64>>, Bound<'py, numpy::PyArray1<i64>>)> {
    if !(h > 0.0 && rb > 0.0 && segs >= 6 && segs <= 256 && uv_m > 0.0) {
        return Err(PyValueError::new_err("pp_shell: a positive height and radius, 6-256 corners"));
    }
    // levels: (share of the height, radius, slot of the quads above it)
    let mut lv: Vec<(f64, f64, i64)> = Vec::new();
    if kind == 0 {
        // 14 levels and the throat itself (the waist's narrowest ring drawn where it is)
        let n = 14usize;
        let mut ss: Vec<f64> = (0..=n).map(|k| k as f64 / n as f64).collect();
        if zt > 0.0 && zt < 1.0 && ss.iter().all(|&s| (s - zt).abs() > 1e-9) {
            ss.push(zt);
            ss.sort_by(|a, b| a.partial_cmp(b).unwrap());
        }
        for s in ss {
            lv.push((s, tower_r(s, rb, rt, zt, rtop), 0));
        }
    } else {
        // a drum tapering from rb to rtop; tall chimneys: bands over the top fifth (aviation marking), 3 red / 2 white
        let banded = bands && h >= 80.0;
        let mut steps: Vec<f64> = vec![0.0, 0.2, 0.4, 0.6, 0.8];
        if banded {
            for k in 1..5 { steps.push(0.8 + 0.04 * k as f64); }
        }
        steps.push(1.0);
        for (i, &t) in steps.iter().enumerate() {
            let slot = if banded && t >= 0.8 && t < 1.0 && i % 2 == 0 { 1 } else { 0 };
            lv.push((t, rb + (rtop - rb) * t, slot));
        }
    }
    let mut q: Vec<f64> = Vec::new();
    let mut uv: Vec<f64> = Vec::new();
    let mut slot: Vec<i64> = Vec::new();
    let tau = std::f64::consts::PI * 2.0;
    let ring: Vec<(f64, f64)> = (0..=segs).map(|i| {
        let a = tau * (i % segs) as f64 / segs as f64;
        (libm::cos(a), libm::sin(a))
    }).collect();
    let perim_u = |r: f64, i: usize| tau * r * (i as f64 / segs as f64) / uv_m;
    let mut push = |pts: [[f64; 3]; 4], uvs: [[f64; 2]; 4], s: i64| {
        for p in pts { q.extend_from_slice(&p); }
        for t in uvs { uv.extend_from_slice(&t); }
        slot.push(s);
    };
    // outer wall (and, for a tower, the inner wall facing in, a little thinner)
    for w in 0..(if kind == 0 { 2 } else { 1 }) {
        let inner = w == 1;
        let off = if inner { -(0.35_f64.min(0.01 * rb)) } else { 0.0 };
        for k in 0..lv.len() - 1 {
            let (s0, r0, sl) = lv[k];
            let (s1, r1, _) = lv[k + 1];
            let (r0, r1) = (r0 + off, r1 + off);
            let (za, zb) = (z0 + s0 * h, z0 + s1 * h);
            for i in 0..segs {
                let (c0, n0) = ring[i];
                let (c1, n1) = ring[i + 1];
                let a = [cx + r0 * c0, cy + r0 * n0, za];
                let b = [cx + r0 * c1, cy + r0 * n1, za];
                let c = [cx + r1 * c1, cy + r1 * n1, zb];
                let d = [cx + r1 * c0, cy + r1 * n0, zb];
                let ua = [perim_u(r0, i), za / uv_m];
                let ub = [perim_u(r0, i + 1), za / uv_m];
                let uc = [perim_u(r1, i + 1), zb / uv_m];
                let ud = [perim_u(r1, i), zb / uv_m];
                if inner {
                    push([b, a, d, c], [ub, ua, ud, uc], 2);
                } else {
                    push([a, b, c, d], [ua, ub, uc, ud], sl);
                }
            }
        }
    }
    let ztop = z0 + h;
    let (_, rtop_drawn, _) = *lv.last().unwrap();
    if kind == 0 {
        // the rim: a ring between the outer and the inner wall at the top
        let rin = rtop_drawn - 0.35_f64.min(0.01 * rb);
        for i in 0..segs {
            let (c0, n0) = ring[i];
            let (c1, n1) = ring[i + 1];
            push([[cx + rin * c0, cy + rin * n0, ztop], [cx + rin * c1, cy + rin * n1, ztop],
                  [cx + rtop_drawn * c1, cy + rtop_drawn * n1, ztop], [cx + rtop_drawn * c0, cy + rtop_drawn * n0, ztop]],
                 [[0.0, 0.0], [1.0, 0.0], [1.0, 0.1], [0.0, 0.1]], 1);
        }
    } else {
        // the lid: a dark ring round a flue (degenerate quads to the centre)
        for i in 0..segs {
            let (c0, n0) = ring[i];
            let (c1, n1) = ring[i + 1];
            let ri = rtop_drawn * 0.75;
            push([[cx + ri * c0, cy + ri * n0, ztop], [cx + ri * c1, cy + ri * n1, ztop],
                  [cx + rtop_drawn * c1, cy + rtop_drawn * n1, ztop], [cx + rtop_drawn * c0, cy + rtop_drawn * n0, ztop]],
                 [[0.0, 0.0], [1.0, 0.0], [1.0, 0.1], [0.0, 0.1]], 1);
            push([[cx, cy, ztop - 0.5], [cx, cy, ztop - 0.5], [cx + ri * c1, cy + ri * n1, ztop],
                  [cx + ri * c0, cy + ri * n0, ztop]], [[0.5, 0.5], [0.5, 0.5], [1.0, 0.0], [0.0, 0.0]], 2);
        }
    }
    let n = slot.len();
    let qa = numpy::ndarray::Array3::from_shape_vec((n, 4, 3), q).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let ua = numpy::ndarray::Array3::from_shape_vec((n, 4, 2), uv).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((qa.into_pyarray(py), ua.into_pyarray(py), slot.into_pyarray(py)))
}

// --- the generic plant kit --------------------------------------------------------------------------------------------

/// The add-on's seeded stream: Park-Miller (16807) in integers, f = (s - 1) / 2147483646.
struct Rng(i64);

impl Rng {
    fn new(seed: u64) -> Rng {
        let mut s = (seed % 2147483647) as i64;
        if s <= 0 { s += 2147483646; }
        Rng(s)
    }
    fn f(&mut self) -> f64 {
        self.0 = (self.0 * 16807) % 2147483647;
        (self.0 - 1) as f64 / 2147483646.0
    }
    fn r(&mut self, a: f64, b: f64) -> f64 { a + (b - a) * self.f() }
}

fn round_half_up(x: f64) -> f64 { (x + 0.5).floor() }

const TOWER_SHAPE_H: f64 = 150.0;
const TOWER_SHAPE_BASE: f64 = 57.0;
const TOWER_SHAPE_TOP: f64 = 38.1;
const STACK_SHAPE_H: f64 = 200.0;
const STACK_SHAPE_TOP: f64 = 5.5;
const CELLS_H: f64 = 20.0;

struct Kit {
    solids: Vec<(String, f64, f64, f64, f64, f64, f64, f64)>,    // shape, x, y, z, yaw deg, sx, sy, sz
    sources: Vec<(String, f64, f64, f64, f64)>,                  // kind (tower / stack / cells), x, y, z mouth, r
    lights: Vec<(f64, f64, f64)>,
}

impl Kit {
    fn solid(&mut self, shape: &str, x: f64, y: f64, sx: f64, sy: f64, sz: f64, yaw: f64) {
        self.solids.push((shape.to_string(), x, y, 0.0, yaw, sx, sy, sz));
    }
}

fn deg(dx: f64, dy: f64) -> f64 { libm::atan2(dy, dx) * 180.0 / std::f64::consts::PI }

/// The generic kit of a plant (fuel 'C' 'N' 'G' 'O' 'B' 'T', mw, closed, its towers demolished) in its own frame (x
/// along the site's axis, y across, metres; z over its ground): (solids [(shape, x, y, z, yaw deg, sx, sy, sz)],
/// plume sources [(kind, x, y, z of the mouth, mouth radius)], aviation lights [(x, y, z)], reach m, site yaw deg).
/// Shapes are the add-on's names without the "epp_" prefix ("tower", "hall", ...); a closed plant has no sources.
#[pyfunction]
pub fn pp_layout(seed: u64, fuel: &str, mw: f64, closed: bool, towers_gone: bool)
                 -> (Vec<(String, f64, f64, f64, f64, f64, f64, f64)>, Vec<(String, f64, f64, f64, f64)>,
                     Vec<(f64, f64, f64)>, f64, f64) {
    let mut r = Rng::new(seed);
    let mw = if mw.is_finite() && mw > 0.0 { mw } else { 500.0 };
    let mut k = Kit { solids: Vec::new(), sources: Vec::new(), lights: Vec::new() };
    let rad = std::f64::consts::PI / 180.0;

    let towers = |k: &mut Kit, r: &mut Rng, n: i64, hh: f64, y0: f64| -> f64 {
        if towers_gone { return y0; }
        let ts = hh / TOWER_SHAPE_H;
        let rb = TOWER_SHAPE_BASE * ts;
        let y = y0 - rb;
        let gap = 2.45 * rb;
        for i in 1..=n {
            let x = (i as f64 - (n as f64 + 1.0) / 2.0) * gap + r.r(-8.0, 8.0);
            let yy = y + r.r(-10.0, 10.0);
            let yaw = r.r(0.0, 360.0);
            k.solid("tower", x, yy, ts, ts, ts, yaw);
            if !closed { k.sources.push(("tower".into(), x, yy, hh + 1.5 * ts, TOWER_SHAPE_TOP * ts)); }
            let rt = TOWER_SHAPE_TOP * ts;
            for j in 0..3 {
                let a = (j as f64 * 120.0 + 30.0) * rad;
                k.lights.push((x + rt * libm::cos(a), yy + rt * libm::sin(a), hh + 2.5 * ts));
            }
        }
        y - rb
    };
    let stacks = |k: &mut Kit, n: i64, hh: f64, y: f64, x0: f64, smoke: bool| -> Vec<f64> {
        let ss = hh / STACK_SHAPE_H;
        let mut xs = Vec::new();
        for i in 1..=n {
            let x = x0 + (i as f64 - (n as f64 + 1.0) / 2.0) * 55.0;
            k.solid("stack", x, y, ss, ss, ss, 0.0);
            if smoke && !closed { k.sources.push(("stack".into(), x, y, hh + 2.4 * ss, STACK_SHAPE_TOP * ss)); }
            k.lights.push((x, y, hh + 3.5 * ss));
            xs.push(x);
        }
        xs
    };
    let cells = |k: &mut Kit, n: i64, y0: f64, scale: f64| -> f64 {
        for i in 1..=n {
            let y = y0 - (i - 1) as f64 * 42.0;
            k.solid("cells", 0.0, y, 1.0, 1.0, 1.0, 0.0);
            if !closed {
                k.sources.push(("cells".into(), -27.0, y, CELLS_H + 0.5, 34.0 * scale));
                k.sources.push(("cells".into(), 27.0, y, CELLS_H + 0.5, 34.0 * scale));
            }
        }
        y0 - (n - 1) as f64 * 42.0 - 11.0
    };
    let span = |k: &mut Kit, shape: &str, x0: f64, y0: f64, x1: f64, y1: f64, len: f64| {
        let d = ((x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0)).sqrt();
        if d >= 1.0 { k.solid(shape, x0, y0, d / len, 1.0, 1.0, deg(x1 - x0, y1 - y0)); }
    };
    let clampi = |x: f64, a: i64, b: i64| -> i64 { (round_half_up(x) as i64).clamp(a, b) };

    match fuel {
        "N" => {
            let units = clampi(mw / 1100.0, 1, 6);
            let hall_x = (units as f64 * 120.0 / 160.0).max(1.0);
            k.solid("hall", 0.0, -20.0, hall_x, 1.0, 1.0, 0.0);
            for i in 1..=units { k.solid("dome", (i as f64 - (units as f64 + 1.0) / 2.0) * 120.0, 62.0, 1.0, 1.0, 1.0, 180.0); }
            k.solid("aux", -80.0 * hall_x - 50.0, 20.0, 1.0, 1.0, 1.0, 90.0);
            k.solid("aux", (units as f64 / 2.0) * 120.0 + 30.0, 70.0, 1.0, 1.0, 1.0, 0.0);
            stacks(&mut k, 1, 110.0, 140.0, 40.0, false);
            towers(&mut k, &mut r, units.clamp(1, 4), clamp(150.0 + mw / 200.0, 160.0, 195.0), -20.0 - 36.5 - 40.0);
            k.solid("switchyard", 80.0 * hall_x + 120.0, -10.0, 1.0, 1.0, 1.0, 0.0);
        }
        "C" | "O" => {
            let coal = fuel == "C";
            let boilers = clampi(mw / 600.0, 1, 6);
            let hall_x = (boilers as f64 * 80.0 / 160.0).max(1.0);
            k.solid("hall", 0.0, 0.0, hall_x, 1.0, 1.0, 0.0);
            let mut bx = Vec::new();
            for i in 1..=boilers {
                let x = (i as f64 - (boilers as f64 + 1.0) / 2.0) * 80.0;
                bx.push(x);
                k.solid("boiler", x, 55.0, 1.0, 1.0, 1.0, 0.0);
                k.solid("esp", x, 107.5, 1.0, 1.0, 1.0, 0.0);
            }
            let n_s = if mw > 1800.0 { 2 } else { 1 };
            let xs = stacks(&mut k, n_s, if coal { clamp(150.0 + mw / 30.0, 150.0, 260.0) } else { 170.0 }, 185.0, 0.0, true);
            for &b in &bx {
                let mut best = xs[0];
                for &x in &xs { if (x - b).abs() < (best - b).abs() { best = x; } }
                span(&mut k, "duct", b, 124.5, best, 185.0 - 9.0, 1.0);
            }
            if coal && mw >= 600.0 { k.solid("fgd", xs[xs.len() - 1] + 75.0, 160.0, 1.0, 1.0, 1.0, 0.0); }
            k.solid("aux", -80.0 * hall_x - 50.0, 10.0, 1.0, 1.0, 1.0, 90.0);
            if coal {
                let cs = clamp(mw / 1500.0, 0.6, 1.6);
                let yy = 185.0 + 40.0 + 45.0 * cs + 20.0;
                let yx = r.r(-40.0, 40.0);
                k.solid("coalyard", yx, yy, cs, cs, 1.0, 0.0);
                span(&mut k, "conveyor", yx, yy - 45.0 * cs + 5.0, bx[0] - 37.0, 70.0, 150.0);
            } else {
                for j in 1..=3 { k.solid("tank", (j as f64 - 2.0) * 62.0, 255.0, 1.0, 1.0, 1.0, 0.0); }
            }
            let n_t = if coal { clampi(mw / 900.0, 1, 4) } else { 1 };
            towers(&mut k, &mut r, n_t, if coal { clamp(110.0 + mw / 40.0, 120.0, 180.0) } else { 115.0 }, -36.5 - 40.0);
            k.solid("switchyard", 80.0 * hall_x + 125.0, -10.0, 1.0, 1.0, 1.0, 0.0);
        }
        "G" => {
            let units = clampi(mw / 450.0, 1, 6);
            let hall_x = (units as f64 * 48.0 / 160.0).max(0.6);
            k.solid("hall", 0.0, 0.0, hall_x, 0.8, 0.7, 0.0);
            for i in 1..=units {
                let x = (i as f64 - (units as f64 + 1.0) / 2.0) * 48.0;
                k.solid("hrsg", x, 45.0, 1.0, 1.0, 1.0, 0.0);
                k.solid("stack", x, 72.0, 0.32, 0.32, 0.32, 0.0);
                if !closed { k.sources.push(("stack".into(), x, 72.0, 64.8, 2.3)); }
            }
            let n = ((units as f64) / 2.0).ceil() as i64;
            cells(&mut k, n.clamp(1, 3), -110.0, 0.5);
            k.solid("switchyard", 80.0 * hall_x + 100.0, 20.0, 1.0, 1.0, 1.0, 0.0);
        }
        "B" => {
            k.solid("hall", 0.0, 0.0, 0.6, 0.8, 0.8, 0.0);
            k.solid("boiler", 0.0, 45.0, 0.8, 0.8, 0.7, 0.0);
            k.solid("esp", 0.0, 90.0, 0.7, 0.7, 0.7, 0.0);
            stacks(&mut k, 1, 120.0, 130.0, 0.0, true);
            cells(&mut k, 1, -90.0, 0.45);
            k.solid("switchyard", 110.0, 0.0, 1.0, 1.0, 1.0, 0.0);
        }
        _ => {
            k.solid("hall", 0.0, 0.0, 0.5, 0.7, 0.5, 0.0);
            k.solid("aux", 0.0, 50.0, 1.0, 1.0, 1.0, 0.0);
            cells(&mut k, clampi(mw / 60.0, 1, 4), -80.0, 0.65);
            k.solid("switchyard", 100.0, 10.0, 1.0, 1.0, 1.0, 0.0);
        }
    }
    let mut rmax: f64 = 0.0;
    for (shape, x, y, _z, _yaw, sx, _sy, _sz) in &k.solids {
        let ext = match shape.as_str() {
            "tower" => TOWER_SHAPE_BASE * sx,
            "coalyard" => 110.0 * sx,
            "hall" => 80.0 * sx,
            "switchyard" => 65.0,
            "conveyor" | "duct" => 0.0,
            _ => 60.0,
        };
        rmax = rmax.max((x * x + y * y).sqrt() + ext);
    }
    let yaw = r.r(0.0, 360.0);
    (k.solids, k.sources, k.lights, rmax, yaw)
}

/// A plant's seed: FNV-1a over its key's UTF-8 bytes, 64-bit (the same everywhere).
#[pyfunction]
pub fn pp_seed(key: &str) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in key.as_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    stream::register(m)?;
    m.add_function(wrap_pyfunction!(pp_box, m)?)?;
    m.add_function(wrap_pyfunction!(pp_structure, m)?)?;
    m.add_function(wrap_pyfunction!(pp_shell, m)?)?;
    m.add_function(wrap_pyfunction!(pp_layout, m)?)?;
    m.add_function(wrap_pyfunction!(pp_seed, m)?)?;
    Ok(())
}
