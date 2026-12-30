//! Directed stack requirements and the common arc sampler for neighbouring decks.
use crate::dm::{interp, Dm};

pub type Point = [f64; 2];
pub type Stack = (usize, f64, usize, f64);
pub const EMPTY: &str = "zero-size array to reduction operation minimum which has no identity";

pub struct Lines {
    pub xy: Vec<Point>,
    pub off: Vec<i64>,
}

impl Lines {
    pub fn parts(&self) -> impl Iterator<Item = &[Point]> {
        self.off.windows(2).map(|w| &self.xy[w[0] as usize..w[1] as usize])
    }
    pub fn samples(&self, step: f64) -> Result<Self, &'static str> {
        let mut out = Self {
            xy: Vec::new(),
            off: vec![0],
        };
        for line in self.parts() {
            if line.len() > 1 {
                let arc = arcs(line);
                out.xy.extend(sample(line, &arc, step, 1e-9)?);
            }
            out.off.push(out.xy.len() as i64);
        }
        Ok(out)
    }
}

fn arcs(line: &[Point]) -> Vec<f64> {
    let mut s = Vec::with_capacity(line.len());
    s.push(0.);
    for (i, p) in line.windows(2).enumerate() {
        s.push(s[i] + (p[1][0] - p[0][0]).dhypot(p[1][1] - p[0][1]));
    }
    s
}

/// np.arange from zero. Side-by-side grouping includes a terminal station
/// within epsilon, while upper-deck constraints stop strictly before the end.
fn sample(line: &[Point], arc: &[f64], step: f64, epsilon: f64) -> Result<Vec<Point>, &'static str> {
    let stop = arc[arc.len() - 1] + epsilon;
    let count = (stop / step).ceil();
    if count.is_nan() {
        return Err("arange: cannot compute length");
    }
    if count.is_infinite() {
        return Err("Maximum allowed size exceeded");
    }
    let n = if count == 0. && stop > 0. && step > 0. {
        1
    } else {
        count as usize
    };
    let mut points = Vec::new();
    points
        .try_reserve_exact(n)
        .map_err(|_| "Maximum allowed size exceeded")?;
    if n == 0 {
        return Ok(points);
    }
    let mut s = Vec::with_capacity(n);
    s.push(0.);
    s.extend((1..n).map(|i| i as f64 * step));
    let column = |i: usize| {
        let axis: Vec<_> = line.iter().map(|p| p[i]).collect();
        interp(&s, arc, &axis, None, None)
    };
    points.extend(column(0).into_iter().map(|x| [x, 0.]));
    for (p, y) in points.iter_mut().zip(column(1)) {
        p[1] = y;
    }
    Ok(points)
}

struct Part<'a> {
    line: &'a [Point],
    arc: Vec<f64>,
    low: Point,
    high: Point,
}

impl<'a> Part<'a> {
    fn new(line: &'a [Point]) -> Result<Self, &'static str> {
        if line.is_empty() {
            return Err(EMPTY);
        }
        let (mut low, mut high) = (line[0], line[0]);
        for p in line {
            for i in 0..2 {
                if p[i] < low[i] || p[i].is_nan() {
                    low[i] = p[i];
                }
                if p[i] > high[i] || p[i].is_nan() {
                    high[i] = p[i];
                }
            }
        }
        Ok(Self {
            line,
            arc: arcs(line),
            low,
            high,
        })
    }
    fn at_end(&self, p: Point) -> bool {
        [self.line[0], self.line[self.line.len() - 1]]
            .iter()
            .any(|q| (p[0] - q[0]).dhypot(p[1] - q[1]) < 0.5)
    }
    fn outside(&self, other: &Self, reach: f64) -> bool {
        (0..2).any(|k| self.high[k] + reach < other.low[k] || other.high[k] + reach < self.low[k])
    }
}

pub fn stacks(
    lines: &Lines,
    levels: &[f64],
    widths: &[f64],
    step: f64,
    grade: f64,
    clear: f64,
    nearest: impl Fn(usize, Point, usize) -> (usize, f64, f64),
) -> Result<Vec<Stack>, &'static str> {
    let parts = lines.parts().map(Part::new).collect::<Result<Vec<_>, _>>()?;
    let mut out = Vec::new();
    for (i, upper) in parts.iter().enumerate() {
        if upper.line.len() < 2 {
            continue;
        }
        let mut samples = None;
        for (j, lower) in parts.iter().enumerate() {
            if levels[i] <= levels[j] || lower.line.len() < 2 {
                continue;
            }
            let reach = (widths[i] + widths[j]) / 2.;
            if upper.outside(lower, reach) {
                continue;
            }
            // More than half the narrower deck must overlap. Side-by-side
            // carriageways may merely touch despite distinct Overture levels.
            let narrow = if widths[j] < widths[i] { widths[j] } else { widths[i] };
            let reach = reach - 0.5 * narrow;
            let q = if let Some(ref rows) = samples {
                rows
            } else {
                samples.insert(sample(upper.line, &upper.arc, step, 0.)?)
            };
            let last = upper.line.len() - 1;
            let start_shared = lower.at_end(upper.line[0]);
            let end_shared = lower.at_end(upper.line[last]);
            let mut hint = 0;
            for (a, &point) in q.iter().enumerate() {
                let s = if a == 0 { 0. } else { a as f64 * step };
                // A lift beside a fork must have room to taper to zero at the shared joint.
                if (start_shared && s * grade < clear) || (end_shared && (upper.arc[last] - s) * grade < clear) {
                    continue;
                }
                let (k, d, t) = nearest(j, point, hint);
                hint = k;
                if d < reach {
                    let back = lower.arc[k] + t * (lower.arc[k + 1] - lower.arc[k]);
                    out.push((i, s, j, back));
                }
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn endpoint_rule() {
        let line = [[0., 0.], [32., 0.]];
        let s = arcs(&line);
        assert_eq!(sample(&line, &s, 16., 0.).unwrap().len(), 2);
        assert_eq!(sample(&line, &s, 16., 1e-9).unwrap().len(), 3);
        assert!(sample(&line, &s, 0., 0.).is_err());
    }
    #[test]
    fn shared_start_and_projection() {
        let lines = Lines {
            xy: vec![[0., 0.], [300., 0.], [0., 0.], [200., 0.]],
            off: vec![0, 2, 4],
        };
        let got = stacks(&lines, &[2., 1.], &[8.; 2], 50., 0.05, 5., |_, p, _| {
            (0, 0., p[0] / 300.)
        })
        .unwrap();
        assert_eq!(got.len(), 4);
        assert_eq!(got[0], (0, 100., 1, 100. / 300. * 200.));
    }
    #[test]
    fn no_sample_when_boxes_are_disjoint() {
        let lines = Lines {
            xy: vec![[0., 0.], [10., 0.], [0., 100.], [10., 100.]],
            off: vec![0, 2, 4],
        };
        assert!(
            stacks(&lines, &[2., 1.], &[8.; 2], 0., 0.05, 5., |_, _, _| unreachable!())
                .unwrap()
                .is_empty()
        );
    }
}
