//! The last check on what stands beside a road tile's carriageways (server/laneclear.py): nothing solid in a lane.
//!
//! Lamps, crossing devices and barriers come from a dozen makers, each with its own idea of the road's width (a mapped
//! lamp stands at its mapped point, a level crossing's gate beside the class's width, not the one drawn), so some end
//! up inside the carriageway as it is drawn (GitHub #1300, #1428, #1655). This is one rule for all of them, on the
//! drawn widths, whatever made the row.
//!
//! - lane_posts: a post more than IN_M inside a carriageway at its own level moves to the nearest place beside every
//!   carriageway (at most MOVE_M away). With no such place it stays (or moves) where it is at least off the driving
//!   lanes, a shoulder or a parking strip, else it goes.
//! - lane_barriers: a barrier module that stands across driving lanes at its own level goes, and one that runs along
//!   a one-way road well inside its lanes. A module along a road's edge, its median or a two-way road's centre stays.
//!
//! - corner_posts: a post left on the pavement a junction's rounded corner adds beside its roads (a level crossing's
//!   gate at a junction, New Britain) moves behind the corner's kerb.
//!
//! A carriageway is its centre line's polyline (x, y, z) with a half width: flat at its two ends, round at its bends.
//! Each row is judged alone, in the tile's own order: no answer depends on another row's.
use crate::dm::Dm;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// m inside the pavement's edge a post may stand (its foot on the kerb)
pub const IN_M: f64 = 0.3;
/// m a post moves at most
pub const MOVE_M: f64 = 6.0;
/// m of height between a row and a carriageway on one level (an overpass's lamps are not in the road below)
pub const LEVEL_M: f64 = 2.5;
/// m a moved post keeps from every carriageway other than the one it moved off
pub const CLEAR_M: f64 = 0.25;
/// m between a tunnel's floor and the ground within which it is a street on the ground (a tube needs 4 m and more)
pub const STREET_M: f64 = 1.5;
/// |cos| of the angle between a module and a road from which the module runs along it (14 degrees)
pub const ALONG_COS: f64 = 0.97;
/// m inside the driving lanes' edge a module along a one-way road is in them
pub const DEEP_M: f64 = 1.0;
/// m between the points of a module tested
const SAMPLE_M: f64 = 0.25;
/// rounds of moves tried (a post pushed off one road into the next)
const ROUNDS: usize = 3;

type P2 = [f64; 2];

/// One carriageway: its centre line, half width, and its driving lanes' edges as signed offsets (left positive).
pub struct Way {
    pub pts: Vec<[f64; 3]>,
    pub half: f64,
    pub right: f64,
    pub left: f64,
    pub oneway: bool,
    /// the box (lo, hi) round every CHUNK segments of the line, in order
    boxes: Vec<(P2, P2)>,
}

/// segments per box of Way.boxes
const CHUNK: usize = 16;

/// Where a point lies on a carriageway: its foot on the centre line, the signed offset from it (left positive), the
/// unit normal (to the left) and the line's direction there.
#[derive(Clone, Copy)]
struct Hit {
    foot: P2,
    off: f64,
    normal: P2,
    dir: P2,
}

impl Way {
    pub fn new(pts: Vec<[f64; 3]>, half: f64, right: f64, left: f64, oneway: bool) -> Way {
        let n = pts.len();
        let boxes = (0..n.saturating_sub(1)).step_by(CHUNK).map(|i| {
            pts[i..(i + CHUNK + 1).min(n)].iter().fold(([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]), |(lo, hi), p| {
                ([lo[0].min(p[0]), lo[1].min(p[1])], [hi[0].max(p[0]), hi[1].max(p[1])])
            })
        }).collect();
        Way { pts, half, right, left, oneway, boxes }
    }

    /// The place of p on this carriageway within reach of its centre line, None off it, past its ends or on another
    /// level.
    fn at(&self, p: P2, z: f64, reach: f64) -> Option<Hit> {
        let off = |a: P2, b: P2| {
            (0..2).any(|k| p[k] < a[k].min(b[k]) - reach || p[k] > a[k].max(b[k]) + reach)
        };
        let mut best: Option<(f64, Hit)> = None;
        let last = self.pts.len().saturating_sub(2);
        let near = self.boxes.iter().enumerate().filter(|(_, (lo, hi))| !off(*lo, *hi));
        for i in near.flat_map(|(c, _)| c * CHUNK..((c + 1) * CHUNK).min(last + 1)) {
            let (a, b) = (self.pts[i], self.pts[i + 1]);
            if off([a[0], a[1]], [b[0], b[1]]) {
                continue;
            }
            let d = [b[0] - a[0], b[1] - a[1]];
            let len = d[0].dhypot(d[1]);
            if len < 1e-6 {
                continue;
            }
            let u = [d[0] / len, d[1] / len];
            let s = (p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1];
            if (s < 0.0 && i == 0) || (s > len && i == last) {      // (flat ends)
                continue;
            }
            let c = s.clamp(0.0, len);
            let foot = [a[0] + u[0] * c, a[1] + u[1] * c];
            let r = [p[0] - foot[0], p[1] - foot[1]];
            let dist = r[0].dhypot(r[1]);
            if dist > reach || (a[2] + (b[2] - a[2]) * (c / len) - z).abs() > LEVEL_M {
                continue;
            }
            if best.is_none_or(|(d0, _)| dist < d0) {
                let left = [-u[1], u[0]];
                let side = if r[0] * left[0] + r[1] * left[1] < 0.0 { -1.0 } else { 1.0 };
                // (at a bend's outside the way off the road is away from the vertex, not across either segment)
                let normal = if dist > 1e-6 { [side * r[0] / dist, side * r[1] / dist] } else { left };
                best = Some((dist, Hit { foot, off: side * dist, normal, dir: u }));
            }
        }
        best.map(|(_, h)| h)
    }

    /// m inside the driving lanes (negative outside them).
    fn lane_depth(&self, off: f64) -> f64 {
        (off - self.right).min(self.left - off)
    }
}

/// m p is inside the pavement of the way it is deepest in (negative: m clear of the nearest), as far as reach.
fn paved_depth(ways: &[Way], p: P2, z: f64, reach: f64) -> f64 {
    ways.iter().filter_map(|w| w.at(p, z, w.half + reach).map(|h| w.half - h.off.abs())).fold(-reach, f64::max)
}

/// m p is inside the driving lanes it is deepest in (negative or -1.0: outside every one).
fn driving_depth(ways: &[Way], p: P2, z: f64) -> f64 {
    ways.iter().filter_map(|w| w.at(p, z, w.half).map(|h| w.lane_depth(h.off))).fold(-1.0, f64::max)
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Post {
    Stays,
    Moves(P2),
    Goes,
}

/// The verdict of a post at p, z that keeps `margin` m from the edge of the road it moves off.
pub fn post(ways: &[Way], p: P2, z: f64, margin: f64) -> Post {
    if paved_depth(ways, p, z, 0.0) <= IN_M {
        return Post::Stays;
    }
    let far = |q: P2| (q[0] - p[0]).dhypot(q[1] - p[1]);
    let clear = CLEAR_M.min(margin);
    let mut from = vec![p];
    let mut tried: Vec<P2> = Vec::new();
    for _ in 0..ROUNDS {
        let mut next: Vec<P2> = Vec::new();
        for q in &from {
            for w in ways {
                let Some(h) = w.at(*q, z, w.half + clear) else { continue };
                for side in [1.0, -1.0] {
                    let k = side * (w.half + margin);
                    let c = [h.foot[0] + h.normal[0] * k, h.foot[1] + h.normal[1] * k];
                    if far(c) <= MOVE_M {
                        next.push(c);
                    }
                }
            }
        }
        // (the nearest place wins; equally near ones in the ways' order: a stable sort)
        next.sort_by(|a, b| far(*a).total_cmp(&far(*b)));
        if let Some(q) = next.iter().find(|q| paved_depth(ways, **q, z, clear + 0.01) <= -clear) {
            return Post::Moves(*q);
        }
        tried.extend(&next);
        next.truncate(8);
        from = next;
    }
    if driving_depth(ways, p, z) <= 0.0 {
        return Post::Stays;
    }
    tried.sort_by(|a, b| far(*a).total_cmp(&far(*b)));
    match tried.iter().find(|q| driving_depth(ways, **q, z) <= 0.0) {
        Some(q) => Post::Moves(*q),
        None => Post::Goes,
    }
}

/// The paved ground between two roads of a junction and the rounded kerb between them: the kerb's points after the
/// roads' crossing (roads.py's corner "fill").
pub struct Corner<'a> {
    pub ring: &'a [[f64; 3]],
}

impl Corner<'_> {
    fn holds(&self, p: P2, z: f64) -> bool {
        let r = self.ring;
        if r.len() < 4 || (r[0][2] - z).abs() > LEVEL_M {
            return false;
        }
        let mut inside = false;
        let mut j = r.len() - 1;
        for i in 0..r.len() {
            if (r[i][1] > p[1]) != (r[j][1] > p[1])
                && p[0] < (r[j][0] - r[i][0]) * (p[1] - r[i][1]) / (r[j][1] - r[i][1]) + r[i][0] {
                inside = !inside;
            }
            j = i;
        }
        inside
    }

    /// The kerb's nearest point to p and how far it is.
    fn kerb(&self, p: P2) -> (P2, f64) {
        self.ring[1..].windows(2).map(|w| {
            let (a, d) = (w[0], [w[1][0] - w[0][0], w[1][1] - w[0][1]]);
            let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
            let t = (((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / l2).clamp(0.0, 1.0);
            let q = [a[0] + d[0] * t, a[1] + d[1] * t];
            (q, (q[0] - p[0]).dhypot(q[1] - p[1]))
        }).fold((p, f64::INFINITY), |best, c| if c.1 < best.1 { c } else { best })
    }
}

/// Where a post at p, z goes that stands on a corner's pavement: `margin` m behind its kerb, clear of every road and
/// corner and at most MOVE_M away; None where it stays.
pub fn corner_post(ways: &[Way], corners: &[Corner], p: P2, z: f64, margin: f64) -> Option<P2> {
    let c = corners.iter().find(|c| c.holds(p, z))?;
    let (q, d) = c.kerb(p);
    if d <= IN_M || d + margin > MOVE_M {
        return None;
    }
    let to = [q[0] + (q[0] - p[0]) / d * margin, q[1] + (q[1] - p[1]) / d * margin];
    (paved_depth(ways, to, z, 0.0) <= 0.0 && !corners.iter().any(|c| c.holds(to, z))).then_some(to)
}

/// The ranges (first, last point) of a tunnel's line, `gap` m of floor under the ground per point, that lie at street
/// level: an underpass the ground shows no cutting for is drawn as a street across the road over it. The points either
/// side go with them, so that a run reaches as far as the street is drawn.
pub fn street_runs(gap: &[f64]) -> Vec<(usize, usize)> {
    let mut out: Vec<(usize, usize)> = Vec::new();
    for (i, g) in gap.iter().enumerate() {
        if g.abs() > STREET_M || g.is_nan() {
            continue;
        }
        let (a, b) = (i.saturating_sub(1), (i + 1).min(gap.len() - 1));
        match out.last_mut() {
            Some(r) if a <= r.1 => r.1 = b,
            _ => out.push((a, b)),
        }
    }
    out.retain(|r| r.1 > r.0);
    out
}

/// Is a module from a to b (x, y, z) in the lanes of one of ways?
pub fn module(ways: &[Way], a: [f64; 3], b: [f64; 3]) -> bool {
    let d = [b[0] - a[0], b[1] - a[1]];
    let len = d[0].dhypot(d[1]);
    if !len.is_finite() || len < 1e-6 {
        return false;
    }
    let u = [d[0] / len, d[1] / len];
    let n = (len / SAMPLE_M).ceil().max(1.0) as usize;
    ways.iter().any(|w| {
        let mut deep = w.oneway;
        for k in 0..=n {
            let t = k as f64 / n as f64;
            let p = [a[0] + d[0] * t, a[1] + d[1] * t];
            let Some(h) = w.at(p, a[2] + (b[2] - a[2]) * t, w.half) else {
                deep = false;
                continue;
            };
            let depth = w.lane_depth(h.off);
            if depth > IN_M && (u[0] * h.dir[0] + u[1] * h.dir[1]).abs() < ALONG_COS {
                return true;
            }
            deep &= depth > DEEP_M;
        }
        deep
    })
}

/// The ways of the kernels' arrays: pts (n, 3), off (ways + 1,) each way's range of them, spec (ways, 4) [half width,
/// right lane edge, left lane edge, one-way].
fn ways(pts: &PyReadonlyArray2<f64>, off: &PyReadonlyArray1<i64>, spec: &PyReadonlyArray2<f64>) -> PyResult<Vec<Way>> {
    let (pts, off, spec) = (pts.as_array(), off.as_array(), spec.as_array());
    let bad = || pyo3::exceptions::PyValueError::new_err("laneclear: the ways' arrays do not fit together");
    if pts.ncols() != 3 || spec.ncols() != 4 || off.len() != spec.nrows() + 1 {
        return Err(bad());
    }
    (0..spec.nrows()).map(|i| {
        let (a, b) = (off[i], off[i + 1]);
        if a < 0 || b < a || b as usize > pts.nrows() {
            return Err(bad());
        }
        let line = (a as usize..b as usize).map(|k| [pts[[k, 0]], pts[[k, 1]], pts[[k, 2]]]).collect();
        Ok(Way::new(line, spec[[i, 0]], spec[[i, 1]], spec[[i, 2]], spec[[i, 3]] != 0.0))
    }).collect()
}

/// (x, y, verdict) per post: post (n, 4) [x, y, z, margin m]; verdict 0 stays, 1 moves to x, y, 2 goes.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn lane_posts<'py>(py: Python<'py>, posts: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>,
                       off: PyReadonlyArray1<'py, i64>, spec: PyReadonlyArray2<'py, f64>)
                       -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>)> {
    let w = ways(&pts, &off, &spec)?;
    let posts = posts.as_array();
    if posts.ncols() != 4 {
        return Err(pyo3::exceptions::PyValueError::new_err("laneclear: posts are (n, 4)"));
    }
    let (mut x, mut y, mut v) = (vec![], vec![], vec![]);
    for r in posts.rows() {
        let (q, k) = match post(&w, [r[0], r[1]], r[2], r[3]) {
            Post::Stays => ([r[0], r[1]], 0),
            Post::Moves(q) => (q, 1),
            Post::Goes => ([r[0], r[1]], 2),
        };
        x.push(q[0]);
        y.push(q[1]);
        v.push(k);
    }
    Ok((x.into_pyarray(py), y.into_pyarray(py), v.into_pyarray(py)))
}

/// (x, y, moved) per post (n, 4) [x, y, z, margin m] (corner_post): corners (m, 3) with corner_off (corners + 1,), the
/// roads as lane_posts'.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn corner_posts<'py>(py: Python<'py>, posts: PyReadonlyArray2<'py, f64>, corners: PyReadonlyArray2<'py, f64>,
                         corner_off: PyReadonlyArray1<'py, i64>, pts: PyReadonlyArray2<'py, f64>,
                         off: PyReadonlyArray1<'py, i64>, spec: PyReadonlyArray2<'py, f64>)
                         -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>)> {
    let w = ways(&pts, &off, &spec)?;
    let (posts, corners, co) = (posts.as_array(), corners.as_array(), corner_off.as_array());
    let fits = co.windows(2).into_iter().all(|k| 0 <= k[0] && k[0] <= k[1] && k[1] as usize <= corners.nrows());
    if posts.ncols() != 4 || corners.ncols() != 3 || !fits {
        return Err(pyo3::exceptions::PyValueError::new_err("laneclear: the corners' arrays do not fit together"));
    }
    let points: Vec<[f64; 3]> = corners.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let rings: Vec<Corner> = co.windows(2).into_iter()
        .map(|k| Corner { ring: &points[k[0] as usize..k[1] as usize] }).collect();
    let (mut x, mut y, mut v) = (vec![], vec![], vec![]);
    for r in posts.rows() {
        let to = corner_post(&w, &rings, [r[0], r[1]], r[2], r[3]);
        let q = to.unwrap_or([r[0], r[1]]);
        x.push(q[0]);
        y.push(q[1]);
        v.push(to.is_some());
    }
    Ok((x.into_pyarray(py), y.into_pyarray(py), v.into_pyarray(py)))
}

/// (runs, 2) of street_runs for one line: its floor and the ground at each point.
#[pyfunction]
pub fn tunnel_street_runs(floor: PyReadonlyArray1<f64>, ground: PyReadonlyArray1<f64>) -> PyResult<Vec<(usize, usize)>> {
    let (f, g) = (floor.as_array(), ground.as_array());
    if f.len() != g.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("laneclear: a floor and its ground of different lengths"));
    }
    Ok(street_runs(&g.iter().zip(f).map(|(g, f)| g - f).collect::<Vec<_>>()))
}

/// (n,) bool: the modules (n, 6) [x, y, z of one end, of the other] that stand in the lanes.
#[pyfunction]
pub fn lane_barriers<'py>(py: Python<'py>, modules: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>,
                          off: PyReadonlyArray1<'py, i64>, spec: PyReadonlyArray2<'py, f64>)
                          -> PyResult<Bound<'py, PyArray1<bool>>> {
    let w = ways(&pts, &off, &spec)?;
    let m = modules.as_array();
    if m.ncols() != 6 {
        return Err(pyo3::exceptions::PyValueError::new_err("laneclear: modules are (n, 6)"));
    }
    let out: Vec<bool> = m.rows().into_iter().map(|r| module(&w, [r[0], r[1], r[2]], [r[3], r[4], r[5]])).collect();
    Ok(out.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn road(y: f64, z: f64, half: f64, shoulder: f64, oneway: bool) -> Way {
        Way::new(vec![[-50.0, y, z], [0.0, y, z], [50.0, y, z]], half, -half + shoulder, half - shoulder, oneway)
    }

    #[test]
    fn a_post_in_a_road_moves_to_its_near_side() {
        let w = [road(0.0, 0.0, 5.0, 0.0, false)];
        assert_eq!(post(&w, [3.0, 4.0], 0.0, 0.6), Post::Moves([3.0, 5.6]));
        assert_eq!(post(&w, [3.0, -4.0], 0.0, 0.6), Post::Moves([3.0, -5.6]));
        assert_eq!(post(&w, [3.0, 4.8], 0.0, 0.6), Post::Stays);     // (its foot on the kerb)
        assert_eq!(post(&w, [51.0, 0.0], 0.0, 0.6), Post::Stays);    // (past the road's end)
        assert_eq!(post(&w, [3.0, 4.0], 6.0, 0.6), Post::Stays);     // (on the bridge over it)
    }

    #[test]
    fn a_post_between_two_roads_ends_beside_both_or_goes() {
        // (no room between them: over the second road, 6 m at most)
        let w = [road(0.0, 0.0, 5.0, 0.0, false), road(7.0, 0.0, 2.0, 0.0, false)];
        assert_eq!(post(&w, [0.0, 4.5], 0.0, 0.6), Post::Moves([0.0, 9.6]));
        let w = [road(0.0, 0.0, 9.0, 0.0, false)];
        assert_eq!(post(&w, [0.0, 0.0], 0.0, 0.6), Post::Goes);
        let w = [road(0.0, 0.0, 9.0, 3.0, true), road(14.0, 0.0, 5.0, 0.0, true)];
        assert_eq!(post(&w, [0.0, 7.0], 0.0, 0.6), Post::Stays);     // (on the shoulder, nowhere better)
    }

    #[test]
    fn a_post_at_a_bend_moves_away_from_the_corner() {
        let w = [Way::new(vec![[-50.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 50.0, 0.0]], 5.0, -5.0, 5.0, false)];
        let Post::Moves(q) = post(&w, [2.0, -2.0], 0.0, 0.6) else { panic!() };
        assert!((q[0].dhypot(q[1]) - 5.6).abs() < 1e-9 && q[0] > 0.0 && q[1] < 0.0);
    }

    #[test]
    fn a_post_on_a_corners_pavement_goes_behind_its_kerb() {
        // two streets along the axes, 4 m either side of their lines, a kerb of 6 m radius between them
        let w = [road(0.0, 0.0, 4.0, 0.0, false),
                 Way::new(vec![[0.0, -50.0, 0.0], [0.0, 50.0, 0.0]], 4.0, -4.0, 4.0, false)];
        let mut ring = vec![[0.0, 0.0, 0.0]];
        ring.extend((0..=12).map(|k| {
            let a = (180.0 + 7.5 * k as f64).to_radians();
            [10.0 + 6.0 * a.dcos(), 10.0 + 6.0 * a.dsin(), 0.0]
        }));
        let c = [Corner { ring: &ring }];
        let q = corner_post(&w, &c, [4.6, 4.6], 0.0, 1.2).unwrap();
        assert!(((q[0] - 10.0).dhypot(q[1] - 10.0) - 4.8).abs() < 0.02, "{q:?}");
        assert_eq!(corner_post(&w, &c, [7.0, 7.0], 0.0, 1.2), None);     // (behind the kerb already)
        assert_eq!(corner_post(&w, &c, [4.6, 4.6], 6.0, 1.2), None);     // (on a bridge over it)
    }

    #[test]
    fn a_tunnel_at_street_level_is_a_street_there() {
        assert_eq!(street_runs(&[0.2, 0.0, -0.3, 0.1]), [(0, 3)]);
        assert_eq!(street_runs(&[0.0, 0.5, 3.0, 6.0, 6.0, 3.0, 0.5]), [(0, 2), (5, 6)]);
        assert!(street_runs(&[5.0, 6.0, f64::NAN]).is_empty() && street_runs(&[]).is_empty());
    }

    #[test]
    fn a_module_across_the_lanes_goes_and_one_along_the_edge_stays() {
        let w = [road(0.0, 0.0, 5.0, 1.5, true)];
        assert!(module(&w, [0.0, -1.5, 0.0], [0.0, 1.5, 0.0]));
        assert!(module(&w, [0.0, 3.0, 0.0], [2.1, 5.1, 0.0]));       // (one end in the outer lane)
        assert!(!module(&w, [0.0, 4.9, 0.0], [3.0, 4.9, 0.0]));
        assert!(!module(&w, [0.0, 3.2, 0.0], [3.0, 3.2, 0.0]));      // (at the lanes' edge)
        assert!(module(&w, [0.0, 0.5, 0.0], [3.0, 0.5, 0.0]));       // (along it, in a lane)
        assert!(!module(&w, [0.0, -1.5, 6.0], [0.0, 1.5, 6.0]));     // (a bridge's, over it)
        let two = [road(0.0, 0.0, 5.0, 0.0, false)];
        assert!(!module(&two, [0.0, 0.0, 0.0], [3.0, 0.0, 0.0]));    // (a two-way road's centre barrier)
        assert!(module(&two, [0.0, -1.5, 0.0], [0.0, 1.5, 0.0]));
    }
}
