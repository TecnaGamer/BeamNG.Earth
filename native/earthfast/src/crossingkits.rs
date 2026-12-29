//! Where a level crossing's crosses, lights and gates stand (server railways.crossing_props).
//!
//! A road over several tracks is one crossing: one device at each approach, before the outermost track, never one per
//! track (GitHub #667: a double track had four gates, two of them between the tracks). It stands beside the
//! carriageway as it is drawn, facing the traffic that comes to it.
use crate::dm::Dm;

use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// m along a road between two tracks of one crossing (a four-track line: 25 m)
pub const JOIN_M: f64 = 30.0;
/// m a crossing spans at most: a yard's chain of tracks is cut here
pub const SPAN_M: f64 = 50.0;
/// the sine of a skew crossing's angle counted at least (the distance before the track grows by 1 / sin)
pub const MIN_SIN: f64 = 0.35;

type P2 = [f64; 2];

/// A track over a road: the point, the track's unit direction there, its devices' rank (0 cross, 1 lights, 2 gates).
#[derive(Clone, Copy, Debug)]
pub struct Hit {
    pub at: P2,
    pub track: P2,
    pub kit: i64,
}

/// A device: its place, the yaw (degrees) of its road's kerb side, its rank, its crossing's middle, the hit it stands
/// before and its crossing's last one the other way.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Post {
    pub at: P2,
    pub yaw: f64,
    pub kit: i64,
    pub mid: P2,
    pub ends: [usize; 2],
}

/// The arc length along line to the point nearest p, and the line's unit direction there.
fn along(line: &[P2], p: P2) -> Option<(f64, P2)> {
    let (mut s, mut best) = (0.0, None::<(f64, f64, P2)>);
    for w in line.windows(2) {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let len = d[0].dhypot(d[1]);
        if len < 1e-9 {
            continue;
        }
        let u = [d[0] / len, d[1] / len];
        let t = ((p[0] - w[0][0]) * u[0] + (p[1] - w[0][1]) * u[1]).clamp(0.0, len);
        let dist = (w[0][0] + u[0] * t - p[0]).dhypot(w[0][1] + u[1] * t - p[1]);
        if best.is_none_or(|(d0, _, _)| dist < d0) {
            best = Some((dist, s + t, u));
        }
        s += len;
    }
    best.map(|(_, arc, u)| (arc, u))
}

/// The devices of the crossings of one road: line its centre line, off the m from it to a post, before the m a post
/// stands before a track met square, flow 0 (both ways) or the one-way traffic's direction along the line (1, -1),
/// left_hand whether it drives on the left.
pub fn posts(line: &[P2], hits: &[Hit], off: f64, before: f64, flow: i64, left_hand: bool) -> Vec<Post> {
    let mut on: Vec<(f64, P2, Hit, usize)> =
        hits.iter().enumerate().filter_map(|(k, h)| along(line, h.at).map(|(s, u)| (s, u, *h, k))).collect();
    on.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut out = Vec::new();
    let mut i = 0;
    while i < on.len() {
        let mut j = i;
        while j + 1 < on.len() && on[j + 1].0 - on[j].0 <= JOIN_M && on[j + 1].0 - on[i].0 <= SPAN_M {
            j += 1;
        }
        let kit = on[i..=j].iter().map(|h| h.2.kit).max().unwrap_or(0);
        let (a, b) = (on[i].2.at, on[j].2.at);
        let mid = [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0];
        for (dir, (_, u, h, at), to) in [(1i64, on[i], on[j].3), (-1, on[j], on[i].3)] {     // (dir: the traffic's along the line)
            if flow != 0 && flow != dir {
                continue;
            }
            let go = [u[0] * dir as f64, u[1] * dir as f64];
            let kerb = if left_hand { [-go[1], go[0]] } else { [go[1], -go[0]] };
            let back = before / (u[0] * h.track[1] - u[1] * h.track[0]).abs().max(MIN_SIN);
            // (the device faces the traffic: its own x to the right of it on either side)
            let yaw = (-go[0]).datan2(go[1]).to_degrees().rem_euclid(360.0);
            out.push(Post {
                at: [h.at[0] - go[0] * back + kerb[0] * off, h.at[1] - go[1] * back + kerb[1] * off],
                yaw, kit, mid, ends: [at, to],
            });
        }
        i = j + 1;
    }
    out
}

/// (posts, 9) [road, kit, x, y, yaw, the crossing's middle x, y, the rows in hits it stands before and of its crossing's
/// last one the other way] of the crossings of roads: pts (n, 2) and off
/// (roads + 1,) their centre lines, spec (roads, 3) [m from the line to a post, m before the track, flow]; hits
/// (h, 6) [road, x, y, track's direction x, y, kit], in the roads' order (posts' doc).
#[pyfunction]
pub fn crossing_posts<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                           spec: PyReadonlyArray2<'py, f64>, hits: PyReadonlyArray2<'py, f64>, left_hand: bool)
                           -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (pts, off, spec, hits) = (pts.as_array(), off.as_array(), spec.as_array(), hits.as_array());
    let roads = spec.nrows();
    if pts.ncols() != 2 || spec.ncols() != 3 || hits.ncols() != 6 || off.len() != roads + 1
        || (0..roads).any(|i| off[i] < 0 || off[i + 1] < off[i] || off[i + 1] as usize > pts.nrows())
        || hits.rows().into_iter().any(|h| !(h[0] >= 0.0 && h[0] < roads as f64)) {
        return Err(pyo3::exceptions::PyValueError::new_err("crossing_posts: the arrays do not fit together"));
    }
    let mut out = Vec::new();
    for i in 0..roads {
        let line: Vec<P2> = (off[i] as usize..off[i + 1] as usize).map(|k| [pts[[k, 0]], pts[[k, 1]]]).collect();
        let rows: Vec<usize> = (0..hits.nrows()).filter(|&k| hits[[k, 0]] as usize == i).collect();
        let own: Vec<Hit> = rows.iter().map(|&k| hits.row(k))
            .map(|h| Hit { at: [h[1], h[2]], track: [h[3], h[4]], kit: h[5] as i64 }).collect();
        for p in posts(&line, &own, spec[[i, 0]], spec[[i, 1]], spec[[i, 2]] as i64, left_hand) {
            out.extend([i as f64, p.kit as f64, p.at[0], p.at[1], p.yaw, p.mid[0], p.mid[1],
                        rows[p.ends[0]] as f64, rows[p.ends[1]] as f64]);
        }
    }
    let n = out.len() / 9;
    let table = numpy::ndarray::Array2::from_shape_vec((n, 9), out)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(table.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    const ROAD: [P2; 2] = [[0.0, -100.0], [0.0, 100.0]];

    fn track(y: f64, kit: i64) -> Hit {
        Hit { at: [0.0, y], track: [1.0, 0.0], kit }
    }

    #[test]
    fn a_double_track_has_one_device_per_approach() {
        let got = posts(&ROAD, &[track(4.5, 0), track(0.0, 2)], 6.0, 5.0, 0, false);
        assert_eq!(got.len(), 2);
        assert_eq!((got[0].at, got[0].yaw, got[0].kit), ([6.0, -5.0], 0.0, 2));
        assert_eq!((got[1].at, got[1].yaw, got[1].kit), ([-6.0, 9.5], 180.0, 2));
        assert_eq!(got[0].mid, [0.0, 2.25]);
        assert_eq!((got[0].ends, got[1].ends), ([1, 0], [0, 1]));
    }

    #[test]
    fn tracks_far_apart_are_two_crossings() {
        assert_eq!(posts(&ROAD, &[track(-20.0, 1), track(20.0, 1)], 6.0, 5.0, 0, false).len(), 4);
        // (a yard's chain is cut at SPAN_M)
        let yard: Vec<Hit> = (0..5).map(|k| track(-50.0 + 20.0 * k as f64, 1)).collect();
        assert_eq!(posts(&ROAD, &yard, 6.0, 5.0, 0, false).len(), 4);
    }

    #[test]
    fn a_one_way_road_has_its_own_approach_and_the_left_its_side() {
        let got = posts(&ROAD, &[track(0.0, 1)], 6.0, 5.0, -1, false);
        assert_eq!(got.iter().map(|p| p.at).collect::<Vec<_>>(), vec![[-6.0, 5.0]]);
        let got = posts(&ROAD, &[track(0.0, 1)], 6.0, 5.0, 1, true);
        assert_eq!((got[0].at, got[0].yaw), ([-6.0, -5.0], 0.0));
    }
}
