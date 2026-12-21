//! Group unrelated decks and propagate solved heights and grades through junctions.
use crate::dm::{interp1, Dm};

pub type Edge = (usize, usize, f64);
pub type Step = (usize, bool);
pub type Point = [f64; 2];
pub type End = (f64, f64);

/// Edge groups in first-appearance order, and each edge's (group, local index).
pub struct Groups {
    pub parts: Vec<Vec<usize>>,
    pub index: Vec<(usize, usize)>,
}

impl Groups {
    pub fn new(nodes: usize, edges: &[Edge]) -> Self {
        fn root(parent: &mut [usize], mut a: usize) -> usize {
            while parent[a] != a {
                parent[a] = parent[parent[a]];
                a = parent[a];
            }
            a
        }
        let mut parent: Vec<_> = (0..nodes).collect();
        for &(a, b, _) in edges {
            let x = root(&mut parent, a);
            parent[x] = root(&mut parent, b);
        }
        let mut parts = Vec::new();
        let mut index = Vec::with_capacity(edges.len());
        let mut groups = vec![None; nodes];
        for (k, &(a, _, _)) in edges.iter().enumerate() {
            let group = *groups[root(&mut parent, a)].get_or_insert_with(|| {
                parts.push(Vec::new());
                parts.len() - 1
            });
            index.push((group, parts[group].len()));
            parts[group].push(k);
        }
        Self { parts, index }
    }
}

pub fn direction([x, y]: Point) -> Point {
    let scale = x.dhypot(y).max(1e-9);
    [x / scale, y / scale]
}

/// np.gradient(f, s) at a single sampled station. The uniform-spacing
/// shortcut uses exact equality of every adjacent difference, as NumPy does.
fn gradient(s: &[f64], uniform: bool, i: usize, f: impl Fn(usize) -> f64) -> f64 {
    if i == 0 {
        return (f(1) - f(0)) / (s[1] - s[0]);
    }
    if i + 1 == s.len() {
        return (f(i) - f(i - 1)) / (s[i] - s[i - 1]);
    }
    let d = s[i] - s[i - 1];
    if uniform {
        return (f(i + 1) - f(i - 1)) / (2. * d);
    }
    let e = s[i + 1] - s[i];
    let a = -e / (d * (d + e));
    let b = (e - d) / (d * e);
    let c = d / (e * (d + e));
    a * f(i - 1) + b * f(i) + c * f(i + 1)
}

struct Junction {
    height: f64,
    arrivals: Vec<(Point, f64)>,
}
pub struct Solved(Vec<Option<Junction>>);
impl Solved {
    pub fn new(n: usize) -> Self {
        Self((0..n).map(|_| None).collect())
    }

    pub fn contains(&self, node: usize) -> bool {
        self.0[node].is_some()
    }

    /// A previously solved part fixes the height. Use its most closely aligned
    /// approach grade, breaking ties by arrival order and forward before reverse.
    pub fn end(&self, node: usize, d: Point) -> Option<End> {
        let solved = self.0[node].as_ref()?;
        let mut best = None;
        for &(v, grade) in &solved.arrivals {
            let dot = v[0] * d[0] + v[1] * d[1];
            if best.is_none_or(|(prev, _)| dot > prev) {
                best = Some((dot, grade));
            }
        }
        Some((solved.height, best?.1))
    }

    /// Only evaluate gradients at graph nodes. Previously each path allocated
    /// a complete XY gradient and a complete grade array on its metre grid.
    pub fn record(&mut self, edges: &[Edge], order: &[Step], s: &[f64], z: &[f64], xy: &[f64]) {
        let first = s[1] - s[0];
        let uniform = s.windows(2).all(|v| v[1] - v[0] == first);
        let mut visit = |node: usize, at: f64| {
            let j = s.partition_point(|&x| x < at).min(s.len() - 1);
            let grade = gradient(s, uniform, j, |i| z[i]);
            let [x, y] = direction([
                gradient(s, uniform, j, |i| xy[2 * i]),
                gradient(s, uniform, j, |i| xy[2 * i + 1]),
            ]);
            let junction = self.0[node].get_or_insert_with(|| Junction {
                height: interp1(at, s, z),
                arrivals: Vec::new(),
            });
            junction.arrivals.push(([x, y], grade));
            junction.arrivals.push(([-x, -y], -grade));
        };
        let mut offset = 0.;
        let mut end = 0;
        for &(k, rev) in order {
            let (a, b, length) = edges[k];
            visit(if rev { b } else { a }, offset);
            end = if rev { a } else { b };
            offset += length;
        }
        visit(end, offset);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn connected_parts_keep_input_order() {
        let groups = Groups::new(5, &[(1, 2, 2.), (3, 4, 1.), (0, 1, 3.)]);
        assert_eq!(groups.parts, [vec![0, 2], vec![1]]);
        assert_eq!(groups.index, [(0, 0), (1, 0), (0, 1)]);
    }
    #[test]
    fn station_gradient_on_uneven_grid() {
        let s = [0., 1., 3.];
        assert_eq!(gradient(&s, false, 1, |i| s[i] * s[i]), 2.);
        assert_eq!(gradient(&s, false, 2, |i| s[i] * s[i]), 4.);
    }
    #[test]
    fn opposite_approach_reverses_grade() {
        let mut state = Solved::new(3);
        state.record(
            &[(0, 1, 1.), (2, 1, 1.)],
            &[(0, false), (1, true)],
            &[0., 1., 2.],
            &[1., 2., 3.],
            &[0., 0., 1., 0., 2., 0.],
        );
        assert_eq!(state.end(1, [1., 0.]), Some((2., 1.)));
        assert_eq!(state.end(1, [-1., 0.]), Some((2., -1.)));
        assert_eq!(state.end(1, [0., 1.]), Some((2., 1.)));
    }
}
