//! roads.TunnelProfiles._measured_joints: an arm that leaves a road at a joint inside a hill keeps that road's height
//! for as long as their lanes overlap. The road survey gives each its own heights: the arms of Tromsø's upper
//! roundabout started down at once, 0.3 to 0.4 m under the ring's floor where that still reached into their lane, and
//! the ring's edge stopped a car. IEEE arithmetic, sqrt and comparisons only, no hash order.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// m: floors further apart are two levels, no road and its arm.
const LEVELS_M: f64 = 1.0;
/// m from the joint an arm is followed at most.
const REACH_M: f64 = 40.0;
/// How steeply an arm goes back to its own floor once it is clear, and the most it may take where it is short.
const LET_GRADE: f64 = 0.02;
const MAX_GRADE: f64 = 0.08;
/// m: how far clear of the road an arm's lanes are before it goes its own way.
const CLEAR_M: f64 = 0.5;
const STEP_ALONG_M: f64 = 1.0;
/// m: a smaller step is none.
const STEP_M: f64 = 0.02;

pub struct Net<'a> {
    pub xy: &'a [[f64; 2]],
    pub starts: &'a [usize],
    pub half: &'a [f64],
    /// per end (2 * part + 0 start / 1 end): its joint (< 0 none), the part whose middle it lies on (< 0 none), the
    /// height it is brought to (NaN none)
    pub node: &'a [i64],
    pub side: &'a [i64],
    pub meet: &'a [f64],
}

/// The distance from p to part j's line and the height there; None where the nearest point is one of its two ends (the
/// road goes on from there, it does not run beside).
fn beside(n: &Net, z: &[f64], j: usize, p: [f64; 2]) -> Option<(f64, f64)> {
    let (a, b) = (n.starts[j], n.starts[j + 1]);
    let mut best = (f64::INFINITY, f64::NAN, false);
    for k in a..b.saturating_sub(1) {
        let (u, v) = (n.xy[k], n.xy[k + 1]);
        let (dx, dy) = (v[0] - u[0], v[1] - u[1]);
        let l2 = dx * dx + dy * dy;
        if l2 <= 0.0 {
            continue;
        }
        let raw = ((p[0] - u[0]) * dx + (p[1] - u[1]) * dy) / l2;
        let t = raw.clamp(0.0, 1.0);
        let (ox, oy) = (p[0] - u[0] - t * dx, p[1] - u[1] - t * dy);
        let d = (ox * ox + oy * oy).sqrt();
        if d < best.0 {
            best = (d, z[k] + t * (z[k + 1] - z[k]), !((raw < 0.0 && k == a) || (raw > 1.0 && k + 2 == b)));
        }
    }
    (best.2 && best.1.is_finite()).then_some((best.0, best.1))
}

/// The floors z with each arm raised or lowered to the road it leaves while their lanes overlap; of two that part, the
/// one further from the joint's height there is the arm. Its two ends stay as they are.
pub fn arms_level(n: &Net, z: &[f64]) -> Vec<f64> {
    let parts = n.half.len();
    let mut out = z.to_vec();
    for i in 0..parts {
        let (a, b) = (n.starts[i], n.starts[i + 1]);
        if b < a + 3 {
            continue;
        }
        // (moved from both of its ends: a point goes the further of the two, not their sum)
        let mut by = vec![0.0_f64; b - a];
        for e in 0..2 {
            let (end, meet) = (2 * i + e, n.meet[2 * i + e]);
            if !meet.is_finite() {
                continue;
            }
            let on: Vec<(usize, bool)> = (0..parts).filter(|&j| j != i).filter_map(|j| {
                let side = n.side[end] == j as i64;
                (side || (n.node[end] >= 0 && (n.node[2 * j] == n.node[end] || n.node[2 * j + 1] == n.node[end])))
                    .then_some((j, side))
            }).collect();
            if on.is_empty() {
                continue;
            }
            let idx: Vec<usize> = if e == 0 { (a..b).collect() } else { (a..b).rev().collect() };
            let mut s = vec![0.0; idx.len()];
            for q in 1..idx.len() {
                let (u, v) = (n.xy[idx[q - 1]], n.xy[idx[q]]);
                s[q] = s[q - 1] + ((v[0] - u[0]) * (v[0] - u[0]) + (v[1] - u[1]) * (v[1] - u[1])).sqrt();
            }
            // every metre along it: (s, how far it moves to lie level with the road its lanes are deepest in)
            let len = s[s.len() - 1];
            let mut held: Vec<(f64, f64)> = vec![(0.0, 0.0)];
            let (mut seg, mut at) = (0, STEP_ALONG_M);
            while at < len.min(REACH_M) {
                while seg + 2 < s.len() && s[seg + 1] < at {
                    seg += 1;
                }
                let (u, v) = (idx[seg], idx[seg + 1]);
                let t = if s[seg + 1] > s[seg] { (at - s[seg]) / (s[seg + 1] - s[seg]) } else { 0.0 };
                let p = [n.xy[u][0] + t * (n.xy[v][0] - n.xy[u][0]), n.xy[u][1] + t * (n.xy[v][1] - n.xy[u][1])];
                let zi = z[u] + t * (z[v] - z[u]);
                if !zi.is_finite() {
                    break;
                }
                let mut best: Option<(f64, f64, bool)> = None;
                for &(j, side) in &on {
                    if let Some((d, zj)) = beside(n, z, j, p) {
                        let gap = d - n.half[i] - n.half[j];
                        if gap < CLEAR_M && (zj - zi).abs() < LEVELS_M && best.is_none_or(|w| gap < w.0) {
                            best = Some((gap, zj, side));
                        }
                    }
                }
                if let Some((_, zj, side)) = best {
                    let arm = side || (zi - meet).abs() >= (zj - meet).abs();
                    held.push((at, if arm { zj - zi } else { 0.0 }));
                }
                at += STEP_ALONG_M;
            }
            let (last, off) = held[held.len() - 1];
            if held.iter().all(|h| h.1.abs() < STEP_M) {
                continue;
            }
            let room = len - last;
            let grade = LET_GRADE.max(off.abs() / room);
            // (too short to go back to its own floor: it goes as far as it can)
            let cut = if grade > MAX_GRADE { MAX_GRADE / grade } else { 1.0 };
            let mut h = 0;
            for q in 1..idx.len() - 1 {
                while h + 1 < held.len() && held[h + 1].0 <= s[q] {
                    h += 1;
                }
                let move_ = if s[q] >= last {
                    off.signum() * (off.abs() - grade * (s[q] - last)).max(0.0)
                } else {
                    let (u, v) = (held[h], held[h + 1]);
                    u.1 + (v.1 - u.1) * (s[q] - u.0) / (v.0 - u.0)
                };
                let at = &mut by[idx[q] - a];
                if (cut * move_).abs() > at.abs() {
                    *at = cut * move_;
                }
            }
        }
        for (z, m) in out[a..b].iter_mut().zip(&by).filter(|(z, _)| z.is_finite()) {
            *z += m;
        }
    }
    out
}

/// arms_level: xy flat, starts n + 1 offsets, 2 n ends (node, side, meet).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_arms_level<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                              starts: PyReadonlyArray1<'py, i64>, half: PyReadonlyArray1<'py, f64>,
                              node: PyReadonlyArray1<'py, i64>, side: PyReadonlyArray1<'py, i64>,
                              meet: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let xy: Vec<[f64; 2]> = xy.as_array().to_vec().chunks_exact(2).map(|p| [p[0], p[1]]).collect();
    let (z, half, meet) = (z.as_array().to_vec(), half.as_array().to_vec(), meet.as_array().to_vec());
    let (node, side) = (node.as_array().to_vec(), side.as_array().to_vec());
    let st: Vec<usize> = starts.as_array().iter().filter_map(|&v| usize::try_from(v).ok()).collect();
    let n = half.len();
    let fits = st.len() == n + 1 && starts.as_array().len() == n + 1 && st.windows(2).all(|w| w[0] <= w[1])
        && st[n] == z.len() && xy.len() == z.len() && node.len() == 2 * n && side.len() == 2 * n && meet.len() == 2 * n;
    if !fits {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_arms_level: the parts' arrays do not fit"));
    }
    let net = Net { xy: &xy, starts: &st, half: &half, node: &node, side: &side, meet: &meet };
    Ok(arms_level(&net, &z).into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A level road along x (two parts that meet at x = 0) and an arm leaving it there at 45 degrees, falling at once.
    fn fork(fall: f64) -> (Vec<[f64; 2]>, Vec<usize>, Vec<f64>) {
        let mut xy: Vec<[f64; 2]> = (0..9).map(|i| [-32.0 + 4.0 * i as f64, 0.0]).collect();
        xy.extend((0..9).map(|i| [4.0 * i as f64, 0.0]));
        xy.extend((0..13).map(|i| [2.0 * i as f64, 2.0 * i as f64]));
        let mut z = vec![8.0; 18];
        z.extend((0..13).map(|i| 8.0 - (fall * i as f64).min(0.5)));
        (xy, vec![0, 9, 18, 31], z)
    }

    fn run(fall: f64, meet: f64) -> (Vec<f64>, Vec<f64>) {
        let (xy, starts, z) = fork(fall);
        let n = Net { xy: &xy, starts: &starts, half: &[4.0; 3], node: &[-1, 0, 0, -1, 0, -1], side: &[-1; 6],
                      meet: &[f64::NAN, meet, meet, f64::NAN, meet, f64::NAN] };
        (arms_level(&n, &z), z)
    }

    #[test]
    fn an_arm_keeps_the_roads_height_while_their_lanes_overlap() {
        let (out, z) = run(0.1, 8.0);
        assert_eq!(out[..18], z[..18], "the road stays");
        // (9.5 m apart after 4 points: level up to there, then down no steeper than MAX_GRADE over its own fall)
        assert!(out[18..22].iter().all(|v| (v - 8.0).abs() < 1e-9), "{:?}", &out[18..]);
        assert!(out[22..].windows(2).all(|w| w[1] <= w[0] + 1e-9 && w[0] - w[1] < 0.1 + 0.08 * 2.9));
        assert_eq!(out[30], z[30], "its other end stays");
    }

    #[test]
    fn no_joint_or_another_level_changes_nothing() {
        let (out, z) = run(0.1, f64::NAN);
        assert_eq!(out, z);
        let (xy, starts, mut z) = fork(0.0);
        for v in &mut z[19..] {
            *v = 5.0;
        }
        let n = Net { xy: &xy, starts: &starts, half: &[4.0; 3], node: &[-1, 0, 0, -1, 0, -1], side: &[-1; 6], meet: &[8.0; 6] };
        assert_eq!(arms_level(&n, &z), z);
    }
}
