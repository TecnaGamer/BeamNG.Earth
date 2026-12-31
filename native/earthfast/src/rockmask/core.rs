//! Steepest cell corners and the connected wall footprint before road and land exclusions.
use std::ops::{Add, Div, Mul, Sub};

pub trait Height:
    Copy
    + Into<f64>
    + PartialOrd
    + Add<Output = Self>
    + Sub<Output = Self>
    + Mul<Output = Self>
    + Div<Output = Self>
{
    fn abs(self) -> Self;
    fn finite(self) -> bool;
    fn from_f64(x: f64) -> Self;
}
impl Height for f64 {
    fn abs(self) -> Self {
        self.abs()
    }
    fn finite(self) -> bool {
        self.is_finite()
    }
    fn from_f64(x: f64) -> Self {
        x
    }
}
impl Height for f32 {
    fn abs(self) -> Self {
        self.abs()
    }
    fn finite(self) -> bool {
        self.is_finite()
    }
    fn from_f64(x: f64) -> Self {
        x as f32
    }
}

// Unlike float::max, a missing sample invalidates the whole cell.
fn maximum<T: Height>(a: T, b: T) -> T {
    if a > b || a.into().is_nan() {
        a
    } else {
        b
    }
}

pub fn rises<T: Height>(h: &[T], cols: usize) -> Vec<T> {
    if cols < 2 || h.len() <= cols {
        return Vec::new();
    }
    let mut out = Vec::with_capacity((cols - 1) * (h.len() / cols - 1));
    for (top, bottom) in h.chunks_exact(cols).zip(h.chunks_exact(cols).skip(1)) {
        for (a, b) in top.windows(2).zip(bottom.windows(2)) {
            // The two steepest orthogonal edges meet at one corner.
            let x = maximum((a[1] - a[0]).abs(), (b[1] - b[0]).abs());
            let y = maximum((b[0] - a[0]).abs(), (b[1] - a[1]).abs());
            out.push(x * x + y * y);
        }
    }
    out
}

#[derive(Clone, Copy)]
pub struct Halo {
    pub shoulder: usize,
    pub apron: usize,
    pub gap: usize,
}

pub struct Mask {
    pub rows: usize,
    pub cols: usize,
    pub cells: Vec<bool>,
}

#[derive(Clone, Copy, PartialOrd, PartialEq)]
enum Grade {
    Missing,
    Flat,
    Slope,
    Steep,
    Core,
}

#[derive(Clone, Copy)]
enum Pass {
    Shoulder,
    Cardinal,
    Diagonal,
    Dilate,
    Erode,
}

fn adjacent(input: &[bool], i: usize, w: usize, pass: Pass) -> bool {
    let cross = input[i] || input[i - 1] || input[i + 1] || input[i - w] || input[i + w];
    match pass {
        Pass::Cardinal => cross,
        Pass::Erode => [i - w, i, i + w]
            .into_iter()
            .all(|j| input[j - 1] && input[j] && input[j + 1]),
        _ => cross || input[i - w - 1] || input[i - w + 1] || input[i + w - 1] || input[i + w + 1],
    }
}

/// With a seed, extend an existing wall on squared grades. Otherwise
/// start with squared rises and apply the support and shoulder tests first.
/// Every pass consumes one cell of the halo on each edge.
pub fn footprint<T: Height>(
    values: &[T],
    shape: [usize; 2],
    step: f64,
    seed: Option<&[bool]>,
    halo: Halo,
) -> Option<Mask> {
    let [rows, cols] = shape;
    if rows.checked_mul(cols)? != values.len() || seed.is_some_and(|m| m.len() != values.len()) {
        return None;
    }
    let base = if seed.is_some() {
        0
    } else {
        halo.shoulder.checked_add(2)?
    };
    let pad = base
        .checked_add(halo.apron)?
        .checked_add(halo.gap.checked_mul(2)?)?;
    let margin = pad.checked_mul(2)?;
    let height = rows.saturating_sub(margin);
    let width = cols.saturating_sub(margin);
    let mut mask = Mask {
        rows: height,
        cols: width,
        cells: Vec::with_capacity(height * width),
    };
    if height == 0 || width == 0 {
        return Some(mask);
    }
    let area = T::from_f64(step * step);
    let grade = |v: T| if seed.is_some() { v } else { v / area };
    let steep = T::from_f64(1.15 * 1.15);
    let core = T::from_f64(1.35 * 1.35);
    let slope = T::from_f64(0.58 * 0.58);
    // Quantise once so each growth step reads one byte per grade.
    let grades: Vec<_> = values
        .iter()
        .map(|&v| {
            let g = grade(v);
            if !g.finite() {
                Grade::Missing
            } else if g >= core {
                Grade::Core
            } else if g >= steep {
                Grade::Steep
            } else if g >= slope {
                Grade::Slope
            } else {
                Grade::Flat
            }
        })
        .collect();
    let mut current = vec![false; values.len()];
    let mut scratch = vec![false; values.len()];
    let mut offset = 0;
    if let Some(keep) = seed {
        current.copy_from_slice(keep);
    } else {
        offset = 2;
        // A finite core cell already supplies one vote. Stop at the
        // second supported cell anywhere in its 5 by 5 neighbourhood.
        for y in 2..rows - 2 {
            for x in 2..cols - 2 {
                let i = y * cols + x;
                if grades[i] != Grade::Core {
                    continue;
                }
                current[i] = (y - 2..=y + 2).any(|r| {
                    (x - 2..=x + 2).any(|c| {
                        let j = r * cols + c;
                        i != j && grades[j] >= Grade::Steep
                    })
                });
            }
        }
    }
    let mut advance = |pass: Pass| {
        offset += 1;
        for y in offset..rows - offset {
            for x in offset..cols - offset {
                let i = y * cols + x;
                let eligible = match pass {
                    Pass::Dilate | Pass::Erode => true,
                    Pass::Shoulder => grades[i] >= Grade::Steep,
                    Pass::Cardinal | Pass::Diagonal => grades[i] >= Grade::Slope,
                };
                scratch[i] = eligible && adjacent(&current, i, cols, pass);
            }
        }
        std::mem::swap(&mut current, &mut scratch);
    };
    if seed.is_none() {
        for _ in 0..halo.shoulder {
            advance(Pass::Shoulder);
        }
    }
    // Establish an edge-connected shoulder before following diagonals.
    for k in 0..halo.apron {
        advance(if k < halo.apron / 2 {
            Pass::Cardinal
        } else {
            Pass::Diagonal
        });
    }
    // Close small dents without filling missing DEM samples.
    for _ in 0..halo.gap {
        advance(Pass::Dilate);
    }
    for _ in 0..halo.gap {
        advance(Pass::Erode);
    }
    for y in pad..rows - pad {
        for x in pad..cols - pad {
            let i = y * cols + x;
            mask.cells.push(current[i] && grades[i] != Grade::Missing);
        }
    }
    Some(mask)
}

#[cfg(test)]
mod tests {
    use super::*;
    const HALO: Halo = Halo {
        shoulder: 1,
        apron: 6,
        gap: 1,
    };
    #[test]
    fn opposite_edges_do_not_cancel() {
        assert_eq!(rises(&[0., 2., 2., 0.], 2), [8.]);
        assert_eq!(rises(&[0f32, 3., 4., 7.], 2), [25.]);
    }
    #[test]
    fn one_missing_corner_invalidates_a_cell() {
        for i in 0..4 {
            let mut h = [0.; 4];
            h[i] = f64::NAN;
            assert!(rises(&h, 2)[0].is_nan());
        }
    }
    #[test]
    fn isolated_core_needs_support() {
        let mut g = [0.; 25 * 25];
        let center = 12 * 25 + 12;
        g[center] = 4.;
        let check = |grid: &[f64]| footprint(grid, [25, 25], 1., None, HALO).unwrap().cells[4];
        assert!(!check(&g));
        g[center + 2] = 1.15 * 1.15;
        assert!(check(&g));
    }
    #[test]
    fn close_dent_but_leave_void() {
        let mut g = [4.; 20 * 21];
        g[9 * 21 + 9] = 0.;
        g[10 * 21 + 11] = f64::NAN;
        let m = footprint(&g, [20, 21], 1., Some(&[true; 420]), HALO).unwrap();
        assert_eq!((m.rows, m.cols), (4, 5));
        assert!(m.cells[6]);
        assert!(!m.cells[13]);
    }
}
