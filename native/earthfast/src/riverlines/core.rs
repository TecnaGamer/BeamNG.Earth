//! Geometry of river centrelines and tributary mouths.
use std::collections::HashMap;
pub type Point = [f64; 2];
type Hypot = fn(f64, f64) -> f64;
type Interp = fn(&[f64], &[f64], &[f64], Option<f64>, Option<f64>) -> Vec<f64>;

pub fn resample(
    pts: &[Point],
    step: f64,
    hypot: Hypot,
    interp: Interp,
) -> Option<(Vec<Point>, Vec<f64>)> {
    let mut arc = Vec::with_capacity(pts.len());
    let mut total = 0.;
    arc.push(0.);
    for p in pts.windows(2) {
        total += hypot(p[1][0] - p[0][0], p[1][1] - p[0][1]);
        arc.push(total);
    }
    if total == 0. {
        return Some((pts.iter().take(1).copied().collect(), vec![0.]));
    }
    if !total.is_finite() || !(step > 0.) {
        return None;
    }
    let n = ((total / step).ceil() as usize).max(1);
    let mut at = Vec::new();
    at.try_reserve_exact(n.checked_add(1)?).ok()?;
    let gap = total / n as f64;
    at.extend((0..n).map(|i| i as f64 * gap));
    at.push(total);
    let axis = |i: usize| {
        interp(
            &at,
            &arc,
            &pts.iter().map(|p| p[i]).collect::<Vec<_>>(),
            None,
            None,
        )
    };
    let out = axis(0)
        .into_iter()
        .zip(axis(1))
        .map(|(x, y)| [x, y])
        .collect();
    Some((out, at))
}

/// np.median: a mean, whose sum starts at +0.0, so a median of zeros is
/// never -0.0.
fn median(data: &mut [f64]) -> f64 {
    if data.is_empty() || data.iter().any(|v| v.is_nan()) {
        return f64::NAN;
    }
    let n = data.len();
    let (left, m, _) = data.select_nth_unstable_by(n / 2, f64::total_cmp);
    if n % 2 == 0 {
        (*m + left.iter().copied().fold(f64::NEG_INFINITY, f64::max)) * 0.5 + 0.0
    } else {
        *m + 0.0
    }
}

/// Edge padding repeats the first/last node, including at a chain shorter
/// than either window. A single scratch buffer serves all median windows.
pub fn smooth(data: &[f64], window: usize, average: usize) -> Vec<f64> {
    if data.len() < 3 {
        return data.to_vec();
    }
    let index = |i: usize, k: usize, n: usize| (i + k).saturating_sub(n / 2).min(data.len() - 1);
    let mut scratch = Vec::with_capacity(window);
    let med: Vec<_> = (0..data.len())
        .map(|i| {
            scratch.clear();
            scratch.extend((0..window).map(|k| data[index(i, k, window)]));
            median(&mut scratch)
        })
        .collect();
    if average <= 1 {
        return med;
    }
    let weight = 1. / average as f64;
    (0..med.len())
        .map(|i| {
            // From +0.0 as numpy's add.reduce (an f64 .sum() starts at -0.0).
            (0..average)
                .map(|k| med[index(i, k, average)] * weight)
                .fold(0.0, |a, b| a + b)
        })
        .collect()
}

pub struct Channel<'a> {
    pub kind: u8,
    pub ids: &'a [String],
    pub centres: &'a [Point],
    pub widths: &'a [f64],
}

struct Segment {
    start: Point,
    delta: Point,
    norm: f64,
    half: f64,
}

impl Segment {
    fn contains(&self, p: Point, hypot: Hypot) -> bool {
        let ([x, y], [u, v]) = (self.start, self.delta);
        let t = (((p[0] - x) * u + (p[1] - y) * v) / self.norm).clamp(0., 1.);
        hypot(p[0] - (x + t * u), p[1] - (y + t * v)) < self.half
    }
}

/// Process in rank order. Only the wider/higher-priority ribbons already
/// in the index can cover a tributary. The grid is a candidate filter
/// only; the original strict distance check decides every overlap.
pub fn confluences(channels: &[Channel<'_>], hypot: Hypot) -> Vec<Vec<bool>> {
    let mut order: Vec<_> = channels
        .iter()
        .enumerate()
        .map(|(i, c)| (i, median(&mut c.widths.to_vec())))
        .collect();
    order.sort_by(|&(i, m), &(j, n)| {
        let (a, b) = (&channels[i], &channels[j]);
        a.kind
            .cmp(&b.kind)
            .then_with(|| n.total_cmp(&m))
            .then_with(|| a.ids.cmp(b.ids))
    });
    let mut segments: Vec<Segment> = Vec::new();
    let mut grid: HashMap<(i64, i64), Vec<usize>> = HashMap::new();
    let mut wide = Vec::new();
    let mut out = vec![Vec::new(); channels.len()];
    let cell = |x: f64| (x / 256.).floor() as i64;
    for (rank, (i, _)) in order.into_iter().enumerate() {
        let c = &channels[i];
        out[i] = c
            .centres
            .iter()
            .map(|&p| {
                grid.get(&(cell(p[0]), cell(p[1])))
                    .into_iter()
                    .flatten()
                    .chain(&wide)
                    .any(|&k| segments[k].contains(p, hypot))
            })
            .collect();
        // No subsequent tributary can query the last channel.
        if rank + 1 == channels.len() {
            break;
        }
        for (pair, w) in c.centres.windows(2).zip(c.widths.windows(2)) {
            let (a, b) = (pair[0], pair[1]);
            let half = (w[0] + w[1]) / 4.;
            let (u, v) = (b[0] - a[0], b[1] - a[1]);
            let id = segments.len();
            segments.push(Segment {
                start: a,
                delta: [u, v],
                norm: (u * u + v * v).max(1e-9),
                half,
            });
            let range = |k: usize| cell(a[k].min(b[k]) - half)..=cell(a[k].max(b[k]) + half);
            let (xs, ys) = (range(0), range(1));
            // Avoid filling an enormous bounding box for a long unsampled line.
            if xs.size_hint().0.saturating_mul(ys.size_hint().0) > 256 {
                wide.push(id);
            } else {
                for x in xs {
                    for y in ys.clone() {
                        grid.entry((x, y)).or_default().push(id);
                    }
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn norm(x: f64, y: f64) -> f64 {
        (x * x + y * y).sqrt()
    }

    #[test]
    fn edge_padded_median() {
        assert_eq!(smooth(&[5., 1., 3., 0.], 3, 1), [5., 3., 1., 0.]);
        assert_eq!(smooth(&[4., 1.], 5, 7), [4., 1.]);
    }

    #[test]
    fn zeros_are_positive_as_numpys() {
        for (window, average) in [(5, 1), (4, 1), (5, 7)] {
            let out = smooth(&[-0.0; 9], window, average);
            assert!(out.iter().all(|v| v.to_bits() == 0), "{window} {average}");
        }
        // Shorter than three nodes: a copy, signs and all.
        assert_eq!(smooth(&[-0.0], 5, 7)[0].to_bits(), (-0.0f64).to_bits());
    }

    #[test]
    fn crossing_grid_and_strict_edges() {
        let main = Channel {
            kind: 0,
            ids: &[],
            centres: &[[-500., -2.], [512., -2.]],
            widths: &[8., 8.],
        };
        let trib = Channel {
            kind: 2,
            ids: &[],
            centres: &[[-256., 1.], [-256., 2.], [512., -2.]],
            widths: &[2.; 3],
        };
        assert_eq!(
            confluences(&[trib, main], norm),
            vec![vec![true, false, true], vec![false; 2]]
        );
    }
}
