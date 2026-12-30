//! Bridge chain distances, heights and the tie between a ramp and the deck it
//! leaves. Parts and ends are processed in input order; later parts see the
//! heights already assigned to earlier ones.
use crate::chaingraph::EndJoin;
use crate::dm::{interp1, Dm};
use crate::underpass::dijkstra_by;

pub type P = [f64; 2];
pub struct Line {
    x: Vec<f64>,
    y: Vec<f64>,
    pub s: Vec<f64>,
    pub single: bool,
}

impl Line {
    pub fn new(x: Vec<f64>, y: Vec<f64>, single: bool) -> Self {
        let mut s = Vec::with_capacity(x.len());
        if !x.is_empty() {
            s.push(0.);
        }
        for i in 1..x.len() {
            let dx = x[i] - x[i - 1];
            let dy = y[i] - y[i - 1];
            let at = if single {
                // diff and cumsum keep the line's dtype. dnp.hypot uses the
                // double kernel and converts its result to that dtype.
                ((s[i - 1] as f32) + (dx as f32 as f64).dhypot(dy as f32 as f64) as f32) as f64
            } else {
                s[i - 1] + dx.dhypot(dy)
            };
            s.push(at);
        }
        Self { x, y, s, single }
    }
    pub fn points(&self) -> Vec<P> {
        (0..self.x.len()).map(|i| self.point(i)).collect()
    }

    fn point(&self, k: usize) -> P {
        [self.x[k], self.y[k]]
    }
    fn end(&self, last: bool) -> P {
        self.point(if last { self.x.len() - 1 } else { 0 })
    }
    fn length(&self) -> f64 {
        self.s[self.s.len() - 1]
    }

    /// Return the distance, segment index and interpolation weight. Keep the
    /// first minimum (including a NaN); equal candidates never displace it.
    fn project(&self, q: P) -> (f64, usize, f64) {
        let mut best = (f64::INFINITY, 0, 0.);
        for k in 0..self.x.len() - 1 {
            let [x, y] = self.point(k);
            let dx = self.x[k + 1] - x;
            let dy = self.y[k + 1] - y;
            let t = (((q[0] - x) * dx + (q[1] - y) * dy) / (dx * dx + dy * dy).max(1e-12))
                .clamp(0., 1.);
            let d = (q[0] - (x + t * dx)).dhypot(q[1] - (y + t * dy));
            if k == 0 || d < best.0 || d.is_nan() {
                best = (d, k, t);
                if d.is_nan() {
                    break;
                }
            }
        }
        best
    }
}

pub fn pinned(p: P, pins: &[P], radius: f64) -> bool {
    pins.iter()
        .any(|q| (q[0] - p[0]).dhypot(q[1] - p[1]) < radius)
}

pub struct Chain {
    pub edges: Vec<(usize, usize, Line)>,
    pub nodes: Vec<P>,
    pub ends: Vec<usize>,
    adj: Vec<Vec<(usize, (f64, bool))>>,
}

impl Chain {
    pub fn new(lines: Vec<Line>, pins: &[P], radius: f64) -> Self {
        let mut nodes = Vec::new();
        let mut join = EndJoin::new(0.5);
        let mut node = |p: P| {
            let (k, new) = join.join(p[0], p[1]);
            if new {
                nodes.push(p);
            }
            k
        };
        let edges: Vec<_> = lines
            .into_iter()
            .map(|l| (node(l.end(false)), node(l.end(true)), l))
            .collect();
        let mut adj = vec![vec![]; nodes.len()];
        for (a, b, l) in &edges {
            let weight = (l.length(), l.single);
            adj[*a].push((*b, weight));
            adj[*b].push((*a, weight));
        }
        let ends = (0..nodes.len())
            .filter(|&k| adj[k].len() == 1 || pinned(nodes[k], pins, radius))
            .collect();
        Self {
            edges,
            nodes,
            ends,
            adj,
        }
    }

    fn walk(&self, mut visit: impl FnMut(usize, &[f64], &[usize])) {
        let mut touched = Vec::new();
        let mut single = vec![false; self.nodes.len()];
        let mut d = vec![f64::INFINITY; self.nodes.len()];
        for (index, &e) in self.ends.iter().enumerate() {
            // A path of float32 edges accumulates in float32 until the first
            // double edge. Distances exposed to the caller are always doubles.
            single[e] = true;
            dijkstra_by(
                &self.adj,
                &[(e, 0.)],
                f64::INFINITY,
                &mut d,
                &mut touched,
                |dd, u, v, (w, f32_edge), old| {
                    let narrow = single[u] && f32_edge;
                    let nd = if narrow {
                        (dd as f32 + w as f32) as f64
                    } else {
                        dd + w
                    };
                    if nd < old {
                        single[v] = narrow;
                    }
                    nd
                },
            );
            visit(index, &d, &touched);
            for v in touched.drain(..) {
                d[v] = f64::INFINITY;
            }
        }
    }

    pub fn distances(&self) -> Vec<Vec<f64>> {
        let mut dist = Vec::with_capacity(self.ends.len());
        self.walk(|_, d, _| dist.push(d.to_vec()));
        dist
    }

    pub fn heights(&self, z: &[f64]) -> Vec<Vec<f64>> {
        // Fold one shortest-path tree at a time into the joint heights. Only
        // the tunnel caller requests the full end-by-node distance matrix.
        let mut sums = vec![Average::default(); self.nodes.len()];
        self.walk(|k, d, touched| {
            for &i in touched {
                sums[i].add(d[i], z[k]);
            }
        });
        let mut fallback = None;
        self.edges
            .iter()
            .map(|(a, b, l)| {
                let (za, zb) = (sums[*a].height(), sums[*b].height());
                let length = l.length();
                if za.is_finite() && zb.is_finite() && length > 0. {
                    l.s.iter()
                        .map(|&s| {
                            let f = if l.single {
                                (s as f32 / length as f32) as f64
                            } else {
                                s / length
                            };
                            za + (zb - za) * f
                        })
                        .collect()
                } else if sums[*a].den == 0. && sums[*b].den == 0. {
                    vec![f64::NAN; l.s.len()]
                } else if length == 0. && a == b {
                    vec![za; l.s.len()]
                } else {
                    // A nonfinite sample needs the original pointwise weights.
                    let dist = fallback.get_or_insert_with(|| self.distances());
                    l.s.iter()
                        .map(|&s| {
                            let back = if l.single {
                                (length - s) as f32 as f64
                            } else {
                                length - s
                            };
                            let mut avg = Average::default();
                            for (d, &h) in dist.iter().zip(z) {
                                avg.add((d[*a] + s).min(d[*b] + back), h);
                            }
                            avg.height()
                        })
                        .collect()
                }
            })
            .collect()
    }
}

#[derive(Default, Clone)]
struct Average {
    num: f64,
    den: f64,
}
impl Average {
    fn add(&mut self, path: f64, h: f64) {
        if path.is_finite() {
            let w = 1. / path.max(1e-6);
            self.num += w * h;
            self.den += w;
        }
    }
    fn height(&self) -> f64 {
        if self.den > 0. {
            self.num / self.den.max(1e-12)
        } else {
            f64::NAN
        }
    }
}

pub struct Spec {
    pub width: f64,
    pub link: bool,
    pub measured: bool,
}
pub struct Tie {
    pub join: f64,
    pub min_span: f64,
    pub grade: f64,
    pub measured: f64,
}

fn beside(i: usize, last: bool, lines: &[Line], specs: &[Spec]) -> Option<usize> {
    let part = &lines[i];
    let p = part.end(last);
    let mut preview = None;
    let mut best = None;
    for (j, other) in lines.iter().enumerate() {
        if i == j || other.x.len() < 2 {
            continue;
        }
        let (a, b) = (&specs[i], &specs[j]);
        if !(a.link && !b.link || a.link == b.link && a.width < b.width - 0.5) {
            continue;
        }
        if other.project(p).0 > b.width / 2. + 1. {
            continue;
        }
        let q = preview.get_or_insert_with(|| {
            let s = if last { part.length() - 15. } else { 15. };
            [interp1(s, &part.s, &part.x), interp1(s, &part.s, &part.y)]
        });
        let d = other.project(*q).0;
        if best.is_none_or(|(old, _)| d < old) {
            best = Some((d, j));
        }
    }
    best.map(|(_, j)| j)
}

fn fixed(p: P, i: usize, j: usize, lines: &[Line], width: f64) -> bool {
    for (k, l) in lines.iter().enumerate() {
        if k == i || k == j || l.x.len() < 2 {
            continue;
        }
        for q in [l.end(false), l.end(true)] {
            if (q[0] - p[0]).dhypot(q[1] - p[1]) <= 1. {
                return true;
            }
        }
    }
    lines[j].project(p).0 > width / 2. + 1.
}

#[cfg(test)]
pub fn tie(lines: &[Line], z: &mut [Vec<f64>], specs: &[Spec], cfg: Tie) {
    tie_ends(lines, z, specs, &vec![false; lines.len()], cfg);
}

pub fn tie_ends(
    lines: &[Line],
    z: &mut [Vec<f64>],
    specs: &[Spec],
    locked: &[bool],
    cfg: Tie,
) -> Vec<bool> {
    let mut held = vec![false; 2 * lines.len()];
    for (i, l) in lines.iter().enumerate() {
        let n = l.x.len();
        if n < 2 || locked[i] {
            continue;
        }
        let mut own = None;
        for last in [false, true] {
            let Some(j) = beside(i, last, lines, specs) else {
                continue;
            };
            let a = &specs[i];
            let b = &specs[j];
            let far = fixed(l.end(!last), i, j, lines, b.width);
            let initial = own.get_or_insert_with(|| z[i].clone());
            let index = |t: usize| if last { n - 1 - t } else { t };
            let (s0, s_far) = (l.s[index(0)], l.s[index(n - 1)]);
            let mut delta: f64 = 0.;
            for t in 0..n {
                let k = index(t);
                let (d, r, f) = lines[j].project(l.point(k));
                let h = z[j][r] + f * (z[j][r + 1] - z[j][r]);
                let limit = if a.measured {
                    cfg.measured
                } else {
                    2. + (l.s[k] - s0).abs() * 0.1
                };
                if d - (a.width + b.width) / 2. >= cfg.join
                    || (h - z[i][k]).abs() > limit
                    || (far
                        && (s_far - l.s[k]).abs()
                            < cfg.min_span.max((h - initial[k]).abs() / cfg.grade))
                {
                    // Separate levels and abutments keep their own profile.
                    // Fade the last correction only up to the fixed far end.
                    if delta.abs() >= 1e-3 || delta.is_nan() {
                        let mut span = cfg.min_span.max(delta.abs() / cfg.grade);
                        if far {
                            span = span.min((s_far - l.s[k]).abs().max(1e-3));
                        }
                        for step in t..n {
                            let v = index(step);
                            let along = (l.s[v] - l.s[k]).abs();
                            if along >= span {
                                break;
                            }
                            z[i][v] += delta * (1. - along / span);
                        }
                    }
                    break;
                }
                delta = h - z[i][k];
                z[i][k] = h;
                if t == 0 {
                    held[2 * i + usize::from(last)] = true;
                }
            }
        }
    }
    held
}

#[cfg(test)]
mod tests {
    use super::*;
    fn line(from: f64, to: f64) -> Line {
        Line::new(vec![from, to], vec![0., 0.], false)
    }

    #[test]
    fn pins_are_strict_and_sampled_once() {
        let graph = Chain::new(vec![line(0., 3.), line(3., 6.)], &[[3., 1.]], 1.);
        assert_eq!(graph.ends, [0, 2]);
        assert_eq!(graph.distances(), [vec![0., 3., 6.], vec![6., 3., 0.]]);
        let pinned = Chain::new(vec![line(0., 3.), line(3., 6.)], &[[3., 0.5]], 1.);
        assert_eq!(pinned.ends, [0, 1, 2]);
    }

    #[test]
    fn isolated_loop_has_no_heights() {
        let graph = Chain::new(vec![line(0., 1.), line(3., 4.), line(4., 3.)], &[], 1.);
        let z = graph.heights(&[2., 4.]);
        assert!(z[0].iter().all(|v| v.is_finite()));
        assert!(z[1].iter().chain(&z[2]).all(|v| v.is_nan()));
    }

    #[test]
    fn measured_ramp_ties_only_within_tolerance() {
        let parts = [line(0., 100.), line(0., 100.)];
        let specs = [
            Spec {
                width: 16.,
                link: false,
                measured: false,
            },
            Spec {
                width: 8.,
                link: true,
                measured: true,
            },
        ];
        for (height, expected) in [(9.5, 10.), (9.49, 9.49)] {
            let mut z = vec![vec![10.; 2], vec![height; 2]];
            tie(
                &parts,
                &mut z,
                &specs,
                Tie {
                    join: 6.,
                    min_span: 20.,
                    grade: 0.025,
                    measured: 0.5,
                },
            );
            assert_eq!(z[1], [expected, expected]);
        }
    }
}
