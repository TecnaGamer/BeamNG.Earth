//! Assign the finished, already closed and unaligned deck triangles to centreline pieces.
//! Coordinates for scoring, bounds and outlines are all in the tile's collider frame.
use crate::dm::Dm;
use crate::roadnet::pyfloat::py_round;
use numpy::{ndarray::ArrayView2, IntoPyArray, PyArray1, PyReadonlyArray2};
use pyo3::{exceptions::PyValueError, prelude::*};

type Part = (Vec<i64>, [f64; 6], Vec<f64>);

struct Piece<'a> {
    line: ArrayView2<'a, f64>,
    bounds: [f64; 6],
    padding: f64,
    triangles: Vec<i64>,
}

fn cuts<'a>(
    lines: &[ArrayView2<'a, f64>],
    widths: &[f64],
    length: f64,
    cap: usize,
    margin: f64,
) -> Option<Vec<Piece<'a>>> {
    use numpy::ndarray::s;
    let mut pieces = Vec::new();
    for (&line, width) in lines.iter().zip(widths) {
        let (mut first, mut cut, mut distance) = (0_usize, 0., 0.);
        for end in 1..=line.nrows() {
            let last = end == line.nrows();
            if !last {
                distance += (line[[end, 0]] - line[[end - 1, 0]])
                    .dhypot(line[[end, 1]] - line[[end - 1, 1]]);
            }
            let next = (distance / length).floor();
            if !last && next == cut {
                continue;
            }
            if pieces.len() == cap {
                return None;
            }
            let points = line.slice_move(s![first.saturating_sub(1)..end, ..]);
            let mut bounds = [f64::INFINITY; 6];
            bounds[3..].fill(f64::NEG_INFINITY);
            for p in points.rows() {
                for j in 0..3 {
                    bounds[j] = bounds[j].min(p[j]);
                    bounds[j + 3] = bounds[j + 3].max(p[j]);
                }
            }
            pieces.push(Piece {
                line: points,
                bounds,
                padding: width + margin,
                triangles: Vec::new(),
            });
            first = end;
            cut = next;
        }
    }
    Some(pieces)
}

impl Piece<'_> {
    fn score(&self, [x, y, z]: [f64; 3], z_lo: f64, z_hi: f64, best: f64) -> f64 {
        let b = self.bounds;
        let dx = (b[0] - x).max(x - b[3]).max(0.);
        let dy = (b[1] - y).max(y - b[4]).max(0.);
        if (dx * dx + dy * dy).sqrt() > best {
            return f64::INFINITY;
        }
        let mut closest = f64::INFINITY;
        let mut height = self.line[[0, 2]];
        // A short first cut may consist solely of the starting vertex.
        for end in 0..self.line.nrows() {
            let a = self.line.row(end.saturating_sub(1));
            let b = self.line.row(end);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let length2 = dx * dx + dy * dy;
            let (px, py) = (x - a[0], y - a[1]);
            let t = if length2 > 0. {
                ((px * dx + py * dy) / length2).clamp(0., 1.)
            } else {
                0.
            };
            let (ex, ey) = (px - t * dx, py - t * dy);
            let d2 = ex * ex + ey * ey;
            if d2 < closest {
                closest = d2;
                height = a[2] + t * (b[2] - a[2]);
            }
        }
        closest.sqrt() + (height + z_lo - z).max(z - (height + z_hi)).max(0.)
    }

    fn finish(self, pos: ArrayView2<f64>, tri: ArrayView2<i64>, z_lo: f64, z_hi: f64) -> Part {
        let [x0, y0, z0, x1, y1, z1] = self.bounds;
        let mut bounds = [
            x0 - self.padding,
            y0 - self.padding,
            z0 + z_lo,
            x1 + self.padding,
            y1 + self.padding,
            z1 + z_hi,
        ]
        .map(|x| py_round(x, 1));
        let mut points = Vec::with_capacity(self.triangles.len() * 3);
        for &index in &self.triangles {
            for &i in tri.row(index as usize) {
                let p = pos.row(i as usize);
                points.push([p[0], p[1]]);
                for j in 0..2 {
                    bounds[j] = bounds[j].min((p[j] * 10.).floor() / 10.);
                    bounds[j + 3] = bounds[j + 3].max((p[j] * 10.).ceil() / 10.);
                }
            }
        }
        // Round the extreme vertices only, then discard any collinear/inverted
        // turns introduced by decimal rounding. SAT expects a convex outline.
        let rounded = hull(points)
            .into_iter()
            .map(|p| p.map(|v| py_round(v, 2)))
            .collect();
        (
            self.triangles,
            bounds,
            hull(rounded).into_iter().flatten().collect(),
        )
    }
}

fn hull(mut points: Vec<[f64; 2]>) -> Vec<[f64; 2]> {
    // Treat signed zero as a single coordinate before total-order sorting.
    for p in &mut points {
        for coord in p {
            if *coord == 0. {
                *coord = 0.;
            }
        }
    }
    points.sort_unstable_by(|a, b| a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1])));
    points.dedup();
    if points.len() <= 2 {
        return points;
    }
    let mut chain: Vec<[f64; 2]> = Vec::new();
    for reverse in [false, true] {
        let start = chain.len();
        for i in 0..points.len() {
            let p = points[if reverse { points.len() - 1 - i } else { i }];
            while chain.len() >= start + 2 {
                let a = chain[chain.len() - 2];
                let b = chain[chain.len() - 1];
                if (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0. {
                    break;
                }
                chain.pop();
            }
            chain.push(p);
        }
        chain.pop();
    }
    chain
}

fn partition(
    pos: ArrayView2<f64>,
    tri: ArrayView2<i64>,
    lines: &[ArrayView2<f64>],
    half_widths: &[f64],
    piece_m: f64,
    cap: usize,
    z_lo: f64,
    z_hi: f64,
    margin: f64,
) -> Vec<Part> {
    if lines.is_empty() || lines.len() > cap {
        return Vec::new();
    }
    // A longer cut loses the local slab height on a ramp. The unsplit deck
    // already has all of the short hold boxes, including those beyond the cap.
    let Some(mut pieces) = cuts(lines, half_widths, piece_m, cap, margin) else {
        return Vec::new();
    };
    for (i, t) in tri.rows().into_iter().enumerate() {
        let centre = std::array::from_fn(|j| {
            (pos[[t[0] as usize, j]] + pos[[t[1] as usize, j]] + pos[[t[2] as usize, j]]) / 3.
        });
        let (mut owner, mut best) = (0, f64::INFINITY);
        for (k, piece) in pieces.iter().enumerate() {
            let score = piece.score(centre, z_lo, z_hi, best);
            if score < best {
                owner = k;
                best = score;
            }
        }
        pieces[owner].triangles.push(i as i64);
    }
    pieces
        .into_iter()
        .filter(|p| !p.triangles.is_empty())
        .map(|p| p.finish(pos, tri, z_lo, z_hi))
        .collect()
}

#[pyfunction]
pub fn deck_pieces<'py>(
    py: Python<'py>,
    pos: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    lines: Vec<PyReadonlyArray2<'py, f64>>,
    half_ws: Vec<f64>,
    piece_m: f64,
    max_parts: usize,
    z_lo: f64,
    z_hi: f64,
    margin: f64,
) -> PyResult<Vec<(Bound<'py, PyArray1<i64>>, [f64; 6], Vec<f64>)>> {
    let (pos, tris) = (pos.as_array(), tris.as_array());
    let lines: Vec<_> = lines.iter().map(|l| l.as_array()).collect();
    if lines.len() != half_ws.len()
        || pos.ncols() != 3
        || tris.ncols() != 3
        || !pos.iter().all(|v| v.is_finite())
        || lines
            .iter()
            .any(|l| l.ncols() != 3 || l.nrows() < 2 || !l.iter().all(|v| v.is_finite()))
        || tris.iter().any(|&i| i < 0 || i as usize >= pos.nrows())
        || !half_ws.iter().all(|w| w.is_finite() && *w >= 0.)
        || !piece_m.is_finite()
        || piece_m <= 0.
        || !margin.is_finite()
        || margin < 0.
        || !z_lo.is_finite()
        || !z_hi.is_finite()
        || z_lo > z_hi
    {
        return Err(PyValueError::new_err(
            "invalid deck geometry or partition dimensions",
        ));
    }
    let parts = py.detach(|| {
        partition(
            pos, tris, &lines, &half_ws, piece_m, max_parts, z_lo, z_hi, margin,
        )
    });
    Ok(parts
        .into_iter()
        .map(|(ids, bounds, hull)| (ids.into_pyarray(py), bounds, hull))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::array;

    #[test]
    fn stacked_slabs_ties_and_widened_bounds() {
        let low = array![[0., 0., 0.], [10., 0., 0.]];
        let high = array![[0., 0., 10.], [10., 0., 10.]];
        let lines = [low.view(), high.view(), low.view()];
        let pos = array![
            [1., 0., 0.],
            [2., 0., 0.],
            [1., 3.121, 0.],
            [1., 0., 10.],
            [2., 0., 10.],
            [1., 1., 10.]
        ];
        let tris = array![[3, 4, 5], [0, 1, 2], [2, 1, 0]];
        let parts = partition(
            pos.view(),
            tris.view(),
            &lines,
            &[1.; 3],
            20.,
            48,
            -2.2,
            2.,
            0.5,
        );
        assert_eq!(parts.len(), 2);
        assert_eq!(parts[0].0, [1, 2]);
        assert_eq!(parts[1].0, [0]);
        assert_eq!(parts[0].1, [-1.5, -1.5, -2.2, 11.5, 3.2, 2.]);
        assert_eq!(parts[0].2, [1., 0., 2., 0., 1., 3.12]);
    }

    #[test]
    fn cap_accepts_the_last_short_cut() {
        let line = array![[0., 0., 0.], [10., 0., 0.]];
        let tris = array![[0, 1, 0]];
        for (count, expected) in [(48, 1), (49, 0)] {
            let parts = partition(
                line.view(),
                tris.view(),
                &vec![line.view(); count],
                &vec![1.; count],
                20.,
                48,
                -2.2,
                2.,
                0.5,
            );
            assert_eq!(parts.len(), expected);
        }
    }

    #[test]
    fn overflowing_sloped_ramp_keeps_the_legacy_hold_boxes() {
        // 50 five-percent ramp cuts. Coarsening would compare a car at the tail to
        // the low end of a longer piece rather than the local 20 m slab.
        let line = numpy::ndarray::Array2::from_shape_fn((101, 3), |(i, j)| match j {
            0 => i as f64 * 10.,
            2 => i as f64 * 0.5,
            _ => 0.,
        });
        let tris = array![[98, 99, 100]];
        assert!(partition(
            line.view(),
            tris.view(),
            &[line.view()],
            &[4.],
            20.,
            48,
            -2.2,
            2.,
            0.5
        )
        .is_empty());
    }

    #[test]
    fn centimetre_rounding_removes_flat_hull_vertices() {
        let line = array![[0., 0., 1.], [10., 0., 1.]];
        let pos = array![[0., 0., 1.], [1., -0.004, 1.], [2., 0., 1.], [1., 1., 1.]];
        let tris = array![[0, 1, 3], [1, 2, 3]];
        let parts = partition(
            pos.view(),
            tris.view(),
            &[line.view()],
            &[1.],
            20.,
            48,
            -2.2,
            2.,
            0.5,
        );
        assert_eq!(parts[0].2, [0., 0., 2., 0., 1., 1.]);
    }

    #[test]
    fn no_faces_produce_no_piece() {
        let line = array![[0., 0., 1.], [10., 0., 1.]];
        let tris = numpy::ndarray::Array2::zeros((0, 3));
        assert!(partition(
            line.view(),
            tris.view(),
            &[line.view()],
            &[1.],
            20.,
            48,
            -2.2,
            2.,
            0.5
        )
        .is_empty());
    }
}
