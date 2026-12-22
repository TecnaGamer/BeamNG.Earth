//! Banked country roads (grading.RURAL_*, BNE_RURAL_BANK): the real road's own cross slope read off the
//! elevation where it shows the roads (lidar), in three steps around the elevation read (grading.plan_roads):
//!
//! - rural_bench_points: where to read. Each part's samples (the road going on past its ends included) every
//!   `every`-th one, the line across it (its normal, numpy.gradient's) out to the reach's end either side, the two
//!   ends in the frame's geodetic places (lib.rs e2g_one, geodesy.Frame.enu_to_geodetic's maths) and the reads
//!   between them in proportion (within 0.05 mm of their own conversions: 2 of them a point, not one a read).
//! - rural_bench_lean: the strips' slopes (grading.bench_lean): for every point the most level straight strip across
//!   it that a carriageway could be, or NaN where none shows; each reading stands for the samples up to the next.
//! - rural_lean: one part's lean from those (grading.rural_lean): clipped, a median and a Gaussian along the road
//!   (lib.rs median_core / smooth_core), the samples past the part's ends dropped, faded level at its free ends.
//!
//! Every sum runs in one fixed order and no platform maths is used (dm.rs hypot only), so a camber is the same bits on
//! every platform (GitHub #1169; PR #1528's review: Linux, Windows and ARM byte-identical); no numpy in the decisions.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

/// grading.RURAL_BENCH_* as the kernels take them (the Python constants stay the one place they are set).
#[derive(Clone, Copy, FromPyObject)]
#[pyo3(from_item_all)]
struct Bench {
    band_m: f64,
    reach_m: f64,
    hill_m: f64,
    rms_m: f64,
    slope_max: f64,
    rough: f64,
    off: f64,
    flat: f64,
    apart: f64,
}

/// grading.RURAL_LEAN_* and RURAL_BANK_FADE_M.
#[derive(Clone, Copy, FromPyObject)]
#[pyo3(from_item_all)]
struct Lean {
    median_m: f64,
    sigma_m: f64,
    max: f64,
    fade_m: f64,
}

fn part_bounds(starts: &[i64], n: usize) -> PyResult<Vec<(usize, usize)>> {
    let mut out = Vec::with_capacity(starts.len().saturating_sub(1));
    for w in starts.windows(2) {
        let (a, b) = (w[0], w[1]);
        if a < 0 || b < a || b as usize > n {
            return Err(PyValueError::new_err("ruralbank: starts must rise within the samples"));
        }
        out.push((a as usize, b as usize));
    }
    Ok(out)
}

fn readings(len: usize, every: usize) -> usize {
    len.div_ceil(every)
}

/// The rows' points: (lat, lon) of each reading's offsets (m, k) flattened, the readings of every part in order: a
/// part's samples q[starts[p]..starts[p + 1]] (its line with the road going on past its ends), every `every`-th one.
#[pyfunction]
fn rural_bench_points<'py>(py: Python<'py>, q: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                           every: usize, offs: PyReadonlyArray1<'py, f64>, origin: PyReadonlyArray1<'py, f64>,
                           rot: PyReadonlyArray2<'py, f64>)
                           -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let (o, r) = crate::frame_of(&origin, &rot)?;
    let q = q.as_array();
    let offs = offs.as_array().to_vec();
    if every == 0 || offs.len() < 2 || q.ncols() < 2 {
        return Err(PyValueError::new_err("rural_bench_points: every >= 1, 2 offsets or more, q (n, 2)"));
    }
    let parts = part_bounds(&starts.as_array().to_vec(), q.nrows())?;
    let k = offs.len();
    let (o0, o1) = (offs[0], offs[k - 1]);
    let t: Vec<f64> = offs.iter().map(|&v| (v - o0) / (o1 - o0)).collect();
    let m: usize = parts.iter().map(|&(a, b)| readings(b - a, every)).sum();
    let xy: Vec<(f64, f64)> = (0..q.nrows()).map(|i| (q[[i, 0]], q[[i, 1]])).collect();
    let (lat, lon) = crate::release(py, m * k * 4, move || {
        let mut lat = Vec::with_capacity(m * k);
        let mut lon = Vec::with_capacity(m * k);
        for &(a, b) in &parts {
            let p = &xy[a..b];
            let n = p.len();
            for i in (0..n).step_by(every) {
                // grading._normals: numpy.gradient along the line (one-sided at its ends), turned left, unit
                let (dx, dy) = if n < 2 {
                    (0.0, 0.0)
                } else if i == 0 {
                    ((p[1].0 - p[0].0) / 1.0, (p[1].1 - p[0].1) / 1.0)
                } else if i == n - 1 {
                    ((p[n - 1].0 - p[n - 2].0) / 1.0, (p[n - 1].1 - p[n - 2].1) / 1.0)
                } else {
                    ((p[i + 1].0 - p[i - 1].0) / 2.0, (p[i + 1].1 - p[i - 1].1) / 2.0)
                };
                let (nx, ny) = if n < 2 {
                    (0.0, 0.0)
                } else {
                    let ln = dx.dhypot(dy).max(1e-9);
                    (-dy / ln, dx / ln)
                };
                let (fx, fy) = (nx * o1, ny * o1);
                let (la0, lo0, _) = crate::e2g_one(p[i].0 - fx, p[i].1 - fy, 0.0, &o, &r);
                let (la1, lo1, _) = crate::e2g_one(p[i].0 + fx, p[i].1 + fy, 0.0, &o, &r);
                for &tv in &t {
                    lat.push(la0 + (la1 - la0) * tv);
                    lon.push(lo0 + (lo1 - lo0) * tv);
                }
            }
        }
        (lat, lon)
    });
    Ok((lat.into_pyarray(py), lon.into_pyarray(py)))
}

/// grading.bench_lean of one row zc (the elevation at offs across a point: the hill's two reads at its ends): the
/// slope of the most level strip a carriageway could be and that strip's height at the row's own middle (the road's
/// line, x = 0: the strip's plane carried on to it), NaN both where none shows.
fn bench_row(zc: &[f64], x: &[f64], at: &[f64], nb: usize, den: f64, b: &Bench, run: &mut [Vec<f64>; 3]) -> (f64, f64) {
    let nx = x.len();
    let nw = nx - nb + 1;
    let mid = zc[nx / 2 + 1];
    // the strips' sums of z, x z and z z, each a difference of running sums across the row (heights from the row's
    // middle sample: metres, not the hundreds above sea level, squared)
    let (mut s0, mut s1, mut s2) = (0.0f64, 0.0f64, 0.0f64);
    for i in 0..nx {
        let z = zc[i + 1] - mid;
        s0 += z;
        s1 += z * x[i];
        s2 += z * z;
        run[0][i] = s0;
        run[1][i] = s1;
        run[2][i] = s2;
    }
    let strip = |r: &[f64], j: usize| if j == 0 { r[nb - 1] } else { r[j + nb - 1] - r[j - 1] };
    let nbf = nb as f64;
    let (mut best, mut bj, mut bsl, mut bz) = (f64::INFINITY, 0usize, f64::NAN, f64::NAN);
    for j in 0..nw {
        let (sz, sxz, szz) = (strip(&run[0], j), strip(&run[1], j), strip(&run[2], j));
        let sl = (sxz - at[j] * sz) / den;
        let rms = ((szz - sz * sz / nbf - sl * sl * den).max(0.0) / nbf).sqrt();
        // (NaN heights: no strip; the first of equals, the strip furthest right)
        if rms <= b.rms_m && sl.abs() <= b.slope_max {
            let cost = sl.abs() + b.rough * rms + b.off * at[j].abs();
            if cost < best {
                best = cost;
                bj = j;
                bsl = sl;
                bz = mid + (sz / nbf - sl * at[j]);
            }
        }
    }
    if !best.is_finite() {
        return (f64::NAN, f64::NAN);
    }
    let hill = (zc[nx + 1] - zc[0]) / (2.0 * b.hill_m);
    // not believed: a steep strip leaning as the land round it does, or at the reach's end (an unreadable land either
    // side, NaN: the strip stands on its own)
    if bsl.abs() > b.flat && ((bsl - hill).abs() < b.apart || at[bj].abs() > b.reach_m - 1e-9) {
        return (f64::NAN, f64::NAN);
    }
    (bsl, bz)
}

/// Every reading's strip (bench_row): z (m, k) the elevation at offs (k) across each of m readings, the parts' readings
/// in order (rural_bench_points); the parts' sample bounds with them.
#[allow(clippy::type_complexity)]
fn bench_rows(py: Python<'_>, z: &PyReadonlyArray2<'_, f64>, offs: &PyReadonlyArray1<'_, f64>,
              starts: &PyReadonlyArray1<'_, i64>, every: usize, bench: Bench)
              -> PyResult<(Vec<(f64, f64)>, Vec<(usize, usize)>)> {
    let z = z.as_array();
    let offs = offs.as_array().to_vec();
    let k = offs.len();
    if every == 0 || k < 4 || z.ncols() != k {
        return Err(PyValueError::new_err("ruralbank: every >= 1, z (m, len(offs)), 4 offsets or more"));
    }
    let st = starts.as_array().to_vec();
    let n = *st.last().unwrap_or(&0);
    let parts = part_bounds(&st, n.max(0) as usize)?;
    let m: usize = parts.iter().map(|&(a, b)| readings(b - a, every)).sum();
    if z.nrows() != m {
        return Err(PyValueError::new_err("ruralbank: one row of z a reading"));
    }
    let x: Vec<f64> = offs[1..k - 1].to_vec();
    let nb = (bench.band_m / (x[1] - x[0])).round_ties_even() as usize + 1;
    if nb < 2 || nb > x.len() {
        return Err(PyValueError::new_err("ruralbank: the band must hold 2 to len(offs) - 2 samples"));
    }
    let nw = x.len() - nb + 1;
    let half = (x[nb - 1] - x[0]) / 2.0;
    let at: Vec<f64> = (0..nw).map(|j| x[j] + half).collect();
    let mut den = 0.0f64;
    for &xv in &x[..nb] {
        den += (xv - at[0]) * (xv - at[0]);
    }
    let rows: Vec<f64> = z.iter().copied().collect();
    let got = crate::release(py, m * k * 8, move || {
        let mut run = [vec![0.0f64; x.len()], vec![0.0f64; x.len()], vec![0.0f64; x.len()]];
        rows.chunks_exact(k).map(|zc| bench_row(zc, &x, &at, nb, den, &bench, &mut run)).collect::<Vec<_>>()
    });
    Ok((got, parts))
}

/// The strips' slopes, per sample (n = starts[-1]): each reading for the `every` samples from it.
#[pyfunction]
fn rural_bench_lean<'py>(py: Python<'py>, z: PyReadonlyArray2<'py, f64>, offs: PyReadonlyArray1<'py, f64>,
                         starts: PyReadonlyArray1<'py, i64>, every: usize, bench: Bench)
                         -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (got, parts) = bench_rows(py, &z, &offs, &starts, every, bench)?;
    let mut out = Vec::new();
    let mut o = 0usize;
    for &(a, b) in &parts {
        out.extend((0..b - a).map(|i| got[o + i / every].0));
        o += readings(b - a, every);
    }
    Ok(out.into_pyarray(py))
}

/// The real carriageway's height over the elevation on the road's own line, per sample (m; grading.ROAD_BENCH_*): the
/// strip's plane at the line less the elevation there (z's middle column). The map's line lies a metre or three beside
/// the road often enough, on its bank or in its ditch, and the road built there was as high as those. Between the
/// readings straight; 0 where no carriageway shows; held within max_m either way.
#[pyfunction]
fn road_bench_lift<'py>(py: Python<'py>, z: PyReadonlyArray2<'py, f64>, offs: PyReadonlyArray1<'py, f64>,
                        starts: PyReadonlyArray1<'py, i64>, every: usize, bench: Bench, max_m: f64)
                        -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (got, parts) = bench_rows(py, &z, &offs, &starts, every, bench)?;
    let za = z.as_array();
    let mid = (za.ncols() - 2) / 2 + 1;
    Ok(lifts(&got.iter().enumerate().map(|(r, &(_, h))| h - za[[r, mid]]).collect::<Vec<_>>(), &parts, every, max_m)
        .into_pyarray(py))
}

fn lifts(d: &[f64], parts: &[(usize, usize)], every: usize, max_m: f64) -> Vec<f64> {
    let d: Vec<f64> = d.iter().map(|&v| if v.is_finite() { v.max(-max_m).min(max_m) } else { 0.0 }).collect();
    let mut out = Vec::new();
    let mut o = 0usize;
    for &(a, b) in parts {
        let m = readings(b - a, every);
        for i in 0..b - a {
            let (r, f) = (i / every, (i % every) as f64 / every as f64);
            let (v, w) = (d[o + r], d[o + (r + 1).min(m - 1)]);
            out.push(v + (w - v) * f);
        }
        o += m;
    }
    out
}

/// grading.rural_lean: the cross slope a rural road takes from the land (lean: the strips' slopes of the part's
/// samples and ext0 / ext1 of the road going on past its ends, NaN level; step m apart), faded level at its ends
/// fade0 / fade1.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn rural_lean<'py>(py: Python<'py>, lean: PyReadonlyArray1<'py, f64>, step: f64, fade0: bool, fade1: bool,
                   ext0: usize, ext1: usize, p: Lean) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let lean = lean.as_array();
    let n = lean.len();
    if ext0 + ext1 > n {
        return Err(PyValueError::new_err("rural_lean: more samples past the ends than samples"));
    }
    let mut lt: Vec<f64> = lean.iter().map(|&v| if v.is_finite() { v.max(-p.max).min(p.max) } else { 0.0 }).collect();
    if n > 2 && step > 0.0 {
        // (grading.median_profile's window: Python's round, half to even)
        let half = (p.median_m / 2.0 / step).round_ties_even();
        if half >= 1.0 {
            lt = crate::median_core(&lt, half as usize);
        }
        lt = crate::smooth_core(&lt, step, p.sigma_m);
    }
    let mut lt = lt[ext0..n - ext1].to_vec();
    let len = lt.len();
    if (fade0 || fade1) && len > 0 {
        let last = (len - 1) as f64 * step;
        for (i, v) in lt.iter_mut().enumerate() {
            let sp = i as f64 * step;
            let mut w = 1.0f64;
            if fade0 {
                let t = (sp / p.fade_m).max(0.0).min(1.0);
                w *= t * t * (3.0 - 2.0 * t);
            }
            if fade1 {
                let t = ((last - sp) / p.fade_m).max(0.0).min(1.0);
                w *= t * t * (3.0 - 2.0 * t);
            }
            *v *= w;
        }
    }
    Ok(lt.into_pyarray(py))
}

/// grading.ROAD_LEAN_*: a motorway's, trunk's or slip road's cross slope from the real one (lean: the strips' slopes of
/// the part's samples and ext0 / ext1 of the road going on past its ends, NaN where none shows) over the design rule's
/// (rule, the part's samples alone). The real one is the Gaussian mean of the readings there are; it takes over from
/// the rule as they fill more than half of the Gaussian's window (all of it at nine tenths), and gives way to it over
/// fade_m at a bridge's end (fade0 / fade1), where the deck banks by the rule.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn road_lean_mix<'py>(py: Python<'py>, lean: PyReadonlyArray1<'py, f64>, rule: PyReadonlyArray1<'py, f64>, step: f64,
                      fade0: bool, fade1: bool, ext0: usize, ext1: usize, p: Lean)
                      -> PyResult<Bound<'py, PyArray1<f64>>> {
    let lean: Vec<f64> = lean.as_array().iter().copied().collect();
    let rule: Vec<f64> = rule.as_array().iter().copied().collect();
    if ext0 + ext1 > lean.len() || lean.len() - ext0 - ext1 != rule.len() || !(step > 0.0) {
        return Err(PyValueError::new_err("road_lean_mix: a reading for every sample of the rule and past its ends"));
    }
    Ok(lean_mix(&lean, &rule, step, [fade0, fade1], ext0, &p).into_pyarray(py))
}

fn lean_mix(lean: &[f64], rule: &[f64], step: f64, fade: [bool; 2], ext0: usize, p: &Lean) -> Vec<f64> {
    let seen: Vec<f64> = lean.iter().map(|v| if v.is_finite() { 1.0 } else { 0.0 }).collect();
    // (the median over the readings there are: a gap holds the last one before it, the first ones the first)
    let mut held: Vec<f64> = Vec::with_capacity(lean.len());
    let mut last = lean.iter().copied().find(|v| v.is_finite()).unwrap_or(0.0);
    for &v in lean {
        if v.is_finite() {
            last = v;
        }
        held.push(last.max(-p.max).min(p.max));
    }
    let half = (p.median_m / 2.0 / step).round_ties_even();
    if half >= 1.0 {
        held = crate::median_core(&held, half as usize);
    }
    let some: Vec<f64> = held.iter().zip(&seen).map(|(v, w)| v * w).collect();
    let (num, conf) = (crate::smooth_core(&some, step, p.sigma_m), crate::smooth_core(&seen, step, p.sigma_m));
    let end = (rule.len().max(1) - 1) as f64 * step;
    let ease = |t: f64| {
        let t = t.max(0.0).min(1.0);
        t * t * (3.0 - 2.0 * t)
    };
    rule.iter().enumerate().map(|(i, &r)| {
        let c = conf[ext0 + i];
        if c <= 0.5 {
            return r;
        }
        let s = i as f64 * step;
        let mut w = ease((c - 0.5) / 0.4);
        if fade[0] {
            w *= ease(s / p.fade_m);
        }
        if fade[1] {
            w *= ease((end - s) / p.fade_m);
        }
        r + (num[ext0 + i] / c - r) * w
    }).collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rural_bench_points, m)?)?;
    m.add_function(wrap_pyfunction!(rural_bench_lean, m)?)?;
    m.add_function(wrap_pyfunction!(road_bench_lift, m)?)?;
    m.add_function(wrap_pyfunction!(road_lean_mix, m)?)?;
    m.add_function(wrap_pyfunction!(rural_lean, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    const B: Bench = Bench { band_m: 3.0, reach_m: 3.0, hill_m: 12.0, rms_m: 0.03, slope_max: 0.14, rough: 2.0,
                             off: 0.01, flat: 0.03, apart: 0.02 };

    fn row(f: impl Fn(f64) -> f64) -> (f64, f64) {
        let x: Vec<f64> = (0..19).map(|i| -4.5 + 0.5 * i as f64).collect();
        let at: Vec<f64> = (0..13).map(|j| x[j] + 1.5).collect();
        let den: f64 = x[..7].iter().map(|v| (v - at[0]) * (v - at[0])).sum();
        let mut zc = vec![f(-12.0)];
        zc.extend(x.iter().map(|&v| f(v)));
        zc.push(f(12.0));
        let mut run = [vec![0.0; 19], vec![0.0; 19], vec![0.0; 19]];
        bench_row(&zc, &x, &at, 7, den, &B, &mut run)
    }

    /// A carriageway 6 m wide whose middle lies 2.5 m left of the map's line, its bank rising 1 in 2 on the right: the
    /// line lies half on the bank, and the strip gives the road's own height.
    #[test]
    fn the_strip_gives_the_roads_height_beside_the_line() {
        let (sl, z) = row(|x| 200.0 + if x < 0.0 { 0.02 * (x + 0.5) } else { 0.5 * x + 0.01 });
        assert!((sl - 0.02).abs() < 1e-6 && (z - 200.01).abs() < 1e-6, "{sl} {z}");
    }

    #[test]
    fn an_open_slope_gives_nothing() {
        let (sl, z) = row(|x| 200.0 + 0.1 * x);
        assert!(sl.is_nan() && z.is_nan());
    }

    #[test]
    fn lifts_run_straight_between_readings_within_the_limit() {
        let got = lifts(&[0.2, 0.4, f64::NAN, 9.0, 0.1], &[(0, 5), (5, 8)], 2, 1.5);
        let want = [0.2, 0.30000000000000004, 0.4, 0.2, 0.0, 1.5, 0.8, 0.1];
        assert_eq!(got.len(), want.len());
        assert!(got.iter().zip(want).all(|(a, b)| (a - b).abs() < 1e-12), "{got:?}");
    }

    #[test]
    fn the_real_lean_takes_over_from_the_rule_where_it_shows() {
        let p = Lean { median_m: 10.0, sigma_m: 20.0, max: 0.1, fade_m: 40.0 };
        let mut lean = vec![0.02; 200];
        lean[60] = 0.09; // (one stray reading: the median's)
        for v in &mut lean[100..200] {
            *v = f64::NAN;
        }
        let got = lean_mix(&lean, &vec![-0.05; 180], 2.0, [true, false], 10, &p);
        assert_eq!(got[0], -0.05); // (a bridge's end: the deck banks by the rule)
        assert!((got[45] - 0.02).abs() < 1e-9, "{}", got[45]);
        assert_eq!(got[170], -0.05); // (nothing shows there)
        assert!(got.windows(2).all(|w| (w[1] - w[0]).abs() < 0.01), "eased");
    }
}
