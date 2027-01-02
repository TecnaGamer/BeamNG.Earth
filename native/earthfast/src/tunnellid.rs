//! The lid of a road at a tunnel's end that is too short for a mouth.
//!
//! The metres of a tunnel covered only for a road along or across its mouth are a low section of their own. A section has
//! its mouth at its own end, and the ground there lies flat at the floor over the mouth's band. Where the piece is shorter
//! than that band and the tube goes on behind it, the tube has no mouth, its ground rises inside the band across the
//! lanes, and the portal stands shut: 2 m of lid at a city's trunk road, 1.8 m at a slip road that comes up beside a
//! street. So such a piece is no section, by one rule for every end:
//!
//! - an end inside the hill (joined to another part that is covered there) has no mouth: its piece stays as it is;
//! - one joined to a part that lies open there is as without the lid, whatever the tunnel's length;
//! - a low tunnel that is short itself takes the lid's height all along, no more than its own ground has room for: one
//!   tube, its mouth at its end, the road held. One whose tube goes on inside the hill at its other end (a slip road's last
//!   metres out of a long tunnel) is not short;
//! - any other tunnel is there as without the lid: open where it was open, the tube's kind where not.
//!
//! A piece without length (the first sample alone) is no section at any end.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// The lengths and heights end_lids goes by (m).
struct Sizes {
    /// a mouth's flat band
    band: f64,
    /// the longest low tunnel that takes a lid's height all along
    short: f64,
    /// the lowest tube
    lowest: f64,
    /// this far from a tunnel's mouths its ground is no measure of its height
    skip: f64,
}

/// kinds (0 open, 1 low, 2 full) and lows (the lid's height, NaN: none) per sample of a tunnel (arc s; bare: open without
/// the lid; room: the tallest tube its own ground covers), changed in place. inside: which ends lie inside the hill;
/// joined: which go on in another part, open there or not. Pure.
#[allow(clippy::too_many_arguments)]
fn end_lids(kinds: &mut [i64], lows: &mut [f64], bare: &[bool], s: &[f64], room: &[f64], inside: [bool; 2],
            joined: [bool; 2], z: &Sizes) {
    let n = kinds.len();
    for at_end in [false, true] {
        // (the piece: i0..i1; tube: the sample behind it)
        let m = if at_end { (0..n).rev().take_while(|&i| lows[i].is_finite()).count() }
                else { (0..n).take_while(|&i| lows[i].is_finite()).count() };
        if m == 0 || m == n {
            continue;
        }
        let (i0, i1, tube) = if at_end { (n - m, n, n - m - 1) } else { (0, m, m) };
        // (sections share their end sample with the one before: the first piece ends at its own last sample, the last one
        // begins at the tube's)
        let len = if at_end { s[n - 1] - s[tube] } else { s[m - 1] - s[0] };
        let k = kinds[tube];
        if k != 0 && len < z.band && !inside[at_end as usize] {
            // (the covered stretch the piece belongs to, as long as it is built)
            let (mut a, mut b) = (i0, i1);
            while a > 0 && kinds[a - 1] != 0 { a -= 1; }
            while b < n && kinds[b] != 0 { b += 1; }
            let (s0, s1) = (s[a.saturating_sub(1)], s[b - 1]);
            // (a slip road of 12 m up from a fork in a tunnel: one low tube all along, its floor stood across the lanes of the
            // through road beside it, up to 2.7 m high, where its last metres in the open had not)
            let goes_on = (a == 0 && inside[0]) || (b == n && inside[1]);
            if !joined[at_end as usize] && !goes_on && s1 - s0 <= z.short && kinds[a..b].iter().all(|&k| k == 1) {
                // (the smallest lid; and where the tunnel is covered anyway its own ground: a higher tube stood up to
                // 2.9 m out of it; not at its mouths, where the ground rises over it, unless there is nothing else, or one
                // bank made all of it low. NaN: no part of either)
                let lid = lows[a..b].iter().copied().fold(f64::INFINITY, f64::min);
                let least = |off: f64| (a..b).filter(|&i| !bare[i] && s[i] - s0 >= off && s1 - s[i] >= off).map(|i| room[i])
                    .fold(f64::INFINITY, f64::min);
                let mut own = least(z.skip);
                if own == f64::INFINITY {
                    own = least(0.0);
                }
                lows[a..b].fill(lid.min(own.max(z.lowest)));
                continue;
            }
        }
        if len <= 0.0 {
            kinds[i0..i1].fill(k);
            lows[i0..i1].fill(f64::NAN);
        } else if k != 0 && len < z.band && !inside[at_end as usize] {
            for i in i0..i1 {
                kinds[i] = if bare[i] { 0 } else { k };
                lows[i] = f64::NAN;
            }
        }
    }
}

/// (kinds, lows) of a tunnel's samples with the lids at its ends as end_lids has them. See the module's text.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_end_lids<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, lows: PyReadonlyArray1<'py, f64>,
                            bare: PyReadonlyArray1<'py, bool>, s: PyReadonlyArray1<'py, f64>, room: PyReadonlyArray1<'py, f64>,
                            inside: (bool, bool), joined: (bool, bool), band: f64, short: f64, lowest: f64,
                            skip: f64)
                            -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>)> {
    let (mut k, mut l) = (kinds.as_array().to_vec(), lows.as_array().to_vec());
    let (b, s, r) = (bare.as_array().to_vec(), s.as_array().to_vec(), room.as_array().to_vec());
    if [l.len(), b.len(), s.len(), r.len()].iter().any(|&n| n != k.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("one kind, height, mark, arc length and room per sample"));
    }
    end_lids(&mut k, &mut l, &b, &s, &r, [inside.0, inside.1], [joined.0, joined.1], &Sizes { band, short, lowest, skip });
    Ok((k.into_pyarray(py), l.into_pyarray(py)))
}

/// A tunnel part's first metres from a joint inside the hill (joints: which ends are one), covered as far as the ground over
/// them goes (cover at least open_cover) though that is less than the shortest section: the tube behind the joint goes on
/// in them. Opened, a slip road's 7 m up from the fork, 12 m under a street, were a pit over the fork and the tunnel
/// beside it. Shorter than least (a mouth's own flat band) they stay as they are. A gap they leave open before the next covered
/// stretch or the other joint is covered too (1) where it is shorter than shortest, half of open_cover over all of it: no slot
/// 2 m long in a street over the tube. kinds changed in place. Pure.
#[allow(clippy::too_many_arguments)]
fn joint_cover(kinds: &mut [i64], s: &[f64], cover: &[f64], joints: [bool; 2], open_cover: f64, full_cover: f64, least: f64,
               shortest: f64) {
    let n = kinds.len();
    for e in (0..2).filter(|&e| joints[e]) {
        let at = |i: usize| if e == 0 { i } else { n - 1 - i };
        let m = (0..n).take_while(|&i| cover[at(i)] >= open_cover).count();
        if m < 2 || kinds[at(0)] != 0 || (s[at(m - 1)] - s[at(0)]).abs() < least {
            continue;
        }
        let kind = if (0..m).all(|i| cover[at(i)] >= full_cover) { 2 } else { 1 };
        for i in 0..m {
            kinds[at(i)] = kinds[at(i)].max(kind);
        }
        let open = (m..n).take_while(|&i| kinds[at(i)] == 0).count();
        let to = m + open;
        let gap = (s[at(to.min(n - 1))] - s[at(m - 1)]).abs();
        if open > 0 && gap < shortest && (to < n || joints[1 - e]) && (m..to).all(|i| cover[at(i)] >= 0.5 * open_cover) {
            for i in m..to {
                kinds[at(i)] = 1;
            }
        }
    }
}

/// kinds of a tunnel part's samples with its first metres from a joint covered as joint_cover has them. See there.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_joint_cover<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, s: PyReadonlyArray1<'py, f64>,
                               cover: PyReadonlyArray1<'py, f64>, joints: (bool, bool), open_cover: f64, full_cover: f64,
                               least: f64, shortest: f64) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let mut k = kinds.as_array().to_vec();
    let (s, c) = (s.as_array().to_vec(), cover.as_array().to_vec());
    if s.len() != k.len() || c.len() != k.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("one kind, arc length and cover per sample"));
    }
    joint_cover(&mut k, &s, &c, [joints.0, joints.1], open_cover, full_cover, least, shortest);
    Ok(k.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    const N: f64 = f64::NAN;

    /// Samples 2 m apart, a lid 4.5 m high over the first (head) and last (tail) ones, open there without it.
    fn run(n: usize, tube: i64, head: usize, tail: usize, inside: [bool; 2]) -> (Vec<i64>, Vec<f64>) {
        let lid = |i: usize| i < head || i >= n - tail;
        let s: Vec<f64> = (0..n).map(|i| 2.0 * i as f64).collect();
        let bare: Vec<bool> = (0..n).map(lid).collect();
        let mut k: Vec<i64> = bare.iter().map(|&b| if b { 1 } else { tube }).collect();
        let mut l: Vec<f64> = bare.iter().map(|&b| if b { 4.5 } else { N }).collect();
        end_lids(&mut k, &mut l, &bare, &s, &vec![6.0; n], inside, inside, &Z);
        (k, l)
    }

    const Z: Sizes = Sizes { band: 3.0, short: 40.0, lowest: 3.6, skip: 5.0 };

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

    /// The part it goes on in lies open: a mouth at the joint, as without the lid, a short low tunnel too.
    #[test]
    fn a_joint_with_an_open_part_is_no_place_inside_the_hill() {
        for n in [8, 60] {
            let s: Vec<f64> = (0..n).map(|i| 2.0 * i as f64).collect();
            let bare: Vec<bool> = (0..n).map(|i| i < 2).collect();
            let (mut k, mut l) = (vec![1; n], vec![N; n]);
            l[..2].fill(4.5);
            end_lids(&mut k, &mut l, &bare, &s, &vec![6.0; n], [false; 2], [true, false], &Z);
            assert_eq!(&k[..3], &[0, 0, 1]);
            assert!(l.iter().all(|v| v.is_nan()));
        }
    }

    /// A slip road's last metres out of a longer tunnel: its other end lies inside the hill, so its mouth stays as without the lid.
    #[test]
    fn a_short_end_of_a_long_tunnel_is_no_short_tunnel() {
        for at_end in [true, false] {
            let n = 14;
            let s: Vec<f64> = (0..n).map(|i| 0.95 * i as f64).collect();
            let mut bare = vec![false; n];
            bare[12..].fill(true);
            let (mut k, mut l) = (vec![1; n], vec![N; n]);
            l[12..].fill(4.5);
            if !at_end {
                bare.reverse();
                l.reverse();
            }
            let joined = [at_end, !at_end];
            end_lids(&mut k, &mut l, &bare, &s, &vec![6.0; n], joined, joined, &Z);
            let want: Vec<i64> = bare.iter().map(|&b| !b as i64).collect();
            assert_eq!(k, want);
            assert!(l.iter().all(|v| v.is_nan()));
        }
    }

    #[test]
    fn a_short_tunnel_grows_no_higher_than_its_own_ground_covers() {
        // (6.5 m of lid over the last sample of a tunnel with room for 5 m, then for 3 m: the lowest tube)
        for (room, high) in [(7.0, 6.5), (5.0, 5.0), (3.0, 3.6)] {
            let (mut k, mut l) = (vec![1; 8], vec![N; 8]);
            l[7] = 6.5;
            let bare: Vec<bool> = (0..8).map(|i| i == 7).collect();
            let mut own = vec![room; 8];
            own[7] = 0.0;       // (open there: no measure)
            let s: Vec<f64> = (0..8).map(|i| 2.0 * i as f64).collect();
            end_lids(&mut k, &mut l, &bare, &s, &own, [false; 2], [false; 2], &Z);
            assert_eq!((k, l), (vec![1; 8], vec![high; 8]));
        }
        // (a bank at its far mouth, 3 m and 4 m of room: no measure; in a tunnel of 8 m there is nothing else)
        for (n, high) in [(8, 6.0), (5, 3.6)] {
            let (mut k, mut l) = (vec![1; n], vec![N; n]);
            l[n - 1] = 6.5;
            let bare: Vec<bool> = (0..n).map(|i| i == n - 1).collect();
            let own: Vec<f64> = (0..n).map(|i| [3.0, 4.0, 5.0].get(i).copied().unwrap_or(6.0)).collect();
            let s: Vec<f64> = (0..n).map(|i| 2.0 * i as f64).collect();
            end_lids(&mut k, &mut l, &bare, &s, &own, [false; 2], [false; 2], &Z);
            assert_eq!((k, l), (vec![1; n], vec![high; n]));
        }
    }

    #[test]
    fn a_piece_without_length_is_the_tubes() {
        for inside in [false, true] {
            let (k, l) = run(60, 2, 1, 0, [inside; 2]);
            assert!(k[0] == 2 && l[0].is_nan());
        }
        assert!(run(8, 1, 1, 0, [true; 2]).1[0].is_nan());
        // (an open stretch behind it, or a short low tunnel: held as at its other end)
        let (k, l) = run(60, 0, 1, 0, [false; 2]);
        assert!(k[0] == 0 && l[0].is_nan());
        assert_eq!(run(8, 1, 1, 0, [false; 2]), (vec![1; 8], vec![4.5; 8]));
    }

    /// A slip road's 8 m up from a fork, 12 m under a street: covered from the joint, as far as the hill goes over them.
    #[test]
    fn the_first_metres_from_a_joint_in_the_hill_are_covered() {
        let s: Vec<f64> = (0..9).map(f64::from).collect();
        let hill = [12.0, 12.0, 11.5, 11.0, 10.0, 9.0, 8.0, 3.0, 1.0];
        let run = |k: [i64; 9], cover: &[f64], joints: [bool; 2], least: f64| {
            let mut k = k.to_vec();
            joint_cover(&mut k, &s, cover, joints, 5.0, 7.5, least, 8.0);
            k
        };
        assert_eq!(run([0; 9], &hill, [true, false], 3.0), [2, 2, 2, 2, 2, 2, 2, 0, 0]);
        // (no joint, covered already, no hill at the joint, shorter than a mouth's flat band: as they were)
        assert_eq!(run([0; 9], &hill, [false, true], 3.0), [0; 9]);
        assert_eq!(run([1; 9], &hill, [true, false], 3.0), [1; 9]);
        assert_eq!(run([0; 9], &hill, [true, false], 7.0), [0; 9]);
        // (too little over some of it for a whole tube: the low one; and the same from the other end)
        let low = [1.0, 6.0, 6.0, 6.0, 9.0, 9.0, 9.0, 9.0, 9.0];
        assert_eq!(run([0; 9], &low, [false, true], 3.0), [0, 1, 1, 1, 1, 1, 1, 1, 1]);
        // (a dip 2 m long before the next covered stretch, or before the other joint: no slot; a real hole there: as it is)
        let dip = [9.0, 9.0, 9.0, 9.0, 3.0, 3.0, 9.0, 9.0, 9.0];
        assert_eq!(run([0, 0, 0, 0, 0, 0, 2, 2, 2], &dip, [true, false], 3.0), [2, 2, 2, 2, 1, 1, 2, 2, 2]);
        assert_eq!(run([0; 9], &[9.0, 9.0, 9.0, 9.0, 9.0, 9.0, 9.0, 3.0, 3.0], [true, true], 3.0), [2, 2, 2, 2, 2, 2, 2, 1, 1]);
        assert_eq!(run([0; 9], &[9.0, 9.0, 9.0, 9.0, 9.0, 9.0, 9.0, 3.0, 3.0], [true, false], 3.0), [2, 2, 2, 2, 2, 2, 2, 0, 0]);
        let hole = [9.0, 9.0, 9.0, 9.0, 0.5, 0.5, 9.0, 9.0, 9.0];
        assert_eq!(run([0, 0, 0, 0, 0, 0, 2, 2, 2], &hole, [true, false], 3.0), [2, 2, 2, 2, 0, 0, 2, 2, 2]);
    }
}
