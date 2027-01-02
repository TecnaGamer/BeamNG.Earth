//! roads.TunnelProfiles: a tunnel's last stretch beside a ramp that comes down into its lanes is an open cut. At a city
//! interchange the map draws a tunnel's end and the ramp beside it closer than their carriageways: the ramp leaves the
//! street over the tunnel and comes down to the level of its mouth. While it is as high as the roof the two fit; below
//! that the roof, and the ground laid over it, stood 4 to 5.6 m high across the ramp's lanes (a dense city centre). So
//! the roof is as low before that as fits under the ramp, and the tunnel ends where the lowest does not: not under a
//! street that crosses it there (the lowest roof up to its far edge), nor beside a road at the tunnel's own level all
//! along (the approach of a twin bore). And a low roof starts where it fits under a street beside it (opened_beside). IEEE products, sums and comparisons and dm's sqrt.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// The carriageways reach this far into each other at least, m ...
const OVER_M: f64 = 1.0;
/// ... the ramp's line this share of the tunnel's half width off it at least (nearer: a road on top of it) ...
const OFF: f64 = 0.4;
/// ... and in line with it (cosine: within 25 degrees).
const COS: f64 = 0.9;
/// m from the mouth in: the ramp is below the roof from here on at the latest ...
const MOUTH_M: f64 = 12.0;
/// ... for this many metres at least ...
const LOW_MIN_M: f64 = 12.0;
/// ... it comes down to there itself, by this share of the room lost at least (else the tunnel comes up to a level road) ...
const FALL: f64 = 0.5;
/// ... and nowhere further than this below the tunnel's floor (another tunnel's own ramp).
const BELOW_M: f64 = 2.0;
/// m a road beside a low tunnel's mouth stands over its floor at the least, to be a street over the cutting (opened_beside).
const STREET_UP_M: f64 = 2.0;
/// ... and m that road lies lower than such a roof needs, at its lowest: less is a small ledge, no reason for a shorter tunnel.
const STREET_LEDGE_M: f64 = 0.5;

/// (sample of the tunnel's line a, road, the road's point beside it) where a road runs beside the tunnel in its lanes.
/// Roads: points p[st[r]..st[r + 1]], half widths hw; half: the tunnel's; over: how far the two reach into each other at least.
fn feet(a: &[[f64; 2]], half: f64, over: f64, p: &[[f64; 2]], st: &[usize], hw: &[f64]) -> Vec<(usize, usize, [f64; 2])> {
    let mut out = Vec::new();
    let n = a.len();
    if n < 2 {
        return out;
    }
    let bounds = |l: &[[f64; 2]]| {
        l.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                      |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])
    };
    let ba = bounds(a);
    for (r, &w) in hw.iter().enumerate() {
        let line = &p[st[r].min(p.len())..st[r + 1].min(p.len())];
        let reach = half + w - over;
        if line.len() < 2 || reach <= OFF * half {
            continue;
        }
        let b = bounds(line);
        if b[0] > ba[2] + reach || b[2] < ba[0] - reach || b[1] > ba[3] + reach || b[3] < ba[1] - reach {
            continue;
        }
        for i in 0..n {
            let (q0, q1) = (a[i.saturating_sub(1)], a[(i + 1).min(n - 1)]);
            let (tx, ty) = (q1[0] - q0[0], q1[1] - q0[1]);
            let tl = (tx * tx + ty * ty).sqrt();
            let mut best: Option<(f64, [f64; 2], bool)> = None;
            for (k, g) in line.windows(2).enumerate() {
                let (ex, ey) = (g[1][0] - g[0][0], g[1][1] - g[0][1]);
                let l2 = ex * ex + ey * ey;
                if l2 < 1e-12 {
                    continue;
                }
                let u = ((a[i][0] - g[0][0]) * ex + (a[i][1] - g[0][1]) * ey) / l2;
                let c = u.clamp(0.0, 1.0);
                let f = [g[0][0] + c * ex, g[0][1] + c * ey];
                let (dx, dy) = (a[i][0] - f[0], a[i][1] - f[1]);
                let d2 = dx * dx + dy * dy;
                if best.as_ref().is_none_or(|b| d2 < b.0) {
                    // (beside it, not past the road's own end)
                    let past = (k == 0 && u < 0.0) || (k + 2 == line.len() && u > 1.0);
                    let along = (ex * tx + ey * ty).abs() >= COS * l2.sqrt() * tl;
                    best = Some((d2, f, !past && along));
                }
            }
            if let Some((d2, f, true)) = best {
                if d2 >= (OFF * half) * (OFF * half) && d2 <= reach * reach {
                    out.push((i, r, f));
                }
            }
        }
    }
    out
}

/// kinds (0 open, else covered) at the arcs s with the stretch before each mouth opened where a ramp beside it (at: (sample,
/// road, m its ground stands over the tunnel's floor), roads together, samples rising) has come down below need; street: the
/// samples a street crosses over; floor: the tunnel's; ends: which ends of the line are mouths; a covered rest shorter than min_m goes too. And
/// the room under such a ramp at the samples still covered where it is less than full (NaN: at the others).
#[allow(clippy::too_many_arguments)]
fn opened(kinds: &[i64], s: &[f64], floor: &[f64], street: &[bool], at: &[(usize, usize, f64)], need: f64, full: f64,
          ends: [bool; 2], min_m: f64) -> (Vec<i64>, Vec<f64>) {
    let mut fit = vec![f64::NAN; kinds.len()];
    let mut out = kinds.to_vec();
    let n = kinds.len();
    for (e, _) in ends.iter().enumerate().filter(|q| *q.1) {
        // (samples counted from the mouth in)
        let ix = |j: usize| if e == 0 { j } else { n - 1 - j };
        let Some(first) = (0..n).find(|&j| out[ix(j)] != 0) else { continue };
        let last = (first..n).take_while(|&j| out[ix(j)] != 0).last().unwrap_or(first);
        let m = |a: usize, b: usize| (s[ix(a)] - s[ix(b)]).abs();
        let mut open_to: Option<usize> = None;
        let mut g = 0;
        while g < at.len() {
            let h = g + at[g..].iter().take_while(|q| q.1 == at[g].1).count();
            let mut room = vec![f64::NAN; n];
            for q in &at[g..h] {
                room[if e == 0 { q.0 } else { n - 1 - q.0 }] = q.2;
            }
            g = h;
            let low = |j: usize| room[j] < need && room[j] >= -BELOW_M;
            let Some(from) = (first..=last).find(|&j| low(j)) else { continue };
            let to = (from..=last).take_while(|&j| low(j)).last().unwrap_or(from);
            // (it comes down from over the roof beside the tunnel: the next sample in is one of that)
            let falls = |a: usize, b: usize| room[a] - room[b] + floor[ix(a)] - floor[ix(b)] >= FALL * (room[a] - room[b]);
            if m(first, from) <= MOUTH_M && m(from, to) >= LOW_MIN_M && to < last && room[to + 1] >= need && falls(to + 1, from) {
                open_to = open_to.max(Some(to));
                for j in (to + 1..=last).take_while(|&j| room[j] < full) {
                    fit[ix(j)] = room[j].min(fit[ix(j)]);
                }
            }
        }
        let Some(to) = open_to else { continue };
        let low_to = to;
        let to = match (first..=to).find(|&j| street[ix(j)]) {
            Some(j) if j <= first + 1 => continue,
            Some(j) => j - 1,
            None => to,
        };
        for j in to + 1..=low_to {
            fit[ix(j)] = need;
        }
        let rest_short = m(to, last) < min_m && !(to..=last).any(|j| street[ix(j)]);
        for j in first..=if rest_short { last } else { to } {
            out[ix(j)] = 0;
        }
    }
    fit.iter_mut().zip(&out).filter(|q| *q.1 == 0).for_each(|q| *q.0 = f64::NAN);
    (out, fit)
}

/// kinds with the first metres behind each mouth open where a low roof (1) does not fit under a street that runs beside it
/// (at, as opened's) yet, full m for the lowest roof and the soil on it (tall: for a full tube's, where
/// that is what follows), and does within MOUTH_M. The ground raised over the
/// roof from the mouth on stood up to 1.7 m high in such a street's lanes, a wall across them over the mouth. Not for a street
/// at most STREET_LEDGE_M too low, nor where one crosses there, nor where less than min_m would stay covered.
#[allow(clippy::too_many_arguments)]
fn opened_beside(kinds: &[i64], s: &[f64], street: &[bool], at: &[(usize, usize, f64)], full: f64, tall: f64, ends: [bool; 2], min_m: f64) -> Vec<i64> {
    let mut out = kinds.to_vec();
    let n = kinds.len();
    for (e, _) in ends.iter().enumerate().filter(|q| *q.1) {
        let ix = |j: usize| if e == 0 { j } else { n - 1 - j };
        let Some(first) = (0..n).find(|&j| out[ix(j)] != 0) else { continue };
        let last = (first..n).take_while(|&j| out[ix(j)] != 0).last().unwrap_or(first);
        let m = |a: usize, b: usize| (s[ix(a)] - s[ix(b)]).abs();
        // (the lowest of the roads beside each sample)
        let mut room = vec![f64::NAN; n];
        for q in at {
            let j = if e == 0 { q.0 } else { n - 1 - q.0 };
            room[j] = q.2.min(room[j]);
        }
        let low = (first..=last).take_while(|&j| room[j] < full && room[j] >= STREET_UP_M && out[ix(j)] == 1).count();
        let to = first + low;
        if !(first..to).any(|j| room[j] < full - STREET_LEDGE_M) || to > last || !(room[to] >= if out[ix(to)] == 1 { full } else { tall }) || m(first, to) > MOUTH_M || m(to, last) < min_m
            || (first..to).any(|j| street[ix(j)]) {
            continue;
        }
        (first..to).for_each(|j| out[ix(j)] = 0);
    }
    out
}

/// opened_beside, at as three arrays.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_open_beside_streets<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, s: PyReadonlyArray1<'py, f64>,
                                       street: PyReadonlyArray1<'py, bool>, sample: PyReadonlyArray1<'py, i64>,
                                       road: PyReadonlyArray1<'py, i64>, room: PyReadonlyArray1<'py, f64>, full: f64, tall: f64,
                                       ends: (bool, bool), min_m: f64) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (k, s, st) = (kinds.as_array().to_vec(), s.as_array().to_vec(), street.as_array().to_vec());
    let (q, r, z) = (sample.as_array(), road.as_array(), room.as_array());
    if s.len() != k.len() || st.len() != k.len() || q.len() != r.len() || q.len() != z.len()
        || q.iter().any(|&i| i < 0 || i as usize >= k.len()) {
        return Err(sizes());
    }
    let at: Vec<(usize, usize, f64)> = q.iter().zip(r).zip(z).map(|((&i, &r), &z)| (i as usize, r as usize, z)).collect();
    Ok(opened_beside(&k, &s, &st, &at, full, tall, [ends.0, ends.1], min_m).into_pyarray(py))
}

fn sizes() -> PyErr {
    pyo3::exceptions::PyValueError::new_err("tunnel_open_at_ramps: array sizes differ")
}

/// feet: [(sample, road, x, y)], for the caller to read the ground at (over: feet's, OVER_M if not given).
#[pyfunction]
#[pyo3(signature = (xy, half, pts, starts, halves, over = None))]
pub fn tunnel_ramp_feet(xy: PyReadonlyArray2<'_, f64>, half: f64, pts: PyReadonlyArray2<'_, f64>, starts: PyReadonlyArray1<'_, i64>,
                        halves: PyReadonlyArray1<'_, f64>, over: Option<f64>) -> PyResult<Vec<(usize, usize, f64, f64)>> {
    let two = |v: &PyReadonlyArray2<'_, f64>| -> Vec<[f64; 2]> { v.as_array().outer_iter().map(|r| [r[0], r[1]]).collect() };
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    let hw = halves.as_array().to_vec();
    if xy.as_array().ncols() < 2 || pts.as_array().ncols() != 2 || st.len() != hw.len() + 1 || st.windows(2).any(|w| w[0] > w[1]) {
        return Err(sizes());
    }
    Ok(feet(&two(&xy), half, over.unwrap_or(OVER_M), &two(&pts), &st, &hw).into_iter().map(|(i, r, f)| (i, r, f[0], f[1])).collect())
}

/// opened, at as three arrays (feet's samples and roads, and the room read there).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_open_at_ramps<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, s: PyReadonlyArray1<'py, f64>,
                                 floor: PyReadonlyArray1<'py, f64>, street: PyReadonlyArray1<'py, bool>, sample: PyReadonlyArray1<'py, i64>,
                                 road: PyReadonlyArray1<'py, i64>, room: PyReadonlyArray1<'py, f64>, need: f64, full: f64,
                                 ends: (bool, bool), min_m: f64) -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>)> {
    let (k, s, st) = (kinds.as_array().to_vec(), s.as_array().to_vec(), street.as_array().to_vec());
    let floor = floor.as_array().to_vec();
    let (q, r, z) = (sample.as_array(), road.as_array(), room.as_array());
    if s.len() != k.len() || floor.len() != k.len() || st.len() != k.len() || q.len() != r.len() || q.len() != z.len()
        || q.iter().any(|&i| i < 0 || i as usize >= k.len()) {
        return Err(sizes());
    }
    let at: Vec<(usize, usize, f64)> = q.iter().zip(r).zip(z).map(|((&i, &r), &z)| (i as usize, r as usize, z)).collect();
    let (kinds, fit) = opened(&k, &s, &floor, &st, &at, need, full, [ends.0, ends.1], min_m);
    Ok((kinds.into_pyarray(py), fit.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arcs() -> Vec<f64> {
        (0..=20).map(|i| i as f64 * 4.0).collect()
    }

    /// (a ramp from 6 m over the floor, coming down from arc 40 on to 1 m at the mouth at 80)
    fn ramp(road: usize) -> Vec<(usize, usize, f64)> {
        (5..=20).map(|i| (i, road, (6.0 - (i as f64 * 4.0 - 40.0).max(0.0) / 8.0))).collect()
    }

    fn first_open(at: &[(usize, usize, f64)], street: &[usize], ends: [bool; 2]) -> Option<usize> {
        let mut st = vec![false; 21];
        street.iter().for_each(|&i| st[i] = true);
        let out = opened(&[1; 21], &arcs(), &[0.0; 21], &st, at, 5.5, 5.5, ends, 8.0).0;
        let q = out.iter().position(|&k| k == 0);
        assert!(q.is_none_or(|q| out[q..].iter().all(|&k| k == 0)));
        q
    }

    #[test]
    fn a_low_roof_starts_where_it_fits_under_the_street_beside_it() {
        // (arcs 4 m apart; the street 3.8 m over the floor at the mouth, 1 m more every 4 m)
        let run = |k: i64, up: f64, street: &[usize], ends: [bool; 2]| {
            let at: Vec<_> = (0..=20).map(|i| (i, 0, up + i as f64)).collect();
            let mut st = vec![false; 21];
            street.iter().for_each(|&i| st[i] = true);
            opened_beside(&[k; 21], &arcs(), &st, &at, 5.6, 7.4, ends, 8.0).iter().take_while(|&&k| k == 0).count()
        };
        assert_eq!(run(1, 3.8, &[], [true, false]), 2);
        // (it fits, the road is at the tunnel's own level, a full tube, a street across it there, no mouth, too far in)
        assert_eq!(run(1, 5.7, &[], [true, false]), 0);
        assert_eq!((run(1, 5.2, &[], [true, false]), run(1, 5.0, &[], [true, false])), (0, 1));     // (0.4 m short, 0.6 m short)
        assert_eq!(run(1, 0.5, &[], [true, false]), 0);
        assert_eq!(run(2, 3.8, &[], [true, false]), 0);
        assert_eq!(run(1, 3.8, &[1], [true, false]), 0);
        assert_eq!(run(1, 3.8, &[], [false, true]), 0);
        assert_eq!(opened_beside(&[1; 21], &arcs(), &[false; 21], &[(0, 0, 4.0), (1, 0, 4.0)], 5.6, 7.4, [true, false], 8.0), [1; 21]);
        // (and from the other end, the lower of two streets)
        let at: Vec<_> = (0..=20).flat_map(|i| [(i, 0, 9.0), (i, 1, 3.8 + (20 - i) as f64)]).collect();
        let got = opened_beside(&[1; 21], &arcs(), &[false; 21], &at, 5.6, 7.4, [false, true], 8.0);
        assert!(got[..19].iter().all(|&k| k == 1) && got[19..] == [0, 0]);
    }

    /// Where the tunnel goes on with its full height, that height needs the room.
    #[test]
    fn a_low_start_before_a_full_tube_needs_room_for_that_one() {
        let kinds: Vec<i64> = (0..21).map(|i| if i < 2 { 1 } else { 2 }).collect();
        let run = |room: f64| {
            let at: Vec<(usize, usize, f64)> = (0..21).map(|i| (i, 0, if i < 2 { 4.0 } else { room })).collect();
            opened_beside(&kinds, &arcs(), &[false; 21], &at, 5.6, 7.4, [true, false], 8.0)
        };
        assert_eq!(run(7.0), kinds);
        assert_eq!(run(7.5)[..3], [0, 0, 2]);
    }

    #[test]
    fn the_tunnel_ends_where_the_ramp_goes_below_its_roof() {
        assert_eq!(first_open(&ramp(0), &[], [false, true]), Some(12));
        assert_eq!(first_open(&ramp(0), &[3, 4], [false, true]), Some(12));     // a street further in
        assert_eq!(first_open(&ramp(0), &[14, 15], [false, true]), Some(16));   // one over the ramp's stretch stays covered
        assert_eq!(first_open(&ramp(0), &[], [true, false]), None);             // no mouth at that end
    }

    #[test]
    fn a_road_at_the_tunnels_level_or_far_below_or_above_opens_nothing() {
        let level = |z: f64| (0..=20).map(|i| (i, 0, z)).collect::<Vec<_>>();
        for z in [0.0, -6.0, 6.0, f64::NAN] {
            assert_eq!(first_open(&level(z), &[], [false, true]), None, "{z}");
        }
        // (one that ends beside the tunnel before its mouth)
        assert_eq!(first_open(&ramp(0)[..10], &[], [false, true]), None);
    }

    #[test]
    fn a_tunnel_that_comes_up_to_a_level_road_stays_as_it_is() {
        // (the same room all along, but the road is level and the tunnel's floor rises)
        let floor: Vec<f64> = (0..21).map(|i| ramp(0).iter().find(|q| q.0 == i).map_or(0.0, |q| 6.0 - q.2)).collect();
        let kinds = |floor: &[f64]| opened(&[1; 21], &arcs(), floor, &[false; 21], &ramp(0), 5.5, 5.5, [false, true], 8.0).0;
        assert!(kinds(&floor).iter().all(|&k| k == 1));
        assert!(kinds(&[0.0; 21]).contains(&0));
    }

    #[test]
    fn the_roof_before_it_has_the_room_under_the_ramp() {
        let (kinds, fit) = opened(&[1; 21], &arcs(), &[0.0; 21], &[false; 21], &ramp(0), 4.1, 5.5, [false, true], 8.0);
        assert_eq!(kinds.iter().position(|&k| k == 0), Some(14));
        let got: Vec<(usize, f64)> = fit.iter().cloned().enumerate().filter(|q| q.1.is_finite()).collect();
        assert_eq!(got, [(11, 5.5), (12, 5.0), (13, 4.5)][1..].to_vec());
    }

    #[test]
    fn under_a_street_the_roof_is_the_lowest_there_is() {
        let mut st = [false; 21];
        st[14..=15].fill(true);
        let (kinds, fit) = opened(&[1; 21], &arcs(), &[0.0; 21], &st, &ramp(0), 4.1, 5.5, [false, true], 8.0);
        assert_eq!(kinds.iter().position(|&k| k == 0), Some(16));
        assert_eq!(fit[13..=16].iter().map(|v| v.max(0.0)).collect::<Vec<_>>(), [4.5, 4.1, 4.1, 0.0]);
    }

    #[test]
    fn either_end_and_a_short_rest() {
        let turned: Vec<_> = ramp(1).iter().rev().map(|q| (20 - q.0, q.1, q.2)).collect();
        let out = opened(&[1; 21], &arcs(), &[0.0; 21], &[false; 21], &turned, 5.5, 5.5, [true, false], 8.0).0;
        assert_eq!(out.iter().take_while(|&&k| k == 0).count(), 9);
        let mut kinds = [0i64; 21];
        kinds[11..].fill(1);
        assert!(opened(&kinds, &arcs(), &[0.0; 21], &[false; 21], &ramp(0), 5.5, 5.5, [false, true], 8.0).0.iter().all(|&k| k == 0));
    }

    #[test]
    fn a_ramp_beside_the_tunnel_is_found_and_no_street_across_or_on_top() {
        let a: Vec<[f64; 2]> = arcs().iter().map(|&s| [s, 0.0]).collect();
        let run = |l: &[[f64; 2]]| feet(&a, 6.5, OVER_M, l, &[0, l.len()], &[6.5]).iter().map(|q| q.0).collect::<Vec<_>>();
        // (not the point at its start, 20 m: the ramp's nearest there is its end)
        assert_eq!(run(&[[20.0, 5.0], [100.0, 11.0]]), (6..=20).collect::<Vec<_>>());
        assert!(run(&[[40.0, -50.0], [40.0, 50.0]]).is_empty());
        assert!(run(&[[-20.0, 1.0], [100.0, 1.0]]).is_empty());
        assert!(run(&[[-20.0, 12.5], [100.0, 12.5]]).is_empty());
    }
}
