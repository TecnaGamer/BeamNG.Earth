//! Geometry of river centrelines, channel surfaces and tributary mouths.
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

fn median(data: &mut [f64]) -> f64 {
    if data.is_empty() || data.iter().any(|v| v.is_nan()) {
        return f64::NAN;
    }
    let n = data.len();
    let (left, m, _) = data.select_nth_unstable_by(n / 2, f64::total_cmp);
    if n % 2 == 0 {
        (*m + left.iter().copied().fold(f64::NEG_INFINITY, f64::max)) * 0.5
    } else {
        *m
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
            (0..average)
                .map(|k| med[index(i, k, average)] * weight)
                .sum()
        })
        .collect()
}

pub fn probes(points: &[Point], d: f64) -> Vec<Point> {
    [[0., 0.], [d, 0.], [-d, 0.], [0., d], [0., -d]]
        .into_iter()
        .flat_map(|[x, y]| points.iter().map(move |p| [p[0] + x, p[1] + y]))
        .collect()
}

fn minimum(a: f64, b: f64) -> f64 {
    if a.is_nan() || a < b {
        a
    } else {
        b
    }
}

pub fn levels(dem: &[f64], window: usize, above: f64) -> Vec<f64> {
    let n = dem.len() / 5;
    let low: Vec<_> = (0..n)
        .map(|i| (0..5).map(|j| dem[j * n + i]).fold(f64::INFINITY, minimum))
        .collect();
    let mut river = smooth(&low, window, 1);
    let mut prev = f64::INFINITY;
    for level in &mut river {
        prev = minimum(prev, *level);
        *level = prev + above;
    }
    river
}

pub struct Banks {
    pub base: f64,
    pub max: f64,
    pub step: f64,
    pub window: usize,
    pub average: usize,
}

pub struct Transects {
    normals: Vec<Point>,
    nodes: Vec<usize>,
    distances: Vec<f64>,
}

impl Banks {
    pub fn transects(&self, points: &[Point], here: &[bool], hypot: Hypot) -> Option<Transects> {
        if points.len() != here.len() || points.len() < 2 || !(self.step > 0. && self.max > 0.) {
            return None;
        }
        let mut normals = Vec::with_capacity(points.len());
        let mut nodes = Vec::new();
        let last = points.len() - 1;
        for (i, &inside) in here.iter().enumerate() {
            let (a, b) = (points[i.saturating_sub(1)], points[last.min(i + 1)]);
            let w = if i == 0 || i == last { 1. } else { 0.5 };
            let (x, y) = ((b[0] - a[0]) * w, (b[1] - a[1]) * w);
            let len = hypot(x, y).max(1e-9);
            normals.push([-(y / len), x / len]);
            if inside {
                nodes.push(i);
            }
        }
        let first = self.step / 2.;
        let count = ((self.max / 2. - first) / self.step).ceil() as usize;
        if count == 0 {
            return None;
        }
        let mut distances = Vec::new();
        distances.try_reserve_exact(count).ok()?;
        distances.extend((0..count).map(|k| first + k as f64 * self.step));
        Some(Transects {
            normals,
            nodes,
            distances,
        })
    }

    pub fn shape(
        &self,
        points: &[Point],
        transects: &Transects,
        left: &[f64],
        right: &[f64],
    ) -> (Vec<f64>, Vec<Point>) {
        let mut w = vec![self.base; points.len()];
        let mut shift = vec![0.; points.len()];
        for (&i, (&a, &b)) in transects.nodes.iter().zip(left.iter().zip(right)) {
            if a + b > 0. {
                w[i] = (a + b).max(self.base / 2.);
            }
            shift[i] = (a - b) / 2.;
        }
        let shift = smooth(&shift, self.window, self.average);
        let centre = points
            .iter()
            .zip(&transects.normals)
            .zip(shift)
            .map(|((p, n), s)| [p[0] + n[0] * s, p[1] + n[1] * s])
            .collect();
        let mut width = smooth(&w, self.window, self.average);
        for v in &mut width {
            *v = v.clamp(1., self.max);
        }
        (width, centre)
    }
}

impl Transects {
    /// Keep the query order stable while retiring nodes as their bank is found.
    pub fn scan<E>(
        &self,
        points: &[Point],
        sign: f64,
        look: [usize; 2],
        mut inside: impl FnMut(&[Point]) -> Result<Vec<bool>, E>,
        invalid: impl Fn() -> E,
    ) -> Result<Vec<f64>, E> {
        let mut result = vec![*self.distances.last().ok_or_else(&invalid)?; self.nodes.len()];
        let mut active: Vec<_> = (0..self.nodes.len()).collect();
        let mut start = 0;
        for end in look.into_iter().chain([self.distances.len()]) {
            let end = end.min(self.distances.len());
            if active.is_empty() || end <= start {
                break;
            }
            let steps = &self.distances[start..end];
            let samples = self
                .samples(points, sign, &active, steps)
                .ok_or_else(&invalid)?;
            let hits = inside(&samples)?;
            if hits.len() != samples.len() {
                return Err(invalid());
            }
            let mut rows = hits.chunks_exact(steps.len());
            active.retain(|&idx| {
                if let Some(d) = first_exit(steps, rows.next().unwrap()) {
                    result[idx] = d;
                    false
                } else {
                    true
                }
            });
            start = end;
        }
        Ok(result)
    }

    fn samples(
        &self,
        points: &[Point],
        sign: f64,
        active: &[usize],
        steps: &[f64],
    ) -> Option<Vec<Point>> {
        let mut q = Vec::new();
        q.try_reserve_exact(active.len().checked_mul(steps.len())?)
            .ok()?;
        for &idx in active {
            let i = self.nodes[idx];
            let (p, n) = (points[i], self.normals[i]);
            for &d in steps {
                q.push([p[0] + sign * n[0] * d, p[1] + sign * n[1] * d]);
            }
        }
        Some(q)
    }

    #[cfg(test)]
    fn probes(&self, points: &[Point], sign: f64) -> Option<Vec<Point>> {
        self.samples(
            points,
            sign,
            &(0..self.nodes.len()).collect::<Vec<_>>(),
            &self.distances,
        )
    }
    #[cfg(test)]
    fn first_out(&self, inside: &[bool]) -> Vec<f64> {
        inside
            .chunks_exact(self.distances.len())
            .map(|row| first_exit(&self.distances, row).unwrap_or(*self.distances.last().unwrap()))
            .collect()
    }
}

fn first_exit(steps: &[f64], row: &[bool]) -> Option<f64> {
    row.iter().position(|&b| !b).map(|k| steps[k])
}

pub struct Bed {
    pub outlier: f64,
    pub depth: (f64, f64),
    pub pad: (f64, f64),
    pub road: (f64, f64),
    pub carved_above: f64,
}

impl Bed {
    /// A mouth probed along the main river looks too wide. Bound the
    /// width by the chain's median, then compute depth before adding the
    /// edge overlap and finally capping it against nearby roads.
    pub fn finish(&self, width: &mut [f64], base: f64, clear: Option<&[f64]>) -> Vec<f64> {
        let cap = if width.len() >= 3 {
            let v = self.outlier * median(&mut width.to_vec());
            if v < base {
                base
            } else {
                v
            }
        } else {
            f64::INFINITY
        };
        let mut depth = Vec::with_capacity(width.len());
        for (i, w) in width.iter_mut().enumerate() {
            let raw = minimum(*w, cap);
            depth.push((raw / 8.).clamp(self.depth.0, self.depth.1));
            *w = raw * self.pad.0 + self.pad.1;
            if let Some(c) = clear {
                let d = c[i] - self.road.0;
                let half = if d < self.road.1 { self.road.1 } else { d };
                *w = minimum(*w, 2. * half);
            }
        }
        depth
    }

    pub fn carve(&self, levels: &mut [f64], carved: &[f64]) {
        for (z, &bed) in levels.iter_mut().zip(carved) {
            if bed.is_finite() {
                *z = bed + self.carved_above;
            }
        }
    }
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
    fn minimum_level_flows_downstream() {
        let z = [10., 8., 12., 9., 6.].repeat(5);
        assert_eq!(levels(&z, 1, 0.25), [10.25, 8.25, 8.25, 8.25, 6.25]);
        assert_eq!(smooth(&[5., 1., 3., 0.], 3, 1), [5., 3., 1., 0.]);
        assert_eq!(smooth(&[4., 1.], 5, 7), [4., 1.]);
    }

    #[test]
    fn opposite_bank_samples_and_shift() {
        let bank = Banks {
            base: 4.,
            max: 20.,
            step: 4.,
            window: 1,
            average: 1,
        };
        let p = [[0., 0.], [3., 0.], [6., 0.]];
        let cross = bank.transects(&p, &[true, false, true], norm).unwrap();
        assert_eq!(
            cross.probes(&p, 1.).unwrap(),
            [[0., 2.], [0., 6.], [6., 2.], [6., 6.]]
        );
        let left = cross.first_out(&[true, true, false, false]);
        assert_eq!(left, [6., 2.]);
        let (w, c) = bank.shape(&p, &cross, &left, &[2., 2.]);
        assert_eq!(w, [8., 4., 4.]);
        assert_eq!(c, [[0., 2.], [3., 0.], [6., 0.]]);
    }

    #[test]
    fn depth_precedes_padding_and_road_cap() {
        let bed = Bed {
            outlier: 4.,
            depth: (1., 8.),
            pad: (1.1, 2.),
            road: (1., 1.5),
            carved_above: 0.05,
        };
        let mut width = [16., 20., 780.];
        assert_eq!(
            bed.finish(&mut width, 12., Some(&[2., 2., 3.])),
            [2., 2.5, 8.]
        );
        assert_eq!(width, [3., 3., 4.]);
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
