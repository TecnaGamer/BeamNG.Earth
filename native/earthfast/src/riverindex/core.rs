//! The low-water road index and directional river-way graph.
use std::collections::{HashMap, HashSet};

type Cell = (i64, i64);
pub type Point = [f64; 2];
pub type Segment = [f64; 5];

#[derive(Clone, Copy)]
struct Bounds {
    x: i64,
    y: i64,
    east: i64,
    north: i64,
}

impl Bounds {
    fn covers(self, (x, y): Cell) -> bool {
        self.x <= x && x <= self.east && self.y <= y && y <= self.north
    }

    fn cells(self) -> impl Iterator<Item = Cell> {
        (self.x..=self.east).flat_map(move |x| (self.y..=self.north).map(move |y| (x, y)))
    }

    fn count(self) -> usize {
        let nx = (self.x..=self.east).size_hint().0;
        let ny = (self.y..=self.north).size_hint().0;
        nx.saturating_mul(ny)
    }
}

pub struct Grid {
    step: f64,
    count: usize,
    buckets: HashMap<Cell, Vec<usize>>,
    long: Vec<(usize, Bounds)>,
}

fn cell(x: f64, step: f64) -> i64 {
    (x / step).floor() as i64
}

impl Grid {
    pub fn build(segments: &[Segment], step: f64) -> Option<Self> {
        if step <= 0. || !step.is_finite() {
            return None;
        }
        let mut grid = Self {
            step,
            count: segments.len(),
            buckets: HashMap::new(),
            long: Vec::new(),
        };
        for (i, &[ax, ay, bx, by, half]) in segments.iter().enumerate() {
            if !segments[i].iter().all(|z| z.is_finite()) {
                return None;
            }
            let b = Bounds {
                x: cell(ax.min(bx) - half, step),
                y: cell(ay.min(by) - half, step),
                east: cell(ax.max(bx) + half, step),
                north: cell(ay.max(by) + half, step),
            };
            // Avoid storing an entire map of empty corners for long diagonals.
            if b.count() > 4096 {
                grid.long.push((i, b));
            } else {
                for key in b.cells() {
                    grid.buckets.entry(key).or_default().push(i);
                }
            }
        }
        Some(grid)
    }

    /// Compatibility view for inspection. Normal distance queries never
    /// allocate a Python dictionary or a candidate set.
    pub fn snapshot(&self) -> HashMap<Cell, Vec<usize>> {
        let mut map = self.buckets.clone();
        for &(i, b) in &self.long {
            for key in b.cells() {
                map.entry(key).or_default().push(i);
            }
        }
        if !self.long.is_empty() {
            for ids in map.values_mut() {
                ids.sort_unstable();
            }
        }
        map
    }

    pub fn distances(
        &self,
        segments: &[Segment],
        points: &[Point],
        search: f64,
        hypot: fn(f64, f64) -> f64,
    ) -> Option<Vec<f64>> {
        if segments.len() != self.count || !search.is_finite() {
            return None;
        }
        let r = (search / self.step).ceil() as i64;
        let mut seen = vec![0; self.count];
        let mut out = Vec::with_capacity(points.len());
        for (i, &[x, y]) in points.iter().enumerate() {
            if !x.is_finite() || !y.is_finite() {
                return None;
            }
            let (gx, gy) = (cell(x, self.step), cell(y, self.step));
            let window = Bounds {
                x: gx.saturating_sub(r),
                y: gy.saturating_sub(r),
                east: gx.saturating_add(r),
                north: gy.saturating_add(r),
            };
            let mut best = f64::INFINITY;
            let mut visit = |j: usize| {
                if seen[j] == i + 1 || best <= 0. {
                    return;
                }
                seen[j] = i + 1;
                let [a, b, c, d, half] = segments[j];
                let (u, v) = (c - a, d - b);
                let t = (((x - a) * u + (y - b) * v) / (u * u + v * v).max(1e-9)).clamp(0., 1.);
                best = best.min(hypot(a + t * u - x, b + t * v - y) - half);
            };
            // Match the original search in buckets. It deliberately does
            // not clip distances at search_m after finding candidates.
            if window.count() <= self.buckets.len() {
                for key in window.cells() {
                    if let Some(ids) = self.buckets.get(&key) {
                        for &j in ids {
                            visit(j);
                        }
                    }
                }
            } else {
                for (&key, ids) in &self.buckets {
                    if window.covers(key) {
                        for &j in ids {
                            visit(j);
                        }
                    }
                }
            }
            for &(j, b) in &self.long {
                if r >= 0
                    && b.x <= window.east
                    && b.east >= window.x
                    && b.y <= window.north
                    && b.north >= window.y
                {
                    visit(j);
                }
            }
            out.push(best.max(0.));
        }
        Some(out)
    }
}

pub fn append_segments(
    out: &mut Vec<Segment>,
    parts: &[(usize, f64)],
    e: &[f64],
    n: &[f64],
) -> Option<()> {
    let mut start = 0usize;
    if e.len() != n.len() {
        return None;
    }
    for &(length, half) in parts {
        let end = start.checked_add(length)?;
        if end > e.len() {
            return None;
        }
        for i in start + 1..end {
            out.push([e[i - 1], n[i - 1], e[i], n[i], half]);
        }
        start = end;
    }
    (start == e.len()).then_some(())
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Id {
    Number(i64),
    Name(String),
}

pub struct Way {
    pub id: Id,
    pub kind: String,
    pub first: Point,
    pub last: Point,
}

/// Decimal endpoint agreement at seven places. Only a scaled half can
/// have lost the side of the rounding boundary in the multiplication.
/// Use the exact float's decimal rounding for that case.
fn quantized(x: f64) -> i64 {
    let scaled = x * 1e7;
    if scaled.fract().abs() == 0.5 {
        let precise = format!("{x:.7}").parse::<f64>().unwrap_or(x);
        return (precise * 1e7).round_ties_even() as i64;
    }
    scaled.round_ties_even() as i64
}

#[derive(Default)]
struct Junction {
    first: Option<usize>,
    arrivals: usize,
    departures: usize,
}

/// Non-branching ways chain only in the flow direction and within one
/// class. Deduplication is by feature id, even for multipart geometry.
pub fn chains(ways: &[Way]) -> Vec<(Vec<usize>, bool)> {
    let key = |p: Point| (quantized(p[0]), quantized(p[1]));
    let mut ends = Vec::with_capacity(ways.len());
    let mut graph = HashMap::<Cell, Junction>::new();
    for (i, w) in ways.iter().enumerate() {
        let start = graph.entry(key(w.first)).or_default();
        start.first = Some(i);
        start.departures += 1;
        let end = key(w.last);
        graph.entry(end).or_default().arrivals += 1;
        ends.push(end);
    }
    let mut prev = HashSet::new();
    let mut next = vec![None; ways.len()];
    for (i, k) in ends.iter().enumerate() {
        let junction = &graph[k];
        if junction.arrivals == 1 && junction.departures == 1 {
            if let Some(j) = junction.first {
                if i != j && ways[i].kind == ways[j].kind {
                    next[i] = Some(j);
                    prev.insert(&ways[j].id);
                }
            }
        }
    }
    let mut starts: Vec<_> = (0..ways.len())
        .filter(|&i| !prev.contains(&ways[i].id))
        .collect();
    starts.sort_by_key(|&i| &ways[i].id);
    let mut used = HashSet::new();
    let mut result = Vec::new();
    for mut i in starts {
        let mut chain = Vec::new();
        while used.insert(&ways[i].id) {
            chain.push(i);
            if let Some(j) = next[i] {
                i = j;
            } else {
                break;
            }
        }
        if !chain.is_empty() {
            result.push((chain, false));
        }
    }
    // Loops have no starting point. Retain their original array objects
    // and input order rather than arbitrarily choosing one orientation.
    for (i, w) in ways.iter().enumerate() {
        if !used.contains(&w.id) {
            result.push((vec![i], true));
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    fn hypot(x: f64, y: f64) -> f64 {
        (x * x + y * y).sqrt()
    }

    #[test]
    fn bucket_distance_includes_points_beyond_radius() {
        let lines = [[0., 0., 0., 0., 3.], [0., 0., 64., 0., 4.]];
        let grid = Grid::build(&lines, 64.).unwrap();
        assert_eq!(grid.snapshot()[&(0, 0)], vec![0, 1]);
        let p = [[0., 2.], [1., 59.], [200., 200.]];
        assert_eq!(
            grid.distances(&lines, &p, 0., hypot).unwrap(),
            [0., 55., f64::INFINITY]
        );
    }

    #[test]
    fn long_diagonals_keep_the_original_bucket_bounds() {
        let lines = [[-5000., -5000., 5000., 5000., 3.]];
        let grid = Grid::build(&lines, 64.).unwrap();
        assert!(grid.buckets.is_empty());
        let d = grid
            .distances(&lines, &[[1., 1.], [0., 200.], [6000., 6000.]], 1., hypot)
            .unwrap();
        assert_eq!(d[0], 0.);
        assert!(d[1] > 100. && d[1] < 150.);
        assert_eq!(d[2], f64::INFINITY);
    }

    #[test]
    fn projections_do_not_join_separate_roads() {
        let mut rows = vec![];
        append_segments(&mut rows, &[(2, 3.), (2, 4.)], &[1., 2., 4., 5.], &[0.; 4]).unwrap();
        assert_eq!(rows, [[1., 0., 2., 0., 3.], [4., 0., 5., 0., 4.]]);
    }

    fn way(id: i64, start: f64, end: f64) -> Way {
        Way {
            id: Id::Number(id),
            kind: "stream".into(),
            first: [start, 0.],
            last: [end, 0.],
        }
    }

    #[test]
    fn decimal_boundary_and_loops() {
        assert_eq!(quantized(1.00000005), 10000000);
        assert_eq!(quantized(-1.00000005), -10000000);
        let ways = [
            way(3, 1., 2.),
            way(1, 0., 1.00000005),
            way(7, 4., 5.),
            way(6, 5., 4.),
        ];
        assert_eq!(
            chains(&ways),
            [(vec![1, 0], false), (vec![2], true), (vec![3], true)]
        );
    }
}
