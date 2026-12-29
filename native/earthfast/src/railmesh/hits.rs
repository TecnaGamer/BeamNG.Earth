//! Ordered crossings for long road and rail polylines (GitHub #1327).
use super::{arclengths, points, Bounds, Point};
use numpy::PyReadonlyArray2;
use pyo3::prelude::*;

const RUN: usize = 32;

fn bounds(line: &[Point]) -> Bounds {
    let Point(x, y) = line[0];
    let mut b = [x, y, x, y];
    for &Point(x, y) in &line[1..] {
        b = [b[0].min(x), b[1].min(y), b[2].max(x), b[3].max(y)];
    }
    super::expanded(b, 1e-7) // Allow for rounding at endpoints, in metres.
}

fn runs(line: &[Point]) -> impl Iterator<Item = &[Point]> {
    // Consecutive runs share a point but never a segment.
    (0..line.len().saturating_sub(1))
        .step_by(RUN)
        .map(move |i| &line[i..line.len().min(i + RUN + 1)])
}

fn visit(a: &[Point], b: &[Point], mut pair: impl FnMut(usize, &[Point], &[Point])) {
    let boxes: Vec<_> = runs(b).map(|line| (bounds(line), line)).collect();
    let mut near = Vec::new();
    for (k, part) in runs(a).enumerate() {
        let [x, y, xmax, ymax] = bounds(part);
        near.clear();
        for &(bb, line) in &boxes {
            if x <= bb[2] && y <= bb[3] && xmax >= bb[0] && ymax >= bb[1] {
                near.push(line);
            }
        }
        // Keep a's segment outside the loop over b's runs, even for repeated hits.
        for (i, p) in part.windows(2).enumerate() {
            for line in &near {
                for q in line.windows(2) {
                    pair(k * RUN + i, p, q);
                }
            }
        }
    }
}

#[pyfunction]
pub(super) fn rail_seg_hits(
    a: PyReadonlyArray2<f64>,
    b: PyReadonlyArray2<f64>,
) -> PyResult<Vec<f64>> {
    let (a, b) = (points(a)?, points(b)?);
    let s = arclengths(&a);
    let mut hits = Vec::new();
    visit(&a, &b, |i, p, q| {
        let r = p[1] - p[0];
        let t = q[1] - q[0];
        let den = r.0 * t.1 - r.1 * t.0;
        if den.abs() < 1e-12 {
            return;
        }
        let d = q[0] - p[0];
        let u = (d.0 * t.1 - d.1 * t.0) / den;
        let v = (d.0 * r.1 - d.1 * r.0) / den;
        if (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v) {
            hits.push(s[i] + u * (s[i + 1] - s[i]));
        }
    });
    Ok(hits)
}

#[test]
fn sparse_crossing_visits_only_four_run_pairs() {
    let a: Vec<_> = (0..=4096).map(|i| Point(i as f64, 0.0)).collect();
    let b: Vec<_> = (-1024..=1024).map(|j| Point(2048.0, j as f64)).collect();
    let mut n = 0;
    visit(&a, &b, |_, _, _| n += 1);
    assert_eq!(n, 4 * RUN * RUN);
}
