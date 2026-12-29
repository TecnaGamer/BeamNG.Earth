//! Vineyard layout in Web Mercator metres. Scan one row at a time: the
//! full sample grid, 9 probe grids and per-cell prefix sums never exist.
pub type Point = [f64; 2];
pub type Bounds = [f64; 4];

pub fn dot(p: Point, u: Point) -> f64 {
    p[0] * u[0] + p[1] * u[1]
}
fn span(points: &[Point], u: Point) -> (f64, f64) {
    let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
    for &p in points {
        let v = dot(p, u);
        lo = lo.min(v);
        hi = hi.max(v)
    }
    (lo, hi)
}

pub fn canonical([x, y]: Point) -> Point {
    if x < -1e-9 || (x.abs() <= 1e-9 && y < 0.) {
        [-x, -y]
    } else {
        [x, y]
    }
}
pub fn run_cos(slope: f64) -> f64 {
    1. / (1. + slope * slope).sqrt()
}

pub fn percentile(mut a: Vec<f64>, pct: f64) -> f64 {
    if a.is_empty() || a.iter().any(|v| v.is_nan()) {
        return f64::NAN;
    }
    let index = (a.len() - 1) as f64 * (pct / 100.);
    let i = index as usize;
    let t = index - i as f64;
    let (_, v, right) = a.select_nth_unstable_by(i, f64::total_cmp);
    let lo = *v;
    let hi = right.iter().copied().fold(f64::INFINITY, f64::min);
    // np.percentile's linear interpolation switches ends halfway through.
    if right.is_empty() {
        lo
    } else if t < 0.5 {
        lo + (hi - lo) * t
    } else {
        hi - (hi - lo) * (1. - t)
    }
}

pub struct Mask<'a> {
    pub data: &'a [bool],
    pub cols: usize,
    pub geo: Bounds,
}
impl Mask<'_> {
    fn blocked(&self, [x, y]: Point) -> bool {
        let [x0, y0, dx, dy] = self.geo;
        if self.cols == 0 {
            return false;
        }
        let i = ((x - x0) / dx).floor();
        let j = ((y0 - y) / dy).floor();
        (0.0..self.cols as f64).contains(&i)
            && (0.0..(self.data.len() / self.cols) as f64).contains(&j)
            && self.data[j as usize * self.cols + i as usize]
    }
}

#[derive(Clone, Copy)]
struct Edge {
    x: f64,
    y: f64,
    lo: f64,
    hi: f64,
    slope: f64,
}
pub struct Ring {
    pub points: Vec<Point>,
    bands: Vec<Vec<Edge>>,
    step: f64,
    bounds: Bounds,
}
impl Ring {
    pub fn new(points: Vec<Point>) -> Self {
        let mut edges = Vec::new();
        for (&[x, y], &[x1, y1]) in points.iter().zip(points.iter().cycle().skip(1)) {
            if y != y1 {
                edges.push(Edge {
                    x,
                    y,
                    lo: y.min(y1),
                    hi: y.max(y1),
                    slope: (x1 - x) / (y1 - y),
                })
            }
        }
        let (x0, x1) = span(&points, [1., 0.]);
        let (y0, y1) = span(&points, [0., 1.]);
        // Index crossings by horizontal band, just as polygon.contains_points
        // does. Bound index storage for long, nearly vertical zig-zags.
        let n = (edges.len() / 4).clamp(1, 256);
        let step = (y1 - y0) / n as f64;
        let mut bands = vec![Vec::new(); n];
        if n == 1 {
            bands[0] = edges;
        } else {
            let index = |y: f64| (((y - y0) / step) as usize).min(n - 1);
            let mut remaining = edges.len().saturating_mul(8);
            for &e in &edges {
                let range = &mut bands[index(e.lo)..=index(e.hi)];
                if range.len() > remaining {
                    bands = vec![edges];
                    break;
                }
                remaining -= range.len();
                for band in range {
                    band.push(e)
                }
            }
        }
        Self {
            points,
            bands,
            step,
            bounds: [x0, y0, x1, y1],
        }
    }
    fn contains(&self, [x, y]: Point) -> bool {
        let [x0, y0, x1, y1] = self.bounds;
        if self.points.len() < 3 || x < x0 || x > x1 || y < y0 || y >= y1 {
            return false;
        }
        let mut yes = false;
        let index = (((y - y0) / self.step) as usize).min(self.bands.len() - 1);
        for e in &self.bands[index] {
            if y >= e.lo && y < e.hi && e.x + (y - e.y) * e.slope > x {
                yes = !yes
            }
        }
        yes
    }
}

pub struct Field {
    pub outer: Ring,
    pub holes: Vec<Ring>,
}
impl Field {
    fn inside(&self, p: Point) -> bool {
        self.outer.contains(p) && !self.holes.iter().any(|h| h.contains(p))
    }
    fn free(&self, p: Point, mask: Option<&Mask<'_>>) -> bool {
        !mask.is_some_and(|m| m.blocked(p)) && self.inside(p)
    }

    pub fn samples(&self, step: f64) -> Vec<Point> {
        // arange's effective step is the rounded second value minus
        // the first, which matters at large projected coordinates.
        let [x0, y0, x1, y1] = self.outer.bounds;
        let axis = |lo: f64, hi: f64| {
            let start = lo + step / 2.;
            let n = ((hi - start) / step).ceil() as usize;
            let dx = (start + step) - start;
            (0..n).map(move |i| start + i as f64 * dx)
        };
        let mut points = Vec::new();
        for y in axis(y0, y1) {
            for x in axis(x0, x1) {
                if self.inside([x, y]) {
                    points.push([x, y])
                }
            }
        }
        points
    }
}

#[derive(Clone, Copy)]
pub struct Layout {
    pub along: f64,
    pub across: f64,
    pub join: f64,
    pub row: f64,
    pub segment: f64,
    pub fill_step: f64,
    pub fill_min: f64,
    pub fill_over: f64,
    pub max_samples: usize,
}
pub struct Rows<'a> {
    pub layout: Layout,
    pub extent: &'a [Point],
    pub field: &'a Field,
    pub mask: Option<&'a Mask<'a>>,
    pub u: Point,
    pub phase: f64,
    pub sec: f64,
    pub pitch: f64,
}

impl Rows<'_> {
    fn side(&self) -> Point {
        [-self.u[1], self.u[0]]
    }
    fn stride(&self) -> f64 {
        (self.layout.along - self.layout.join) * self.pitch * self.sec
    }

    pub fn groups(&self, phase_a: f64) -> Option<Vec<Point>> {
        let u = self.u;
        let v = self.side();
        let (along, across) = (self.stride(), self.layout.across * self.sec);
        let limits = |axis, phase: f64, step: f64| {
            let (lo, hi) = span(self.extent, axis);
            (
                ((lo - phase) / step).floor() as i64,
                ((hi - phase) / step).ceil() as i64,
            )
        };
        let (i0, i1) = limits(u, phase_a, along);
        let (j0, j1) = limits(v, self.phase, across);
        if i1.abs_diff(i0) > 300 || j1.abs_diff(j0) > 300 {
            return None;
        }
        let k = (0.5 * self.layout.along - 0.25) * self.pitch * self.sec;
        let side = v.map(|d| d * (self.layout.row * self.sec));
        let mut out = Vec::new();
        for i in i0..=i1 {
            let a = i as f64 * along + phase_a;
            'candidate: for j in j0..=j1 {
                let b = j as f64 * across + self.phase;
                let p: Point = std::array::from_fn(|d| a * u[d] + b * v[d]);
                if !self.field.free(p, self.mask) {
                    continue;
                }
                // Each of the group's three vines must fit at both
                // ends and at the middle. The centre is already checked.
                for s in [-1., 0., 1.] {
                    for t in [-1., 0., 1.] {
                        if s == 0. && t == 0. {
                            continue;
                        }
                        let q = std::array::from_fn(|d| p[d] + t * k * u[d] + s * side[d]);
                        if !self.field.free(q, self.mask) {
                            continue 'candidate;
                        }
                    }
                }
                out.push(p);
            }
        }
        Some(out)
    }

    pub fn fill(&self, groups: &[Point], mut add: impl FnMut(Point)) {
        let u = self.u;
        let v = self.side();
        let layout = self.layout;
        let row = layout.row * self.sec;
        let seg = layout.segment * self.pitch * self.sec;
        let (s0, s1) = span(self.extent, v);
        let m0 = ((s0 - self.phase) / row).ceil() as i64;
        let m1 = ((s1 - self.phase) / row).floor() as i64;
        if m1 < m0 {
            return;
        }
        let nrows = m1.abs_diff(m0) as usize + 1;
        let (t0, t1) = span(self.extent, u);
        let mut step = layout.fill_step * self.sec;
        let mut n = ((t1 - t0) / step).ceil() as usize;
        if nrows.saturating_mul(n) > layout.max_samples {
            step = (t1 - t0) * nrows as f64 / layout.max_samples as f64;
            n = ((t1 - t0) / step).ceil() as usize;
        }
        if n == 0 {
            return;
        }
        let half = 0.5 * (layout.along - layout.join) * self.pitch * self.sec;
        let mut spans = vec![Vec::new(); nrows];
        for &p in groups {
            let mid = ((dot(p, v) - self.phase) / row).round_ties_even() as i64 - m0;
            let t = dot(p, u);
            let a = (((t - half - t0) / step - 0.5).ceil() as usize).min(n);
            let b = ((((t + half - t0) / step - 0.5).floor() + 1.) as usize).min(n);
            if b > a {
                for r in mid - 1..=mid + 1 {
                    if let Some(list) = spans.get_mut(r as usize) {
                        list.push((a, b))
                    }
                }
            }
        }
        let mut taken = vec![false; n];
        for (r, intervals) in spans.into_iter().enumerate() {
            taken.fill(false);
            for (a, b) in intervals {
                taken[a..b].fill(true)
            }
            let s = self.phase + (m0 + r as i64) as f64 * row;
            let point = |t: f64| std::array::from_fn(|d| t * u[d] + s * v[d]);
            let mut start = None;
            for c in 0..=n {
                let free = c < n
                    && !taken[c]
                    && self
                        .field
                        .free(point(t0 + (c as f64 + 0.5) * step), self.mask);
                if free {
                    start.get_or_insert(c);
                } else if let Some(a) = start.take() {
                    let left = a > 0 && taken[a - 1];
                    let right = c < n && taken[c];
                    layout.stretch(
                        t0 + a as f64 * step,
                        t0 + c as f64 * step,
                        seg,
                        left,
                        right,
                        |t| add(point(t)),
                    );
                }
            }
        }
    }
}

impl Layout {
    fn stretch(
        &self,
        lo: f64,
        hi: f64,
        seg: f64,
        left: bool,
        right: bool,
        mut emit: impl FnMut(f64),
    ) {
        let length = hi - lo;
        if length < seg {
            // Only overlap the end of a neighbouring group. Both
            // ends free need almost a full segment to fit.
            if left && right {
                emit((lo + hi) / 2.)
            } else if left {
                emit(hi - seg / 2.)
            } else if right {
                emit(lo + seg / 2.)
            } else if length >= seg * self.fill_min {
                emit((lo + hi) / 2.)
            }
            return;
        }
        let count = ((length / seg - self.fill_over).ceil() as usize).max(1);
        if count as f64 * seg >= length {
            if count == 1 {
                emit((lo + hi) / 2.);
                return;
            }
            let (a, b) = (lo + seg / 2., hi - seg / 2.);
            let step = (b - a) / (count - 1) as f64;
            for i in 0..count - 1 {
                emit(a + i as f64 * step)
            }
            emit(b);
        } else {
            for i in 0..count {
                emit((lo + hi) / 2. + (i as f64 - (count - 1) as f64 / 2.) * seg)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn layout() -> Layout {
        Layout {
            along: 15.9,
            across: 7.35,
            join: 0.1,
            row: 2.45,
            segment: 5.5,
            fill_step: 0.25,
            fill_min: 0.95,
            fill_over: 0.05,
            max_samples: 2_000_000,
        }
    }
    fn rect(w: f64, h: f64) -> Ring {
        Ring::new(vec![[-w, -h], [w, -h], [w, h], [-w, h]])
    }
    #[test]
    fn percentile_interpolates_from_nearer_end() {
        assert_eq!(percentile(vec![1., 3., 2., 0.], 50.), 1.5);
        assert_eq!(percentile(vec![1., 3., 2., 0.], 90.), 2.7);
        assert!(percentile(vec![1., f64::NAN], 90.).is_nan());
        assert_eq!(canonical([-1., 0.]), [1., 0.]);
        assert_eq!(run_cos(0.), 1.);
    }
    #[test]
    fn only_overlap_a_group_at_the_matching_end() {
        let run = |a, b| {
            let mut got = vec![];
            layout().stretch(0., 4., 5.5, a, b, |x| got.push(x));
            got
        };
        assert!(run(false, false).is_empty());
        assert_eq!(run(true, false), [1.25]);
        assert_eq!(run(false, true), [2.75]);
        assert_eq!(run(true, true), [2.]);
    }
    #[test]
    fn long_runs_close_both_ends_or_centre_nearly_whole_segments() {
        let mut out = Vec::new();
        layout().stretch(0., 15., 5.5, false, false, |p| out.push(p));
        assert_eq!(out, [2.75, 7.5, 12.25]);
        out.clear();
        layout().stretch(0., 11.25, 5.5, false, false, |p| out.push(p));
        assert_eq!(out, [2.875, 8.375]);
    }
    #[test]
    fn holes_are_excluded_from_the_height_grid() {
        let field = Field {
            outer: rect(3., 3.),
            holes: vec![rect(1., 1.)],
        };
        let p = field.samples(2.);
        assert_eq!(p.len(), 8);
        assert_eq!(p[0], [-2., -2.]);
        assert_eq!(p[7], [2., 2.]);
        assert!(!p.contains(&[0., 0.]));
    }
    #[test]
    fn outer_row_probe_blocks_an_entire_group() {
        let f = Field {
            outer: rect(12., 5.),
            holes: vec![],
        };
        let mut mask = vec![false; 24 * 10];
        mask[2 * 24 + 19] = true;
        let m = Mask {
            data: &mask,
            cols: 24,
            geo: [-12., 5., 1., 1.],
        };
        let mut rows = Rows {
            layout: layout(),
            field: &f,
            extent: &f.outer.points,
            mask: None,
            u: [1., 0.],
            phase: 0.,
            sec: 1.,
            pitch: 1.,
        };
        assert_eq!(rows.groups(0.).unwrap(), [[0., 0.]]);
        rows.mask = Some(&m);
        assert!(rows.groups(0.).unwrap().is_empty());
    }
}
