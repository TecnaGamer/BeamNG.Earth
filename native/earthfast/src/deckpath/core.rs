//! Geometry and clearance constraints along a directed chain of bridge parts.
use crate::dm::{interp, interp1, Dm};
use std::collections::BTreeMap;

pub type Point = [f64; 2];
pub type End = (f64, f64);
pub type Ends = (Option<End>, Option<End>);

/// At most two incident edges per node. Walk each once instead of searching all
/// unused edges from scratch at each step. A disconnected cycle still fails.
pub fn simple_path(nodes: usize, edges: &[(usize, usize)]) -> Option<Vec<(usize, bool)>> {
    if nodes != edges.len() + 1 {
        return None;
    }
    let mut incident = vec![[usize::MAX; 2]; nodes];
    for (k, &(a, b)) in edges.iter().enumerate() {
        for u in [a, b] {
            let entry = incident.get_mut(u)?;
            if entry[0] == usize::MAX {
                entry[0] = k;
            } else if entry[1] == usize::MAX {
                entry[1] = k;
            } else {
                return None;
            }
        }
    }
    let mut ends = incident
        .iter()
        .enumerate()
        .filter(|(_, v)| v[0] != usize::MAX && v[1] == usize::MAX);
    let mut at = ends.next()?.0;
    ends.next()?;
    if ends.next().is_some() {
        return None;
    }
    let mut path = Vec::with_capacity(edges.len());
    let mut prev = usize::MAX;
    for _ in edges {
        let [first, second] = incident[at];
        let k = if first == prev { second } else { first };
        let &(a, b) = edges.get(k)?;
        path.push((k, at == b && a != b));
        at = if at == b { a } else { b };
        prev = k;
    }
    Some(path)
}

fn arcs(p: &[Point]) -> Vec<f64> {
    let mut out = Vec::with_capacity(p.len());
    out.push(0.);
    for (i, ab) in p.windows(2).enumerate() {
        out.push(out[i] + (ab[1][0] - ab[0][0]).dhypot(ab[1][1] - ab[0][1]));
    }
    out
}

pub fn direction(mut p: Vec<Point>, start: bool, look: f64) -> Point {
    if !start {
        p.reverse();
    }
    let s = arcs(&p);
    let t = look.min(s[s.len() - 1]);
    let delta = |k: usize| {
        let points: Vec<_> = p.iter().map(|v| v[k]).collect();
        let q = interp1(t, &s, &points);
        if start {
            q - p[0][k]
        } else {
            p[0][k] - q
        }
    };
    let (a, b) = (delta(0), delta(1));
    let n = a.dhypot(b);
    if n > 1e-9 {
        [a / n, b / n]
    } else {
        [0.; 2]
    }
}

fn approach(p: Point, q: Point) -> Point {
    let (x, y) = (p[0] - q[0], p[1] - q[1]);
    let d = x.dhypot(y).max(1e-9);
    [p[0] + x / d * 12., p[1] + y / d * 12.]
}

pub fn longest(parts: impl Iterator<Item = (i64, f64)>) -> Option<i64> {
    parts
        .reduce(|(k, len), (j, v)| {
            if v > len || (v == len && j < k) {
                (j, v)
            } else {
                (k, len)
            }
        })
        .map(|v| v.0)
}

struct Part {
    offset: f64,
    reverse: bool,
    arc: Vec<f64>,
}
impl Part {
    fn length(&self) -> f64 {
        self.arc[self.arc.len() - 1]
    }
    fn station(&self, x: f64) -> f64 {
        self.offset + if self.reverse { self.length() - x } else { x }
    }
}

pub struct Path {
    parts: BTreeMap<i64, Part>,
    pub stations: Vec<f64>,
    pub query: Vec<Point>,
}

impl Path {
    pub fn make(lines: Vec<(i64, bool, Vec<Point>)>, step: f64) -> Result<Option<Self>, &'static str> {
        if lines.is_empty() {
            return Err("need at least one array to concatenate");
        }
        let mut parts = BTreeMap::new();
        let mut points = Vec::new();
        let mut offset = 0.;
        for (i, (k, reverse, mut p)) in lines.into_iter().enumerate() {
            // A part's stations always use its original direction. The joined line
            // is measured independently as neighbouring endpoints can be offset.
            let part = Part {
                offset,
                reverse,
                arc: arcs(&p),
            };
            offset += part.length();
            parts.insert(k, part);
            if reverse {
                p.reverse();
            }
            points.extend(p.into_iter().skip(usize::from(i != 0)));
        }
        if points.len() < 2 {
            return Ok(None);
        }
        let arc = arcs(&points);
        let last = points.len() - 1;
        let length = arc[last];
        if length < 1. {
            return Ok(None);
        }
        let count = (length / step - 1e-9).ceil();
        if count.is_nan() {
            return Err("cannot convert float NaN to integer");
        }
        if count.is_infinite() {
            return Err("cannot convert float infinity to integer");
        }
        let n = (count as usize).max(2);
        let mut stations = Vec::new();
        stations
            .try_reserve(n.saturating_add(1))
            .map_err(|_| "Maximum allowed size exceeded")?;
        let spacing = length / n as f64;
        stations.extend((0..n).map(|j| j as f64 * spacing));
        stations.push(length);
        let sample = |k: usize| {
            let column: Vec<_> = points.iter().map(|v| v[k]).collect();
            interp(&stations, &arc, &column, None, None)
        };
        let mut query = Vec::with_capacity(n + 3);
        query.extend(sample(0).into_iter().map(|x| [x, 0.]));
        for (p, y) in query.iter_mut().zip(sample(1)) {
            p[1] = y;
        }
        query.push(approach(points[0], points[1]));
        query.push(approach(points[last], points[last - 1]));
        Ok(Some(Self { parts, stations, query }))
    }

    pub fn crest(&self) -> Option<i64> {
        longest(self.parts.iter().map(|(&k, p)| (k, p.length())))
    }

    pub fn project(&self, k: i64, z: &[f64]) -> Vec<f64> {
        let p = &self.parts[&k];
        let stations: Vec<_> = p.arc.iter().map(|&v| p.station(v)).collect();
        interp(&stations, &self.stations, z, None, None)
    }
}

pub struct Rules {
    pub approach: f64,
    pub reach: f64,
    pub junction: f64,
    pub grade: f64,
    pub half: f64,
    pub corridor: f64,
}
pub struct Constraints {
    pub start: End,
    pub end: End,
    pub required: Vec<f64>,
    pub cap: Vec<f64>,
}

fn maximum(a: f64, b: f64) -> f64 {
    if a > b || a.is_nan() {
        a
    } else {
        b
    }
}

impl Path {
    #[allow(clippy::too_many_arguments)]
    pub fn constrain(
        &self,
        g: &[f64],
        ends: Ends,
        lift: f64,
        crossings: &[(i64, f64, f64, f64, bool)],
        spans: &[(i64, f64, f64, f64)],
        rules: &Rules,
    ) -> Constraints {
        let s = &self.stations;
        let n = s.len();
        let length = s[n - 1];
        let clipped = |v: f64| v.clamp(-rules.approach, rules.approach);
        let start = ends.0.unwrap_or_else(|| (g[0], clipped((g[0] - g[n]) / 12.)));
        let end = ends
            .1
            .unwrap_or_else(|| (g[n - 1], clipped((g[n + 1] - g[n - 1]) / 12.)));
        let mut required: Vec<_> = g[..n].iter().map(|v| v + lift).collect();
        let mut cap = vec![f64::INFINITY; n];
        for &(k, at, height, clear, road) in crossings {
            let Some(part) = self.parts.get(&k) else { continue };
            let x = part.station(at);
            let left = if ends.0.is_none() { x } else { f64::INFINITY };
            let right = if ends.1.is_none() { length - x } else { f64::INFINITY };
            let distance = if right < left { right } else { left };
            let low = if end.0 < start.0 { end.0 } else { start.0 };
            // A road meeting the approach at grade caps height over the entire path.
            if road && distance <= rules.reach && low + rules.grade * distance < height + rules.junction {
                for (v, at) in cap.iter_mut().zip(s) {
                    let bound = height + rules.grade * (at - x).abs();
                    if !v.is_nan() && !(*v < bound) {
                        *v = bound;
                    }
                }
                continue;
            }
            // The metre grid is sorted. Compare the same differences as the
            // original absolute-distance mask, including the boundary tolerance.
            let width = rules.half.max(if road { rules.corridor } else { 0. }) + 1e-8;
            let lo = s.partition_point(|&v| x - v > width);
            let hi = s.partition_point(|&v| v - x <= width);
            let bound = height + clear + if road { 0.06 } else { 0. };
            for v in &mut required[lo..hi] {
                *v = maximum(*v, bound);
            }
        }
        for &(k, a, b, height) in spans {
            let Some(part) = self.parts.get(&k) else { continue };
            let (mut x, mut y) = (part.station(a), part.station(b));
            if y < x {
                std::mem::swap(&mut x, &mut y);
            }
            if x.is_nan() || y.is_nan() {
                continue;
            }
            let lo = s.partition_point(|&v| v < x - 1e-8);
            let hi = s.partition_point(|&v| v <= y + 1e-8);
            for v in &mut required[lo..hi] {
                *v = maximum(*v, height);
            }
        }
        Constraints {
            start,
            end,
            required,
            cap,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn line_or_cycle() {
        assert_eq!(
            simple_path(4, &[(1, 0), (1, 2), (3, 2)]),
            Some(vec![(0, true), (1, false), (2, true)])
        );
        assert_eq!(simple_path(5, &[(0, 1), (2, 3), (3, 4), (4, 2)]), None);
        assert_eq!(simple_path(4, &[(0, 1), (0, 2), (0, 3)]), None);
    }
    #[test]
    fn reversed_grid_and_equal_crest() {
        let p = Path::make(
            vec![
                (3, false, vec![[0., 0.], [5., 0.]]),
                (2, true, vec![[10., 0.], [5., 0.]]),
            ],
            1.,
        )
        .unwrap()
        .unwrap();
        assert_eq!(p.crest(), Some(2));
        assert_eq!(p.project(2, &p.stations), [10., 5.]);
        assert_eq!(p.query[11..], [[-12., 0.], [22., 0.]]);
    }
    #[test]
    fn at_grade_and_own_clearance() {
        let p = Path::make(vec![(0, false, vec![[0., 0.], [100., 0.]])], 1.)
            .unwrap()
            .unwrap();
        let rules = Rules {
            approach: 0.08,
            reach: 8.,
            junction: 1.,
            grade: 0.08,
            half: 8.,
            corridor: 20.,
        };
        let c = p.constrain(
            &[0.; 103],
            (None, None),
            0.05,
            &[(0, 1., 0., 4., true), (0, 50., 1., 4., false)],
            &[(0, 75., 70., 7.)],
            &rules,
        );
        assert_eq!(c.cap[1], 0.);
        assert_eq!(c.required[42], 5.);
        assert_eq!(c.required[41], 0.05);
        assert_eq!(c.required[70], 7.);
    }
}
