//! Measure a possible neighbouring carriageway in the group's local
//! projection. The test is directional and must preserve segment order.
type Point = [f64; 2];
const MAX_GAP: f64 = 45.;
const MIN_SHARE: f64 = 0.6;
const BLOCK: usize = 16;

fn delta(a: Point, b: Point) -> Point {
    [b[0] - a[0], b[1] - a[1]]
}

fn square(d: Point) -> f64 {
    d[0] * d[0] + d[1] * d[1]
}

fn at(p: Point, d: Point, t: f64) -> Point {
    [p[0] + d[0] * t, p[1] + d[1] * t]
}

/// Bounds of contiguous runs of segments. Store only the bounds for long
/// lines, keeping short queries allocation-free until a pair qualifies.
struct Target<'a> {
    points: &'a [Point],
    boxes: Vec<[f64; 4]>,
}

impl<'a> Target<'a> {
    fn new(b: &'a [Point]) -> Self {
        let mut boxes = Vec::new();
        if b.len() > BLOCK + 1 {
            boxes.reserve_exact((b.len() - 1).div_ceil(BLOCK));
            for start in (0..b.len() - 1).step_by(BLOCK) {
                let [x, y] = b[start];
                let mut bb = [x, y, x, y];
                for pair in b[start..(start + BLOCK + 1).min(b.len())].windows(2) {
                    // Include the computed endpoint as well as the raw one.
                    // Addition after subtraction can change the last bit.
                    let end = at(pair[0], delta(pair[0], pair[1]), 1.);
                    for p in [end, pair[1]] {
                        bb[0] = bb[0].min(p[0]);
                        bb[1] = bb[1].min(p[1]);
                        bb[2] = bb[2].max(p[0]);
                        bb[3] = bb[3].max(p[1]);
                    }
                }
                boxes.push(bb);
            }
        }
        Self { points: b, boxes }
    }

    /// Keep the projection in the same operation order for both tests.
    /// Restrict the search to nearby segments unless every original
    /// vertex is too far away for the centre-gap calculation.
    fn visit(&self, q: Point, near: bool, mut f: impl FnMut(usize, Point, f64, f64, Point)) {
        let mut scan = |start: usize, p: &[Point]| {
            for (j, w) in p.windows(2).enumerate() {
                let d = delta(w[0], w[1]);
                let l2 = square(d).max(1e-12);
                let offset = delta(w[0], q);
                let projection = (offset[0] * d[0] + offset[1] * d[1]) / l2;
                let v = delta(q, at(w[0], d, projection.clamp(0., 1.)));
                f(start + j, d, l2, projection, v);
            }
        };
        if !near || self.boxes.is_empty() {
            scan(0, self.points);
            return;
        }
        for (j, &[x, y, right, top]) in self.boxes.iter().enumerate() {
            if x - q[0] > MAX_GAP
                || q[0] - right > MAX_GAP
                || y - q[1] > MAX_GAP
                || q[1] - top > MAX_GAP
            {
                continue;
            }
            let start = j * BLOCK;
            scan(
                start,
                &self.points[start..(start + BLOCK + 1).min(self.points.len())],
            );
        }
    }

    fn side(&self, q: Point, tangent: Point, cos: f64, street: bool) -> Option<f64> {
        let mut best = f64::INFINITY;
        let mut dir = [0.; 2];
        let mut norm2 = 0.;
        let mut to = [0.; 2];
        let mut beyond = false;
        self.visit(q, true, |j, d, l2, t, v| {
            // hypot fixes ties at shared endpoints. Preserve the first
            // winner even if a later segment is more nearly parallel.
            if v[0].abs() > MAX_GAP || v[1].abs() > MAX_GAP {
                return;
            }
            let distance = libm::hypot(v[0], v[1]);
            if distance < best {
                best = distance;
                dir = d;
                norm2 = l2;
                to = v;
                beyond = (j == 0 && t < 0.) || (j + 2 == self.points.len() && t > 1.);
            }
        });
        if !(4.0..=MAX_GAP).contains(&best) || (street && beyond) {
            return None;
        }
        let norm = norm2.sqrt();
        let dot = tangent[0] * (dir[0] / norm) + tangent[1] * (dir[1] / norm);
        if dot.abs() < cos {
            return None;
        }
        let cross = tangent[0] * to[1] - tangent[1] * to[0];
        Some(if cross > 0. {
            1.
        } else if cross < 0. {
            -1.
        } else {
            0.
        })
    }

    fn distance(&self, q: Point, near: bool) -> f64 {
        let mut best = f64::INFINITY;
        self.visit(q, near, |_, _, _, _, v| best = best.min(square(v)));
        // The reference uses sqrt here, separately from the side test.
        // Taking the minimum first needs just one square root.
        best.sqrt()
    }

    fn gap(&self, a: &[Point]) -> f64 {
        let mut distances = Vec::with_capacity(a.len());
        for &p in a {
            let d = self.distance(p, true);
            if d <= MAX_GAP {
                distances.push(d);
            }
        }
        // Sparse lines may overlap between vertices only.
        if distances.is_empty() {
            distances.extend(a.iter().map(|&p| self.distance(p, false)));
        }
        let n = distances.len();
        let (lower, middle, _) = distances.select_nth_unstable_by(n / 2, f64::total_cmp);
        if n % 2 == 1 {
            *middle
        } else {
            (lower.iter().copied().fold(0., f64::max) + *middle) / 2.
        }
    }
}

pub(super) fn measure(a: &[Point], b: &[Point], street: bool) -> Option<(f64, f64)> {
    if a.len() < 2 || b.len() < 2 {
        return None;
    }
    let total = a
        .windows(2)
        .fold(0., |s, w| s + square(delta(w[0], w[1])).sqrt());
    if total < 1. || !total.is_finite() {
        return None;
    }
    let n = ((total / 10.).floor() as usize).checked_add(1)?.max(2);
    let step = total / (n - 1) as f64;
    let cos = libm::cos(25f64.to_radians());
    let target = Target::new(b);
    let (mut count, mut sum) = (0usize, 0.);
    // Sample monotonically. The segment after a repeated vertex wins,
    // including the last segment at the line's endpoint.
    let mut j = 0;
    let mut start = 0.;
    let mut d = delta(a[0], a[1]);
    let mut len = square(d).sqrt();
    for i in 0..n {
        let t = if i == n - 1 { total } else { i as f64 * step };
        while j + 2 < a.len() && start + len <= t {
            start += len;
            j += 1;
            d = delta(a[j], a[j + 1]);
            len = square(d).sqrt();
        }
        let q = if t >= total {
            a[a.len() - 1]
        } else {
            at(a[j], d, if len > 0. { (t - start) / len } else { 0. })
        };
        let norm = len.max(1e-9);
        if let Some(side) = target.side(q, [d[0] / norm, d[1] / norm], cos, street) {
            count += 1;
            sum += side;
        } else if (count + n - 1 - i) as f64 / (n as f64) < MIN_SHARE {
            return None;
        }
    }
    let side = sum / count as f64;
    (side.abs() > 0.5).then(|| (side, target.gap(a)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inclusive_limits_and_direction() {
        let a = [[0., 0.], [100., 0.]];
        for d in [4., 45.] {
            let b = [[100., d], [0., d]];
            assert_eq!(measure(&a, &b, true), Some((1., d)));
            assert_eq!(measure(&[a[1], a[0]], &b, true), Some((-1., d)));
        }
        for d in [3.999, 45.001] {
            assert_eq!(measure(&a, &[[0., d], [100., d]], false), None);
        }
    }

    #[test]
    fn overlap_and_original_vertex_median() {
        let a = [[0., 0.], [40., 0.]];
        let b = [[10., 10.], [30., 10.]];
        assert_eq!(measure(&a, &b, true), Some((1., 200f64.sqrt())));
        let shifted = [[10.1, 10.], [30., 10.]];
        assert!(measure(&a, &shifted, false).is_some());
        assert!(measure(&a, &shifted, true).is_none());
        let sparse = [[0., 0.], [400., 0.]];
        assert_eq!(
            measure(&sparse, &[[50., 10.], [350., 10.]], true),
            Some((1., 2600f64.sqrt()))
        );
    }

    #[test]
    fn first_tied_segment_and_empty_geometry() {
        let a = [[0., 0.], [10., 0.]];
        let b = [[0., 8.], [10., 8.], [10., 12.]];
        assert_eq!(measure(&a, &b, true), Some((1., 8.)));
        assert!(measure(&a, &[], false).is_none());
        assert!(measure(&[[0., 0.]; 3], &b, false).is_none());
        assert!(measure(&a, &[[0., 8.]; 3], false).is_none());
    }
}
