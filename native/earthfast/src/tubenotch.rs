//! A road's ground where it crosses over a mapped underpass (grading.over_tubes, GitHub #1356).
//!
//! A bare-earth elevation shows a short underpass as the open cut it is without its lid: the S7 motorway near Nowa
//! Wies, 163.7 m high on both sides of the street under it, read 157.6 m over the street, and sagged 3 m into it. A
//! road over a tunnel cannot lie at the tunnel's own level: where its ground does, it goes straight across from the
//! ground on one side of the cut to the other's (the edge over the crossing of the upper hull of its samples within
//! REACH_M). A road the elevation shows over the tunnel keeps its ground, dips and all; so does one that meets the
//! tunnel at its end, and one whose ground is level with the tunnel on both sides too (the map's tunnel is deeper
//! than the elevation can tell). Pure: + - * / sqrt and comparisons.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// m the samples each side of a crossing are looked at (a cut's sides at 1:2 under a motorway's embankment: ~45 m)
pub const REACH_M: f64 = 60.0;
/// m over the tunnel's own road a road over it stands at least (a walkway's headroom; a street's is more)
pub const NEED_M: f64 = 2.5;
/// m a crossing keeps from the tunnel's ends: nearer, the road meets it there
pub const END_M: f64 = 2.0;
/// sin 20 deg: a road running along the tunnel is its own street's lid or carriageway, not over it
const CROSS_SIN: f64 = 0.342020143325669;

/// The samples z of the road through pts raised over the cuts of the tubes crossing it: tubes (line, the level of its
/// road at its two ends). None: nothing changes.
pub fn fill(pts: &[[f64; 2]], z: &[f64], tubes: &[(&[[f64; 2]], [f64; 2])]) -> Option<Vec<f64>> {
    let n = pts.len().min(z.len());
    if n < 3 { return None; }
    let len = |a: [f64; 2], b: [f64; 2]| ((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1])).sqrt();
    let mut s = vec![0.0; n];
    for i in 1..n { s[i] = s[i - 1] + len(pts[i - 1], pts[i]); }
    let mut out: Option<Vec<f64>> = None;
    for (tl, lv) in tubes {
        if tl.len() < 2 || !lv[0].is_finite() || !lv[1].is_finite() { continue; }
        let total: f64 = tl.windows(2).map(|w| len(w[0], w[1])).sum();
        let mut at = 0.0;
        for w in tl.windows(2) {
            let (d, l) = ([w[1][0] - w[0][0], w[1][1] - w[0][1]], len(w[0], w[1]));
            for i in 0..n - 1 {
                let r = [pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]];
                let c = r[0] * d[1] - r[1] * d[0];
                let lr = s[i + 1] - s[i];
                if !(c.abs() > CROSS_SIN * lr * l) { continue; }
                let q = [w[0][0] - pts[i][0], w[0][1] - pts[i][1]];
                let (u, v) = ((q[0] * d[1] - q[1] * d[0]) / c, (q[0] * r[1] - q[1] * r[0]) / c);
                if !(0.0..1.0).contains(&u) || !(0.0..1.0).contains(&v) { continue; }
                let ta = at + v * l;
                if ta < END_M || ta > total - END_M { continue; }
                let level = lv[0] + (lv[1] - lv[0]) * (ta / total);
                let here = z[i] + (z[i + 1] - z[i]) * u;
                if !(here < level + NEED_M) { continue; }
                let sc = s[i] + u * lr;
                if let Some((a, b)) = hull_edge(&s, z, sc) {
                    let line = |x: f64| z[a] + (z[b] - z[a]) * ((x - s[a]) / (s[b] - s[a]));
                    if !(line(sc) >= level + NEED_M) { continue; }
                    let o = out.get_or_insert_with(|| z[..n].to_vec());
                    for k in a + 1..b { let v = line(s[k]); if v > o[k] { o[k] = v; } }
                }
            }
            at += l;
        }
    }
    out
}

/// The edge (its two samples) over arc sc of the upper hull of the samples within REACH_M of it.
fn hull_edge(s: &[f64], z: &[f64], sc: f64) -> Option<(usize, usize)> {
    let mut h: Vec<usize> = Vec::new();
    for i in 0..s.len() {
        if s[i] < sc - REACH_M || s[i] > sc + REACH_M || !z[i].is_finite() { continue; }
        if let Some(&p) = h.last() { if !(s[i] > s[p]) { continue; } }
        while h.len() >= 2 {
            let (a, b) = (h[h.len() - 2], h[h.len() - 1]);
            if (z[b] - z[a]) * (s[i] - s[a]) <= (z[i] - z[a]) * (s[b] - s[a]) { h.pop(); } else { break; }
        }
        h.push(i);
    }
    h.windows(2).find(|w| s[w[0]] <= sc && s[w[1]] >= sc).map(|w| (w[0], w[1]))
}

/// m from a tunnel's end a road's own end still is the same mapped point
pub const SAME_M: f64 = 0.5;
/// m from it another road still passes through that point (a junction right at the tunnel's mouth)
pub const NODE_M: f64 = 1.0;

/// Per road (rows off[k]..off[k + 1] of xy), whether its start / end goes on into a tunnel and joins no road there:
/// at one of the tunnels' ends, no other road through the point. A road beside the mouth is not joined by it: the S7
/// lies 6.7 m from the mouth of the street under it, and the street's end was snapped 5.7 m up to it (#1356).
pub fn ends_in_tube(xy: &[[f64; 2]], off: &[usize], ends: &[[f64; 2]]) -> Vec<[bool; 2]> {
    let near = |a: [f64; 2], b: [f64; 2], m: f64| {
        let d = [a[0] - b[0], a[1] - b[1]];
        d[0] * d[0] + d[1] * d[1] <= m * m
    };
    let through = |r: &[[f64; 2]], p: [f64; 2]| r.windows(2).any(|w| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let l2 = d[0] * d[0] + d[1] * d[1];
        let t = if l2 > 0.0 { (((p[0] - w[0][0]) * d[0] + (p[1] - w[0][1]) * d[1]) / l2).clamp(0.0, 1.0) } else { 0.0 };
        near([w[0][0] + t * d[0], w[0][1] + t * d[1]], p, NODE_M)
    });
    let roads: Vec<&[[f64; 2]]> = off.windows(2).map(|w| &xy[w[0]..w[1]]).collect();
    roads.iter().enumerate().map(|(j, r)| {
        let at = |p: Option<&[f64; 2]>| p.is_some_and(|&p| ends.iter().any(|&e| near(e, p, SAME_M))
            && !roads.iter().enumerate().any(|(k, q)| k != j && through(q, p)));
        [at(r.first()), at(r.last())]
    }).collect()
}

/// ends_in_tube for grading.snap_junctions: xy (n, 2), off (roads + 1,), ends (m, 2). (roads, 2) uint8.
#[pyfunction]
pub fn tube_ends<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                      ends: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray2<u8>>> {
    let rows = |a: &PyReadonlyArray2<'py, f64>| -> Vec<[f64; 2]> { a.as_array().rows().into_iter().map(|r| [r[0], r[1]]).collect() };
    let off: Vec<i64> = off.as_array().iter().copied().collect();
    if xy.as_array().ncols() != 2 || ends.as_array().ncols() != 2 || off.is_empty() || off[0] < 0
        || off.windows(2).any(|w| w[0] > w[1]) || off[off.len() - 1] as usize > xy.as_array().nrows() {
        return Err(pyo3::exceptions::PyValueError::new_err("tube_ends: inconsistent columns"));
    }
    let off: Vec<usize> = off.iter().map(|&v| v as usize).collect();
    let got = ends_in_tube(&rows(&xy), &off, &rows(&ends));
    let flat: Vec<u8> = got.iter().flat_map(|e| [e[0] as u8, e[1] as u8]).collect();
    Ok(numpy::ndarray::Array2::from_shape_vec((got.len(), 2), flat).expect("two a road").into_pyarray(py))
}

/// fill for grading.over_tubes: pts (n, 2), z (n,); tubes: rows tpts[toff[k]..toff[k + 1]], levels tlev (t, 2). None:
/// nothing changes.
#[pyfunction]
pub fn over_tubes<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                       tpts: PyReadonlyArray2<'py, f64>, toff: PyReadonlyArray1<'py, i64>, tlev: PyReadonlyArray2<'py, f64>)
                       -> PyResult<Option<Bound<'py, PyArray1<f64>>>> {
    let rows = |a: &PyReadonlyArray2<'py, f64>| -> Vec<[f64; 2]> { a.as_array().rows().into_iter().map(|r| [r[0], r[1]]).collect() };
    let bad = || pyo3::exceptions::PyValueError::new_err("over_tubes: inconsistent columns");
    if pts.as_array().ncols() != 2 || tpts.as_array().ncols() != 2 || tlev.as_array().ncols() != 2 { return Err(bad()); }
    let (p, t, lv) = (rows(&pts), rows(&tpts), rows(&tlev));
    let z: Vec<f64> = z.as_array().iter().copied().collect();
    let off: Vec<i64> = toff.as_array().iter().copied().collect();
    if z.len() != p.len() || off.len() != lv.len() + 1 || off.windows(2).any(|w| w[0] > w[1])
        || off.first().is_some_and(|&x| x < 0) || off.last().is_some_and(|&x| x as usize > t.len()) { return Err(bad()); }
    let tubes: Vec<(&[[f64; 2]], [f64; 2])> = lv.iter().enumerate().map(|(k, &l)| (&t[off[k] as usize..off[k + 1] as usize], l)).collect();
    Ok(fill(&p, &z, &tubes).map(|v| v.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A road along x every 4 m, 163.7 m high, its ground z(x); a street under it along y.
    fn road(z: impl Fn(f64) -> f64) -> (Vec<[f64; 2]>, Vec<f64>) {
        let x: Vec<f64> = (-40..=40).map(|i| i as f64 * 4.0).collect();
        (x.iter().map(|&x| [x, 0.0]).collect(), x.iter().map(|&x| z(x)).collect())
    }

    const TUBE: [[f64; 2]; 2] = [[0.0, -20.0], [0.0, 20.0]];

    #[test]
    fn a_motorway_goes_straight_over_an_open_underpass() {
        // (the S7's shape: a wall on one side, a slope back up on the other)
        let (p, z) = road(|x| if x < -6.0 { 163.7 } else if x < 6.0 { 157.6 } else { (157.6 + (x - 6.0) * 0.16).min(163.2) });
        let o = fill(&p, &z, &[(&TUBE, [157.3, 157.0])]).expect("filled");
        assert!(o.iter().all(|&v| v > 163.1 && v <= 163.7), "{o:?}");
        let mut r: Vec<[f64; 2]> = p.clone();
        r.reverse();
        let mut zr = z.clone();
        zr.reverse();
        let mut b = fill(&r, &zr, &[(&TUBE, [157.3, 157.0])]).unwrap();
        b.reverse();
        assert!(o.iter().zip(&b).all(|(a, b)| (a - b).abs() < 1e-9), "either way along");
    }

    #[test]
    fn roads_the_elevation_shows_over_a_tunnel_keep_their_ground() {
        let dip = |x: f64| 170.0 - (6.0 - x.abs() * 0.1).max(0.0);
        let (p, z) = road(dip);                     // (6 m of dip, still 7 m over the tunnel)
        assert!(fill(&p, &z, &[(&TUBE, [157.0, 157.0])]).is_none());
        let (p, z) = road(|_| 157.5);               // (level with the tunnel all along: nothing to tell)
        assert!(fill(&p, &z, &[(&TUBE, [157.0, 157.0])]).is_none());
        let (p, z) = road(|x| if x.abs() < 8.0 { 157.5 } else { 163.7 });
        let end = [[0.0, 0.5], [0.0, 40.0]];        // (the road meets the tunnel's end)
        assert!(fill(&p, &z, &[(&end, [157.0, 157.0])]).is_none());
        let along = [[-30.0, -4.0], [30.0, 4.0]];   // (a street running along under it)
        assert!(fill(&p, &z, &[(&along, [157.0, 157.0])]).is_none());
        assert!(fill(&p, &z, &[(&TUBE, [f64::NAN, 157.0])]).is_none());
    }

    #[test]
    fn a_street_into_a_tunnel_does_not_join_the_motorway_beside_its_mouth() {
        let motorway = [[-100.0, 6.7], [100.0, 6.7]];
        let street = [[0.0, -60.0], [0.0, 0.0]];
        let mouth = [[0.0, 0.0], [0.0, 40.0]];
        let xy = [motorway, street].concat();
        assert_eq!(ends_in_tube(&xy, &[0, 2, 4], &mouth), [[false, false], [false, true]]);
        assert_eq!(ends_in_tube(&xy, &[0, 2, 4], &[]), [[false; 2]; 2]);
        // (a street along the tunnel's front, through the mouth's own point: a junction)
        let front = [[-50.0, 0.0], [50.0, 0.0]];
        let xy = [front, street].concat();
        assert_eq!(ends_in_tube(&xy, &[0, 2, 4], &mouth), [[false; 2]; 2]);
    }
}
