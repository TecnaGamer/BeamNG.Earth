//! roads.TunnelProfiles: a long tunnel's line whole again from the map cells' copies of it.
//!
//! A map cell follows a road only pmtiles.CAP rings of tiles out, so a road of over about ten kilometres is cut in every
//! cell's copy, each copy elsewhere. The cut end of a tunnel was taken for a portal: the Gotthard road tunnel ended
//! under a mountain, 5.8 km short, and its floor climbed 1,300 m to the ground there (GitHub #1649). Comparisons, IEEE
//! products, sums and sqrt only, no hash order: the same on every machine.
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1};
use pyo3::prelude::*;

type P = [f64; 2];

fn gap(a: P, b: P) -> f64 {
    ((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1])).sqrt()
}

/// The nearest place of l to p: (distance, segment, the point there), the first of equals.
fn nearest(l: &[P], p: P) -> Option<(f64, usize, P)> {
    let mut best: Option<(f64, usize, P)> = None;
    for (k, w) in l.windows(2).enumerate() {
        let (dx, dy) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
        let l2 = dx * dx + dy * dy;
        let t = if l2 > 0.0 { (((p[0] - w[0][0]) * dx + (p[1] - w[0][1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
        let q = [w[0][0] + t * dx, w[0][1] + t * dy];
        let d = gap(p, q);
        if best.is_none_or(|b| d < b.0) {
            best = Some((d, k, q));
        }
    }
    best
}

/// Whether each place is within tol of a line, as nearest tells it: the line in runs, each with its box (two copies of a
/// 24 km tunnel are 36 million distances).
struct Near<'a> {
    line: &'a [P],
    boxes: Vec<[f64; 4]>,
    tol: f64,
}

impl<'a> Near<'a> {
    const RUN: usize = 32;

    fn new(line: &'a [P], tol: f64) -> Self {
        let pad = tol * (1.0 + 1e-9) + 1e-6;
        let boxes = (0..line.len().saturating_sub(1)).step_by(Self::RUN).map(|a| {
            let b = line[a..=(a + Self::RUN).min(line.len() - 1)].iter()
                .fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                      |b, v| [b[0].min(v[0]), b[1].min(v[1]), b[2].max(v[0]), b[3].max(v[1])]);
            [b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad]
        }).collect();
        Near { line, boxes, tol }
    }

    fn at(&self, p: P) -> bool {
        self.boxes.iter().enumerate().any(|(n, b)| {
            p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3]
                && nearest(&self.line[n * Self::RUN..=((n + 1) * Self::RUN).min(self.line.len() - 1)], p)
                    .is_some_and(|d| d.0 <= self.tol)
        })
    }
}

/// How nearly the same way a copy runs where it goes on: within 45 degrees.
const SAME_WAY_COS: f64 = 0.7071067811865476;

/// line, carried on at its end along whichever copy goes on farthest from there, again and again. A copy goes on where
/// the end lies on it within tol, it runs the same way there, `least` or more of it is left, and what is left is not
/// back over the line (a ring's copies).
fn grown(mut line: Vec<P>, copies: &[Vec<P>], tol: f64, least: f64) -> Vec<P> {
    for _ in 0..copies.len() {
        let n = line.len();
        let (end, dir) = (line[n - 1], [line[n - 1][0] - line[n - 2][0], line[n - 1][1] - line[n - 2][1]]);
        let mut best: Option<(f64, Vec<P>)> = None;
        let near = Near::new(&line, tol);
        for c in copies {
            let Some((d, k, q)) = nearest(c, end) else { continue };
            let on = [c[k + 1][0] - c[k][0], c[k + 1][1] - c[k][1]];
            if d > tol || on[0] * dir[0] + on[1] * dir[1] <= SAME_WAY_COS * gap(on, [0.0; 2]) * gap(dir, [0.0; 2]) {
                continue;
            }
            let rest = &c[k + 1..];
            let left = gap(q, rest[0]) + rest.windows(2).map(|w| gap(w[0], w[1])).sum::<f64>();
            if left < least || best.as_ref().is_some_and(|b| left <= b.0) {
                continue;
            }
            let back = rest.iter().filter(|&&p| near.at(p)).count();
            if 2 * back > rest.len() {
                continue;
            }
            // (no point crowding the end: a line's points stand a step apart)
            let from = usize::from(rest.len() > 1 && 2.0 * gap(end, rest[0]) < gap(rest[0], rest[1]));
            best = Some((left, rest[from..].to_vec()));
        }
        match best {
            Some((_, more)) => line.extend(more),
            None => break,
        }
    }
    line
}

/// line carried on at both its ends along its copies (grown).
pub fn whole(line: &[P], copies: &[Vec<P>], tol: f64, least: f64) -> Vec<P> {
    if line.len() < 2 {
        return line.to_vec();
    }
    let copies: Vec<Vec<P>> = copies.iter().filter(|c| c.len() >= 2).cloned().collect();
    let mut out = grown(line.to_vec(), &copies, tol, least);
    let turned: Vec<Vec<P>> = copies.iter().map(|c| c.iter().rev().copied().collect()).collect();
    out.reverse();
    out = grown(out, &turned, tol, least);
    out.reverse();
    out
}

/// whole: the first of the lines (flat [x0, y0, ...], starts n + 1 offsets in points) carried on along the others; None
/// when none goes on past it.
#[pyfunction]
pub fn tunnel_whole_line<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                              tol: f64, least: f64) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    let (xy, st) = (xy.as_array().to_vec(), starts.as_array().to_vec());
    if st.len() < 2 || st[0] < 0 || st.windows(2).any(|w| w[1] < w[0]) || 2 * st[st.len() - 1] as usize > xy.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_whole_line: the lines' offsets do not fit"));
    }
    let lines: Vec<Vec<P>> = st.windows(2).map(|w| (w[0] as usize..w[1] as usize).map(|i| [xy[2 * i], xy[2 * i + 1]]).collect())
        .collect();
    let out = whole(&lines[0], &lines[1..], tol, least);
    if out.len() == lines[0].len() {
        return Ok(None);
    }
    let a = numpy::ndarray::Array2::from_shape_vec((out.len(), 2), out.into_iter().flatten().collect())
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(Some(a.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn near_by_runs_is_nearest() {
        let line: Vec<P> = (0..150).map(|k| k as f64).map(|k| [4.0 * k, 3.0 * ((k as i64 * 7) % 5) as f64]).collect();
        for n in [2usize, 32, 33, 34, 150] {
            let near = Near::new(&line[..n], 2.5);
            for k in 0..1500 {
                let p = [(k * 37 % 640) as f64 - 10.0, (k * 11 % 40) as f64 * 0.5 - 4.0];
                assert_eq!(near.at(p), nearest(&line[..n], p).is_some_and(|d| d.0 <= 2.5));
            }
        }
    }

    fn road(a: f64, b: f64) -> Vec<P> {
        let n = ((b - a) / 4.0).ceil() as usize;
        (0..=n).map(|k| a + (b - a) * k as f64 / n as f64).map(|x| [x, 0.0001 * x * x]).collect()
    }

    #[test]
    fn cut_copies_make_the_whole_line() {
        let got = whole(&road(300.0, 700.0), &[road(0.0, 310.0), road(301.0, 698.0), road(650.0, 900.0), road(850.0, 1200.0)],
                        1.0, 20.0);
        assert_eq!((got[0], got[got.len() - 1]), ([0.0, 0.0], [1200.0, 144.0]));
        let steps: Vec<f64> = got.windows(2).map(|w| w[1][0] - w[0][0]).collect();
        assert!(steps.iter().all(|&d| d > 1.0 && d < 8.0), "{steps:?}");
    }

    #[test]
    fn whole_copies_rings_and_other_roads_add_nothing() {
        let l = road(0.0, 500.0);
        assert_eq!(whole(&l, &[road(0.0, 500.3), l.clone()], 1.0, 20.0), l);
        // a ring: its end is its start, and every copy goes on from there
        let ring: Vec<P> = [[0.0, 0.0], [30.0, 0.0], [30.0, 30.0], [0.0, 30.0], [0.0, 0.0]].to_vec();
        assert_eq!(whole(&ring, &[ring.clone()], 1.0, 20.0), ring);
        // one that comes the other way, one that only crosses the end, one 5 m beside it
        let across = vec![[500.0, -100.0], [500.0, 100.0]];
        let beside: Vec<P> = road(400.0, 900.0).into_iter().map(|p| [p[0], p[1] + 5.0]).collect();
        let back: Vec<P> = road(490.0, 900.0).into_iter().rev().collect();
        assert_eq!(whole(&l, &[beside, back, across], 1.0, 20.0), l);
    }
}
