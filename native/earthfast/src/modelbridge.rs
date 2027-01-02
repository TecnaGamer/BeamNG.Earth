//! Fit the common approach run on the sampled deck and ground rows of an imported road bridge.

use numpy::ndarray::{Array2, ArrayView2};
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn height(
    start: f64,
    start_grade: f64,
    finish: f64,
    finish_grade: f64,
    row: usize,
    steps: usize,
    step_m: f64,
) -> f64 {
    let t = row as f64 / steps as f64;
    let a = 1.0 - t;
    let steps = steps as f64;
    a * a * ((1.0 + 2.0 * t) * start + t * steps * step_m * start_grade)
        + t * t * ((3.0 - 2.0 * t) * finish + (t - 1.0) * steps * step_m * finish_grade)
}

struct Start {
    z: f64,
    grade: f64,
    deck_blend: Vec<f64>,
}

fn within_grade(levels: &[f64], limit: f64) -> bool {
    levels.iter().all(|z| z.is_finite()) && levels.windows(2).all(|z| (z[1] - z[0]).abs() <= limit)
}

/// `ground` runs outward from the seam and `deck` runs inward. Both start at the seam. Columns have the same
/// order in both, with gaps in `columns` separating carriageways. NaNs in the output leave the input unchanged.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn model_bridge_approach<'py>(
    py: Python<'py>,
    ground: PyReadonlyArray2<'py, f64>,
    deck: PyReadonlyArray2<'py, f64>,
    columns: Vec<usize>,
    min_steps: usize,
    blend_steps: usize,
    step_m: f64,
    grade_limit: f64,
    gap_limit: f64,
) -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>)> {
    let (outer, inner) = fit(
        ground.as_array(),
        deck.as_array(),
        &columns,
        Limits {
            min_steps,
            blend_steps,
            step_m,
            grade: grade_limit,
            gap: gap_limit,
        },
    )
    .ok_or_else(|| PyValueError::new_err("model_bridge_approach: invalid sample grid"))?;
    Ok((outer.into_pyarray(py), inner.into_pyarray(py)))
}

/// What an approach may be: its shortest run and its blend onto the deck (steps of step_m), its steepest grade and the
/// largest gap between deck and ground at the seam (m).
#[derive(Clone, Copy)]
struct Limits {
    min_steps: usize,
    blend_steps: usize,
    step_m: f64,
    grade: f64,
    gap: f64,
}

/// model_bridge_approach's (outer, inner) heights, or None for a grid that is none.
fn fit(
    ground: ArrayView2<f64>,
    deck: ArrayView2<f64>,
    columns: &[usize],
    lim: Limits,
) -> Option<(Array2<f64>, Array2<f64>)> {
    let Limits {
        min_steps,
        blend_steps,
        step_m,
        grade: grade_limit,
        gap: gap_limit,
    } = lim;
    let width = columns.len();
    if ground.ncols() != width
        || deck.ncols() != width
        || deck.nrows() <= blend_steps
        || deck.nrows() < 2
        || columns.windows(2).any(|pair| pair[0] >= pair[1])
        || !(step_m > 0.0 && min_steps > 0)
    {
        return None;
    }
    let mut outer = Array2::from_elem(ground.dim(), f64::NAN);
    let mut inner = Array2::from_elem((blend_steps, width), f64::NAN);
    if ground.nrows() <= min_steps {
        return Some((outer, inner));
    }
    let limit = grade_limit * step_m;
    let starts: Vec<Option<Start>> = (0..width)
        .map(|col| {
            let gap = deck[[0, col]] - ground[[0, col]];
            if !gap.is_finite() || gap.abs() > gap_limit {
                return None;
            }
            let deck_grade = (deck[[0, col]] - deck[[1, col]]) / step_m;
            if !deck_grade.is_finite() {
                return None;
            }
            if gap >= 0.0 {
                return Some(Start {
                    z: deck[[0, col]],
                    grade: deck_grade,
                    deck_blend: Vec::new(),
                });
            }
            if blend_steps == 0 {
                return None;
            }
            let grade = (ground[[1, col]] - ground[[0, col]]) / step_m;
            let blend: Vec<f64> = (0..=blend_steps)
                .map(|row| {
                    deck[[row, col]]
                        + height(-gap, deck_grade - grade, 0.0, 0.0, row, blend_steps, step_m).max(0.0)
                })
                .collect();
            within_grade(&blend, limit).then_some(Start {
                z: ground[[0, col]],
                grade,
                deck_blend: blend,
            })
        })
        .collect();

    // Keep the shortest run that fits the most contiguous pairs of columns on each carriageway.
    let mut first = 0;
    while first < width {
        let end = (first + 1..width)
            .find(|&col| columns[col] - columns[col - 1] > 1)
            .unwrap_or(width);
        let mut best_count = 0;
        for steps in min_steps..ground.nrows() {
            let profiles: Vec<_> = (first..end)
                .map(|col| {
                    let start = starts[col].as_ref()?;
                    if (0..=steps).any(|row| !ground[[row, col]].is_finite()) {
                        return None;
                    }
                    let finish = ground[[steps, col]];
                    let finish_grade = (finish - ground[[steps - 1, col]]) / step_m;
                    let profile: Vec<f64> = (0..=steps)
                        .map(|row| {
                            height(
                                start.z,
                                start.grade,
                                finish,
                                finish_grade,
                                row,
                                steps,
                                step_m,
                            )
                            .max(ground[[row, col]])
                        })
                        .collect();
                    within_grade(&profile, limit).then_some(profile)
                })
                .collect();
            let adjacent = |i: usize| {
                profiles[i].is_some()
                    && ((i > 0 && profiles[i - 1].is_some())
                        || (i + 1 < profiles.len() && profiles[i + 1].is_some()))
            };
            let count = (0..profiles.len()).filter(|&i| adjacent(i)).count();
            if count <= best_count {
                continue;
            }
            best_count = count;
            for (i, profile) in profiles.iter().enumerate() {
                let col = first + i;
                outer.column_mut(col).fill(f64::NAN);
                inner.column_mut(col).fill(f64::NAN);
                if adjacent(i) {
                    for (row, &z) in profile.as_ref().unwrap().iter().enumerate() {
                        outer[[row, col]] = z;
                    }
                    for (row, &z) in starts[col]
                        .as_ref()
                        .unwrap()
                        .deck_blend
                        .iter()
                        .skip(1)
                        .enumerate()
                    {
                        inner[[row, col]] = z;
                    }
                }
            }
            if count == end - first {
                break;
            }
        }
        first = end;
    }
    Some((outer, inner))
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIM: Limits = Limits {
        min_steps: 4,
        blend_steps: 6,
        step_m: 2.0,
        grade: 0.18,
        gap: 6.0,
    };

    fn finite(a: &Array2<f64>, col: usize) -> Vec<f64> {
        a.column(col).iter().copied().filter(|z| z.is_finite()).collect()
    }

    #[test]
    fn a_higher_deck_comes_down_on_the_shortest_run_the_grade_allows() {
        let (ground, deck) = (Array2::from_elem((33, 2), 6.0), Array2::from_elem((7, 2), 10.0));
        let (outer, inner) = fit(ground.view(), deck.view(), &[3, 4], LIM).unwrap();
        for col in 0..2 {
            let z = finite(&outer, col);
            assert_eq!(z.len(), 18, "34 m: 32 m would be steeper than the limit");
            assert_eq!((z[0], z[17]), (10.0, 6.0));
            assert!(within_grade(&z, 0.36));
        }
        assert!(inner.iter().all(|z| z.is_nan()), "the deck itself stays as it is");
    }

    #[test]
    fn a_lower_deck_is_met_by_a_blend_that_stays_above_it() {
        let ground = Array2::from_shape_fn((33, 2), |(row, _)| 10.05 + 0.30 * row as f64);
        let deck = Array2::from_elem((7, 2), 10.0);
        let (outer, inner) = fit(ground.view(), deck.view(), &[0, 1], LIM).unwrap();
        for col in 0..2 {
            let z = finite(&inner, col);
            assert_eq!(z.len(), 6);
            assert!(z.iter().all(|&z| z >= 10.0));
            assert_eq!(z[5], 10.0);
            assert!((z[0] - outer[[0, col]]).abs() <= 0.36);
        }
    }

    #[test]
    fn carriageways_are_fitted_apart() {
        // (the second one's gap is over the limit; a column with no neighbour carries no surface)
        let ground = Array2::from_shape_fn((33, 5), |(_, col)| if col < 2 { 9.0 } else { 3.0 });
        let deck = Array2::from_elem((7, 5), 10.0);
        let (outer, _) = fit(ground.view(), deck.view(), &[0, 1, 5, 6, 9], LIM).unwrap();
        assert!(outer[[0, 0]] == 10.0 && outer[[0, 1]] == 10.0);
        assert!((2..5).all(|col| finite(&outer, col).is_empty()));
        let (ground, deck) = (Array2::from_elem((33, 2), 9.0), Array2::from_elem((7, 2), 10.0));
        let (outer, _) = fit(ground.view(), deck.view(), &[0, 2], LIM).unwrap();
        assert!(outer.iter().all(|z| z.is_nan()));
    }

    #[test]
    fn a_grid_that_is_none_is_refused() {
        let (ground, deck) = (Array2::from_elem((33, 2), 9.0), Array2::from_elem((7, 2), 10.0));
        assert!(fit(ground.view(), deck.view(), &[1, 0], LIM).is_none());
        assert!(fit(ground.view(), deck.view(), &[0], LIM).is_none());
        assert!(fit(ground.view(), deck.view(), &[0, 1], Limits { blend_steps: 7, ..LIM }).is_none());
    }
}
