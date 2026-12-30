//! Road curvature in the two metrics used by the map. The dense-vertex
//! switchback test and fixed-distance winding test have different purposes.
use super::np_sum;
use std::f64::consts::{PI, TAU};

type Point = [f64; 2];

/// Reuse the pairwise reduction buffer for cumulative arc lengths, and
/// retain the longitude scale when a road needs both tests.
pub(crate) struct Line<'a> {
    points: &'a [Point],
    kx: f64,
    arc: Vec<f64>,
}

impl<'a> Line<'a> {
    pub(crate) fn new(points: &'a [Point]) -> Self {
        let arc: Vec<_> = points.iter().map(|p| p[1]).collect();
        let mean = np_sum(&arc) / points.len().max(1) as f64;
        Self {
            points,
            kx: 111320. * libm::cos(mean.to_radians()),
            arc,
        }
    }

    fn project(&mut self, ky: f64) -> impl Fn(usize) -> Point + Copy + 'a {
        let points = self.points;
        let [lon, lat] = points[0];
        let kx = self.kx;
        let xy = move |i: usize| [(points[i][0] - lon) * kx, (points[i][1] - lat) * ky];
        let mut prev = xy(0);
        let mut distance = 0.;
        self.arc[0] = 0.;
        for (i, value) in self.arc.iter_mut().enumerate().skip(1) {
            let p = xy(i);
            distance += libm::hypot(p[0] - prev[0], p[1] - prev[1]);
            *value = distance;
            prev = p;
        }
        xy
    }

    /// Each target advances monotonically with the source vertex. Keep
    /// separate cursors for the sample before the vertex and the one after.
    pub(crate) fn apexes(&mut self, span: f64, turn: f64, mut emit: impl FnMut(usize)) {
        if self.points.len() < 3 {
            return;
        }
        let xy = self.project(111320.);
        let arc = &self.arc;
        let total = arc[arc.len() - 1];
        if !total.is_finite() {
            return;
        }
        let cursor = || {
            let mut end = 1;
            let mut last = 1;
            let mut previous = 0;
            let mut unit = [0.; 2];
            move |at: f64| {
                let at = at.clamp(0., total);
                // Exact hits use the segment that ends at the hit. Skip
                // degenerate segments backwards, except for segment one.
                while end + 1 < arc.len() && arc[end] < at {
                    end += 1;
                    if arc[end] - arc[end - 1] >= 1e-9 {
                        last = end;
                    }
                }
                if previous != last {
                    let a = xy(last - 1);
                    let b = xy(last);
                    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
                    let len = libm::hypot(dx, dy).max(1e-12);
                    unit = [dx / len, dy / len];
                    previous = last;
                }
                unit
            }
        };
        let (mut before, mut after) = (cursor(), cursor());
        let threshold = libm::cos(turn.to_radians());
        let mut first = None;
        for (i, &d) in arc.iter().enumerate() {
            let a = before(d - span);
            let b = after(d + span);
            if a[0] * b[0] + a[1] * b[1] <= threshold {
                first.get_or_insert(i);
            } else if let Some(start) = first.take() {
                emit((start + i - 1) / 2);
            }
        }
        if let Some(start) = first {
            emit((start + arc.len() - 1) / 2);
        }
    }

    pub(crate) fn count(&mut self, span: f64, turn: f64) -> usize {
        let mut count = 0;
        self.apexes(span, turn, |_| count += 1);
        count
    }

    /// Degrees of heading change per sampled kilometre and full length in
    /// metres. The last partial chord contributes to length only.
    pub(crate) fn winding(&mut self, step: f64) -> (f64, f64) {
        if self.points.len() < 2 {
            return (0., 0.);
        }
        let xy = self.project(110540.);
        let arc = &self.arc;
        let total = arc[arc.len() - 1];
        if !total.is_finite() || !step.is_finite() || step <= 0. || total < 2. * step {
            return (0., total);
        }
        let m = (total / step).floor() as usize;
        let mut j = 0;
        let mut turn = 0.;
        let mut heading = None;
        let mut prev = [0.; 2];
        // Stream the chords. Memory is independent of the sampling
        // density, including across a long gap in the input coordinates.
        for q in 0..=m {
            let at = q as f64 * step;
            while j + 2 < arc.len() && arc[j + 1] < at {
                j += 1;
            }
            let t = ((at - arc[j]) / (arc[j + 1] - arc[j]).max(1e-9)).clamp(0., 1.);
            let (a, b) = (xy(j), xy(j + 1));
            let p = [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
            if q > 0 {
                let h = libm::atan2(p[1] - prev[1], p[0] - prev[0]);
                if let Some(last) = heading {
                    let mut d: f64 = h - last;
                    if d > PI {
                        d -= TAU;
                    }
                    if d < -PI {
                        d += TAU;
                    }
                    turn += d.abs();
                }
                heading = Some(h);
            }
            prev = p;
        }
        (turn.to_degrees() / (m as f64 * step) * 1000., total)
    }
}

pub fn switchbacks(ll: &[Point], span: f64, turn: f64) -> usize {
    if ll.len() < 3 {
        return 0;
    }
    Line::new(ll).count(span, turn)
}

pub fn winding(ll: &[Point], step: f64) -> (f64, f64) {
    if ll.len() < 2 {
        return (0., 0.);
    }
    Line::new(ll).winding(step)
}
