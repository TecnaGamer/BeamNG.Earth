//! No-passing zones of a two-lane road where the map tags none (GitHub #1152: the mountain roads of British Columbia had
//! a broken centre line all the way): where a driver sees less of the road ahead than the passing sight distance
//! (MUTCD 3B.02 and its table 3B-1), measured on the road's own line and heights.

use numpy::ndarray::ArrayView2;
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

/// m between the stations a driver's view is taken at, and between the points looked at along it.
const STEP_M: f64 = 10.0;
/// The eye's and the object's height over the road: 3.5 ft each (MUTCD 3B.02).
const EYE_M: f64 = 1.07;
/// Zones nearer each other than this are one: 400 ft (MUTCD 3B.02).
const JOIN_M: f64 = 122.0;
/// Our least length of a zone: 500 ft, a longer one than the curve it is for looks calmer than dabs of solid line.
const LEAST_M: f64 = 152.0;

/// A stretch closed to one side only is shown when it is this long: beside another zone a shorter one is closed to both,
/// as the double yellow lines of 97 Kentucky state roads are (read from KyFromAbove's 3 in photos, 2022-2024).
const ONE_SIDED_M: f64 = 250.0;

/// Which side may not pass: bit 1 traffic along the line, bit 2 against it.
pub const ALONG: u8 = 1;
pub const AGAINST: u8 = 2;

fn stations(p: &[[f64; 3]]) -> Vec<f64> {
    let mut s = vec![0.0; p.len()];
    for i in 1..p.len() {
        s[i] = s[i - 1] + (p[i][0] - p[i - 1][0]).dhypot(p[i][1] - p[i - 1][1]);
    }
    s
}

/// The line every total / n m (n: total over STEP_M rounded up), its ends included.
fn resample(p: &[[f64; 3]], s: &[f64]) -> (Vec<[f64; 3]>, f64) {
    let total = s[s.len() - 1];
    let n = ((total / STEP_M).ceil() as usize).max(1);
    let step = total / n as f64;
    let mut j = 0;
    let q = (0..=n).map(|k| {
        let at = (k as f64 * step).min(total);
        while j + 2 < s.len() && s[j + 1] < at {
            j += 1;
        }
        let f = ((at - s[j]) / (s[j + 1] - s[j]).max(1e-9)).clamp(0.0, 1.0);
        [0, 1, 2].map(|c| p[j][c] + (p[j + 1][c] - p[j][c]) * f)
    }).collect();
    (q, step)
}

/// Is q[b] seen from q[a] (a < b): every point of the road between no more than clear m beside the line of sight and
/// not over it.
fn seen(q: &[[f64; 3]], a: usize, b: usize, clear: f64) -> bool {
    let (e, o) = (q[a], q[b]);
    let (dx, dy) = (o[0] - e[0], o[1] - e[1]);
    let d = dx.dhypot(dy);
    if d < 1e-6 {
        return false;           // (a loop back to where it began)
    }
    q[a + 1..b].iter().all(|p| {
        let (px, py) = (p[0] - e[0], p[1] - e[1]);
        let t = ((px * dx + py * dy) / (d * d)).clamp(0.0, 1.0);
        ((dx * py - dy * px) / d).abs() <= clear && p[2] <= e[2] + EYE_M + (o[2] - e[2]) * t
    })
}

/// Per station: may a driver going to higher stations not pass there (the road ahead seen for less than `sight` m; what
/// lies past the line's end counts as seen).
fn blocked(q: &[[f64; 3]], step: f64, sight: f64, clear: f64) -> Vec<bool> {
    let reach = (sight / step).ceil() as usize;
    (0..q.len()).map(|a| {
        let end = (a + reach).min(q.len() - 1);
        // (every second point looked at: 20 m)
        (a + 2..=end).step_by(2).any(|b| !seen(q, a, b, clear))
    }).collect()
}

/// Runs of true joined over gaps under JOIN_M and lengthened to LEAST_M (at both ends alike, within the line).
fn zones(b: &[bool], step: f64) -> Vec<bool> {
    let n = b.len();
    let mut runs: Vec<(usize, usize)> = Vec::new();       // (first, last)
    let join = |runs: &mut Vec<(usize, usize)>, r: (usize, usize)| match runs.last_mut() {
        Some(l) if r.0 <= l.1 || (r.0 - l.1) as f64 * step < JOIN_M => l.1 = l.1.max(r.1),
        _ => runs.push(r),
    };
    let mut i = 0;
    while i < n {
        if b[i] {
            let a = i;
            while i + 1 < n && b[i + 1] {
                i += 1;
            }
            join(&mut runs, (a, i));
        }
        i += 1;
    }
    let mut long: Vec<(usize, usize)> = Vec::new();
    for (a, e) in runs {
        let short = LEAST_M - (e - a) as f64 * step;
        let k = if short > 0.0 { (short / step / 2.0).ceil() as usize } else { 0 };
        join(&mut long, (a.saturating_sub(k), (e + k).min(n - 1)));
    }
    let mut out = vec![false; n];
    for (a, e) in long {
        out[a..=e].iter_mut().for_each(|v| *v = true);
    }
    out
}

/// The bits per interval (step m each) with the one-sided runs under ONE_SIDED_M that touch another zone closed to both.
fn joined(bits: &[u8], step: f64) -> Vec<u8> {
    let mut out = bits.to_vec();
    let mut i = 0;
    while i < bits.len() {
        let mut j = i;
        while j < bits.len() && bits[j] == bits[i] {
            j += 1;
        }
        let beside = (i > 0 && bits[i - 1] != 0) || (j < bits.len() && bits[j] != 0);
        if (bits[i] == ALONG || bits[i] == AGAINST) && beside && ((j - i) as f64) * step < ONE_SIDED_M {
            out[i..j].fill(ALONG | AGAINST);
        }
        i = j;
    }
    out
}

/// The no-passing pieces of the line p: [(from m, to m, ALONG | AGAINST bits)], end to end from 0 to its length.
pub fn pieces(p: &[[f64; 3]], sight: f64, clear: f64) -> Vec<(f64, f64, u8)> {
    if p.len() < 2 {
        return Vec::new();
    }
    let s = stations(p);
    let total = s[s.len() - 1];
    if !(total > 0.0) {
        return Vec::new();
    }
    let (q, step) = resample(p, &s);
    let along = zones(&blocked(&q, step, sight, clear), step);
    let back: Vec<[f64; 3]> = q.iter().rev().copied().collect();
    let mut against = zones(&blocked(&back, step, sight, clear), step);
    against.reverse();
    // the interval between two stations: closed where either end is
    let bits: Vec<u8> = (0..q.len() - 1).map(|i| {
        let v = |z: &[bool], bit: u8| if z[i] && z[i + 1] { bit } else { 0 };
        v(&along, ALONG) | v(&against, AGAINST)
    }).collect();
    let bits = joined(&bits, step);
    let mut out: Vec<(f64, f64, u8)> = Vec::new();
    for (i, &b) in bits.iter().enumerate() {
        let to = if i + 2 == q.len() { total } else { (i + 1) as f64 * step };
        match out.last_mut() {
            Some(l) if l.2 == b => l.1 = to,
            _ => out.push((i as f64 * step, to, b)),
        }
    }
    out
}

/// The part of the line p (its stations s) from a to b m.
fn cut(p: &[[f64; 3]], s: &[f64], a: f64, b: f64) -> Vec<[f64; 3]> {
    let at = |v: f64| {
        let j = s.partition_point(|&x| x < v).clamp(1, s.len() - 1) - 1;
        let f = ((v - s[j]) / (s[j + 1] - s[j]).max(1e-9)).clamp(0.0, 1.0);
        [0, 1, 2].map(|c| if f == 1.0 { p[j + 1][c] } else { p[j][c] + (p[j + 1][c] - p[j][c]) * f })
    };
    let mut out = vec![at(a)];
    out.extend(p.iter().zip(s).filter(|(_, &x)| x > a + 1e-6 && x < b - 1e-6).map(|(q, _)| *q));
    out.push(at(b));
    out
}

/// no_passing(line (k, 3), sight m, clear m): the line in the pieces its centre marking changes at: (points (m, 3), starts
/// (r + 1,), bits (r,): 1 no passing along the line, 2 against it, from (r,): m of the line before each piece).
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn no_passing<'py>(py: Python<'py>, line: PyReadonlyArray2<'py, f64>, sight: f64, clear: f64)
    -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i64>>, Vec<u8>, Vec<f64>)> {
    let a: ArrayView2<f64> = line.as_array();
    if a.ncols() != 3 || !(sight > 0.0) || !(clear > 0.0) || a.iter().any(|v| !v.is_finite()) {
        return Err(PyValueError::new_err("no_passing: a finite line (k, 3), sight and clear over 0"));
    }
    let p: Vec<[f64; 3]> = a.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let (pts, starts, bits, from) = py.detach(|| {
        let s = stations(&p);
        let (mut pts, mut starts, mut bits, mut from) = (Vec::new(), vec![0i64], Vec::new(), Vec::new());
        for (a, b, k) in pieces(&p, sight, clear) {
            pts.extend(cut(&p, &s, a, b).into_iter().flatten());
            starts.push((pts.len() / 3) as i64);
            bits.push(k);
            from.push(a);
        }
        (pts, starts, bits, from)
    });
    let pts = numpy::ndarray::Array2::from_shape_vec((pts.len() / 3, 3), pts).unwrap();
    Ok((pts.into_pyarray(py), starts.into_pyarray(py), bits, from))
}

#[cfg(test)]
mod tests {
    use super::*;

    const SIGHT: f64 = 213.0;
    const CLEAR: f64 = 6.0;

    /// A straight of `lead` m, a left curve of radius r through `turn` rad, a straight again.
    fn curve(lead: f64, r: f64, turn: f64) -> Vec<[f64; 3]> {
        let mut p = vec![[0.0, 0.0, 0.0]];
        let n = (r * turn / 5.0).ceil() as usize;
        for k in 0..=n {
            let t = turn * k as f64 / n as f64;
            p.push([lead + r * t.dsin(), r * (1.0 - t.dcos()), 0.0]);
        }
        let l = p[p.len() - 1];
        p.push([l[0] + lead * turn.dcos(), l[1] + lead * turn.dsin(), 0.0]);
        p
    }

    fn covers(z: &[(f64, f64, u8)], total: f64) {
        assert_eq!(z[0].0, 0.0);
        assert!((z[z.len() - 1].1 - total).abs() < 1e-9);
        assert!(z.windows(2).all(|w| w[0].1 == w[1].0 && w[0].2 != w[1].2), "{z:?}");
    }

    #[test]
    fn straights_and_wide_curves_may_pass() {
        for p in [vec![[0.0, 0.0, 0.0], [3000.0, 0.0, 0.0]], curve(1000.0, 2000.0, 0.8)] {
            let z = pieces(&p, SIGHT, CLEAR);
            assert_eq!(z.iter().map(|v| v.2).collect::<Vec<_>>(), [0]);
        }
    }

    #[test]
    fn a_sharp_curve_is_closed_to_both_sides() {
        let p = curve(1000.0, 150.0, 1.2);
        let z = pieces(&p, SIGHT, CLEAR);
        let s = stations(&p);
        covers(&z, s[s.len() - 1]);
        assert_eq!(z.iter().map(|v| v.2).collect::<Vec<_>>(), [0, ALONG | AGAINST, 0], "{z:?}");
        assert!(z[1].0 > 750.0 && z[1].0 < 1000.0 && z[1].1 > 1180.0, "{z:?}");
        // the same road the other way round
        let q: Vec<_> = p.iter().rev().copied().collect();
        let bits: Vec<u8> = pieces(&q, SIGHT, CLEAR).iter().map(|v| v.2).collect();
        assert_eq!(bits, [0, ALONG | AGAINST, 0]);
    }

    #[test]
    fn only_a_long_stretch_is_closed_to_one_side() {
        let (l, r, d) = (ALONG, AGAINST, ALONG | AGAINST);
        let run = |v: &[(u8, usize)]| v.iter().flat_map(|&(b, n)| vec![b; n]).collect::<Vec<u8>>();
        let of = |v: &[(u8, usize)]| joined(&run(v), 10.0);
        assert_eq!(of(&[(0, 9), (l, 24), (d, 5), (r, 25), (0, 9)]), run(&[(0, 9), (d, 29), (r, 25), (0, 9)]));
        assert_eq!(of(&[(l, 10), (r, 10)]), run(&[(d, 20)]));
        assert_eq!(of(&[(0, 5), (l, 16), (0, 5)]), run(&[(0, 5), (l, 16), (0, 5)]));     // (alone: as it is)
        assert!(of(&[]).is_empty());
    }

    #[test]
    fn a_crest_hides_the_road_and_a_dip_does_not() {
        let hill = |h: f64| (0..=200).map(|k| {
            let x = k as f64 * 10.0;
            let d = ((x - 1000.0) / 150.0).clamp(-1.0, 1.0);
            [x, 0.0, h * (1.0 - d * d) * (1.0 - d * d)]
        }).collect::<Vec<_>>();
        // (each direction up to its side of the top: past it the road is in view again)
        let z = pieces(&hill(6.0), SIGHT, CLEAR);
        assert_eq!(z.iter().map(|v| v.2).collect::<Vec<_>>(), [0, ALONG, 0, AGAINST, 0], "{z:?}");
        assert!(z[1].1 < 1000.0 && z[3].0 > 1000.0, "{z:?}");
        assert!(pieces(&hill(0.8), SIGHT, CLEAR).iter().all(|v| v.2 == 0));
        // (a valley between two even grades; a dip with shoulders hides the road behind them)
        let sag: Vec<_> = (0..=200).map(|k| [k as f64 * 10.0, 0.0, (k as f64 / 10.0 - 10.0).sq() * 0.6]).collect();
        assert!(pieces(&sag, SIGHT, CLEAR).iter().all(|v| v.2 == 0));
    }

    #[test]
    fn near_zones_are_one_and_short_ones_longer() {
        let mut b = vec![false; 101];
        for i in [20, 21, 30, 70] {
            b[i] = true;
        }
        let z = zones(&b, 10.0);
        assert!(z[17..=33].iter().all(|&v| v), "one zone over the 90 m between");
        assert!(z[62..=78].iter().all(|&v| v) && !z[61] && !z[79] && !z[50]);
        assert!(zones(&[false; 5], 10.0).iter().all(|v| !v));
        assert!(zones(&[false, true, false], 10.0).iter().all(|v| *v), "a line shorter than the least zone");
    }

    #[test]
    fn degenerate_lines() {
        assert!(pieces(&[], SIGHT, CLEAR).is_empty());
        assert!(pieces(&[[1.0, 2.0, 3.0]; 3], SIGHT, CLEAR).is_empty());
        assert_eq!(pieces(&[[0.0; 3], [0.0; 3], [4.0, 0.0, 0.0]], SIGHT, CLEAR), [(0.0, 4.0, 0)]);
    }
}
