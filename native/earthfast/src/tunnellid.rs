//! The lid of a road at a tunnel's end that is too short for a mouth.
//!
//! The metres of a tunnel covered only for a road along or across its mouth are a low section of their own. A section has
//! its mouth at its own end, and the ground there lies flat at the floor over the mouth's band. Where the piece is shorter
//! than that band and the tube goes on behind it, the tube has no mouth, its ground rises inside the band across the
//! lanes, and the portal stands shut: 2 m of lid at a city's trunk road, 1.8 m at a slip road that comes up beside a
//! street. So such a piece is no section, by one rule for every end:
//!
//! - an end inside the hill (joined to another part) has no mouth: its piece stays as it is;
//! - a piece without length takes the tube's kind;
//! - a low tunnel that is short itself takes the lid's height all along: one tube, its mouth at its end, the road held;
//! - any other tunnel is there as without the lid: open where it was open, the tube's kind where not.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// kinds (0 open, 1 low, 2 full) and lows (the lid's height, NaN: none) per sample of a tunnel (arc s; bare: open without
/// the lid), changed in place. pinned: which ends lie inside the hill. band: a mouth's flat band (m), short: the longest
/// low tunnel that takes a lid's height all along (m). Pure.
fn end_lids(kinds: &mut [i64], lows: &mut [f64], bare: &[bool], s: &[f64], pinned: [bool; 2], band: f64, short: f64) {
    let n = kinds.len();
    for at_end in [false, true] {
        // (the piece: i0..i1; tube: the sample behind it)
        let m = if at_end { (0..n).rev().take_while(|&i| lows[i].is_finite()).count() }
                else { (0..n).take_while(|&i| lows[i].is_finite()).count() };
        if m == 0 || m == n {
            continue;
        }
        let (i0, i1, tube) = if at_end { (n - m, n, n - m - 1) } else { (0, m, m) };
        if kinds[tube] == 0 {
            continue;
        }
        // (sections share their end sample with the one before: the first piece ends at its own last sample, the last one
        // begins at the tube's)
        let len = if at_end { s[n - 1] - s[tube] } else { s[m - 1] - s[0] };
        if len <= 0.0 {
            let k = kinds[tube];
            kinds[i0..i1].fill(k);
            lows[i0..i1].fill(f64::NAN);
            continue;
        }
        if pinned[at_end as usize] || len >= band {
            continue;
        }
        // (the covered stretch the piece belongs to)
        let (mut a, mut b) = (i0, i1);
        while a > 0 && kinds[a - 1] != 0 { a -= 1; }
        while b < n && kinds[b] != 0 { b += 1; }
        if s[b - 1] - s[a] <= short && kinds[a..b].iter().all(|&k| k == 1) {
            let low = lows[a..b].iter().copied().fold(f64::INFINITY, f64::min);    // (NaN: no part of it)
            lows[a..b].fill(low);
            continue;
        }
        let k = kinds[tube];
        for i in i0..i1 {
            kinds[i] = if bare[i] { 0 } else { k };
            lows[i] = f64::NAN;
        }
    }
}

/// (kinds, lows) of a tunnel's samples with the lids at its ends as end_lids has them. See the module's text.
#[pyfunction]
pub fn tunnel_end_lids<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, lows: PyReadonlyArray1<'py, f64>,
                            bare: PyReadonlyArray1<'py, bool>, s: PyReadonlyArray1<'py, f64>, pinned: (bool, bool), band: f64,
                            short: f64) -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>)> {
    let (mut k, mut l) = (kinds.as_array().to_vec(), lows.as_array().to_vec());
    let (b, s) = (bare.as_array().to_vec(), s.as_array().to_vec());
    if l.len() != k.len() || b.len() != k.len() || s.len() != k.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("one kind, height, mark and arc length per sample"));
    }
    end_lids(&mut k, &mut l, &b, &s, [pinned.0, pinned.1], band, short);
    Ok((k.into_pyarray(py), l.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    const N: f64 = f64::NAN;

    /// Samples 2 m apart, a lid 4.5 m high over the first (head) and last (tail) ones, open there without it.
    fn run(n: usize, tube: i64, head: usize, tail: usize, pinned: [bool; 2]) -> (Vec<i64>, Vec<f64>) {
        let lid = |i: usize| i < head || i >= n - tail;
        let s: Vec<f64> = (0..n).map(|i| 2.0 * i as f64).collect();
        let bare: Vec<bool> = (0..n).map(lid).collect();
        let mut k: Vec<i64> = bare.iter().map(|&b| if b { 1 } else { tube }).collect();
        let mut l: Vec<f64> = bare.iter().map(|&b| if b { 4.5 } else { N }).collect();
        end_lids(&mut k, &mut l, &bare, &s, pinned, 3.0, 40.0);
        (k, l)
    }

    #[test]
    fn a_long_or_full_tube_is_as_without_the_lid() {
        for tube in [1, 2] {
            let (k, l) = run(60, tube, 2, 1, [false; 2]);
            assert_eq!((&k[..3], &k[58..]), (&[0, 0, tube][..], &[tube, 0][..]));
            assert!(l.iter().all(|v| v.is_nan()));
        }
        assert_eq!(run(8, 2, 0, 1, [false; 2]).0, [2, 2, 2, 2, 2, 2, 2, 0]);        // (short, but a full tube)
    }

    #[test]
    fn a_short_low_tunnel_takes_the_lids_height_all_along() {
        for (head, tail) in [(2, 0), (0, 1), (2, 1)] {
            assert_eq!(run(8, 1, head, tail, [false; 2]), (vec![1; 8], vec![4.5; 8]));
        }
    }

    #[test]
    fn a_piece_at_a_joint_or_as_long_as_the_band_stays() {
        for tube in [1, 2] {
            let (k, l) = run(60, tube, 2, 1, [true, true]);
            assert_eq!((&k[..3], &k[58..]), (&[1, 1, tube][..], &[tube, 1][..]));
            assert!(l[0] == 4.5 && l[1] == 4.5 && l[2].is_nan() && l[59] == 4.5);
            let (k, l) = run(60, tube, 3, 2, [false; 2]);
            assert_eq!((k[0], l[2], l[58]), (1, 4.5, 4.5));
        }
    }

    #[test]
    fn a_piece_without_length_is_the_tubes() {
        for pinned in [false, true] {
            let (k, l) = run(60, 2, 1, 0, [pinned; 2]);
            assert!(k[0] == 2 && l[0].is_nan());
        }
    }
}
