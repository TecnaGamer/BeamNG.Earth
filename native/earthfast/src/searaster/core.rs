//! Water raster operations. Grids use row-major pixel coordinates. The level
//! estimator works in f64 until the final write into the f32 raster.
use std::ops::RangeInclusive;

#[derive(Clone, Copy)]
pub struct Grid {
    pub rows: usize,
    pub cols: usize,
}

fn span(x: usize, r: usize, size: usize) -> RangeInclusive<usize> {
    x.saturating_sub(r)..=x.saturating_add(r).min(size - 1)
}

impl Grid {
    /// Inclusive bounds of all set pixels. Avoid two full coordinate arrays
    /// for each mask, especially large tidal areas and lakes.
    pub fn bounds(self, m: &[bool]) -> Option<(usize, usize, usize, usize)> {
        if m.is_empty() {
            return None;
        }
        let (mut top, mut bottom, mut left, mut right) = (self.rows, 0, self.cols, 0);
        for (j, row) in m.chunks_exact(self.cols).enumerate() {
            if let Some(i) = row.iter().position(|&x| x) {
                top = top.min(j);
                bottom = j;
                left = left.min(i);
                right = right.max(row.iter().rposition(|&x| x).unwrap());
            }
        }
        (top < self.rows).then_some((top, bottom, left, right))
    }

    /// shore_steps alternates 4 and 8 neighbours. At most floor(k/2)
    /// diagonal moves fit in k steps; scan exactly that octagon.
    pub fn touches(self, m: &[bool], other: &[bool], k: usize) -> bool {
        let Some((j0, j1, i0, i1)) = self.bounds(m) else {
            return false;
        };
        let lo = i0.saturating_sub(k);
        let hi = i1.saturating_add(k).min(self.cols - 1);
        let reach = k.saturating_add(k / 2);
        for y in j0.saturating_sub(k)..=j1.saturating_add(k).min(self.rows - 1) {
            let row = &other[y * self.cols..][lo..=hi];
            for (x, &set) in row.iter().enumerate() {
                if !set {
                    continue;
                }
                for j in y.saturating_sub(k).max(j0)..=y.saturating_add(k).min(j1) {
                    let dx = k.min(reach - y.abs_diff(j));
                    if m[j * self.cols..][span(x + lo, dx, self.cols)].contains(&true) {
                        return true;
                    }
                }
            }
        }
        false
    }

    /// Flood only the new frontier of the wide channel, always within
    /// this river. A whole-cell pass per metre of half-width is costly.
    pub fn remove_wide(self, m: &[bool], steps: &[i16], outline: &mut [bool], k: usize) {
        let w = self.cols;
        let mut front = Vec::new();
        let mut seen = vec![false; m.len()];
        for (i, &s) in steps.iter().enumerate() {
            if s >= k as i16 {
                seen[i] = true;
                outline[i] = false;
                // A wide core can cover almost the whole cell. Queue
                // only core pixels with a neighbour outside that core.
                if (i >= w && steps[i - w] < k as i16)
                    || (i + w < m.len() && steps[i + w] < k as i16)
                    || (i % w > 0 && steps[i - 1] < k as i16)
                    || (i % w + 1 < w && steps[i + 1] < k as i16)
                {
                    front.push(i);
                }
            }
        }
        let mut next = Vec::new();
        for _ in 0..k {
            if front.is_empty() {
                break;
            }
            next.clear();
            for &i in &front {
                let mut add = |j: usize| {
                    if m[j] && !seen[j] {
                        seen[j] = true;
                        outline[j] = false;
                        next.push(j)
                    }
                };
                if i >= w {
                    add(i - w)
                }
                if i + w < m.len() {
                    add(i + w)
                }
                if i % w > 0 {
                    add(i - 1)
                }
                if i % w + 1 < w {
                    add(i + 1)
                }
            }
            std::mem::swap(&mut front, &mut next)
        }
    }

    /// Return the local minimum inside the channel and whether a
    /// complete 3x3 window lies away from the bank.
    fn window(self, i: usize, wet: &[bool], e: &[f64]) -> (f64, bool) {
        let mut low = f64::INFINITY;
        let mut count = 0;
        for y in span(i / self.cols, 1, self.rows) {
            for x in span(i % self.cols, 1, self.cols) {
                let p = y * self.cols + x;
                if wet[p] {
                    count += 1;
                    if e[p].is_nan() || e[p] <= low {
                        low = e[p]
                    }
                }
            }
        }
        (low, count == 9)
    }

    /// Mark a whole 8-connected river flat only if its interior has
    /// samples and their 90th percentile excess passes the threshold.
    fn flattened(
        self,
        wet: &[bool],
        e: &[f64],
        low: &[f64],
        inner: &[bool],
        limit: f64,
    ) -> Vec<bool> {
        let mut pending = wet.to_vec();
        let mut flat = vec![false; wet.len()];
        let mut component = Vec::new();
        let mut excess = Vec::new();
        for seed in 0..wet.len() {
            if !pending[seed] {
                continue;
            }
            component.clear();
            excess.clear();
            component.push(seed);
            pending[seed] = false;
            let mut cursor = 0;
            while cursor < component.len() {
                let i = component[cursor];
                cursor += 1;
                if inner[i] {
                    excess.push(e[i] - low[i])
                }
                for y in span(i / self.cols, 1, self.rows) {
                    for x in span(i % self.cols, 1, self.cols) {
                        let j = y * self.cols + x;
                        if pending[j] {
                            pending[j] = false;
                            component.push(j);
                        }
                    }
                }
            }
            if p90(&mut excess) <= limit {
                for &j in &component {
                    flat[j] = true
                }
            }
        }
        flat
    }

    /// Integral images of the finite minima and their counts, added
    /// down columns first then across each row to retain rounding. The
    /// sums start at -0. (as np.cumsum, whose first element is the value
    /// itself), a cell without a minimum adds +0.
    fn box_mean(self, low: &[f64], r: usize) -> Vec<f64> {
        let stride = self.cols + 1;
        let mut prefix = vec![(0., 0.); (self.rows + 1) * stride];
        let mut columns = vec![(-0., 0.); self.cols];
        for y in 0..self.rows {
            let mut row = (-0., 0.);
            for x in 0..self.cols {
                let a = low[y * self.cols + x];
                if a.is_finite() {
                    columns[x].0 += a;
                    columns[x].1 += 1.;
                } else {
                    columns[x].0 += 0.;
                }
                row.0 += columns[x].0;
                row.1 += columns[x].1;
                prefix[(y + 1) * stride + x + 1] = row;
            }
        }
        let mut means = vec![f64::NAN; low.len()];
        for y in 0..self.rows {
            let top = y.saturating_sub(r) * stride;
            let bottom = (y.saturating_add(r).min(self.rows - 1) + 1) * stride;
            for x in 0..self.cols {
                let left = x.saturating_sub(r);
                let right = x.saturating_add(r).min(self.cols - 1) + 1;
                let (a, b, c, d) = (
                    prefix[bottom + right],
                    prefix[top + right],
                    prefix[bottom + left],
                    prefix[top + left],
                );
                let w = a.1 - b.1 - c.1 + d.1;
                if w > 0. {
                    means[y * self.cols + x] = (a.0 - b.0 - c.0 + d.0) / w
                }
            }
        }
        means
    }
}

/// NumPy's linear interpolation uses the nearer endpoint. Any NaN
/// invalidates a component, including a missing sample inside its core.
fn p90(v: &mut [f64]) -> f64 {
    if v.is_empty() || v.iter().any(|x| x.is_nan()) {
        return f64::NAN;
    }
    let q = (v.len() - 1) as f64 * 0.9;
    let t = q.fract();
    let (_, a, tail) = v.select_nth_unstable_by(q as usize, f64::total_cmp);
    let a = *a;
    let b = tail.iter().copied().reduce(f64::min).unwrap_or(a);
    if t < 0.5 {
        a + (b - a) * t
    } else {
        b - (b - a) * (1. - t)
    }
}

pub struct Dem<'a> {
    pub grid: Grid,
    pub elevations: &'a [f64],
    pub step: usize,
    pub origin: (usize, usize),
}

impl Dem<'_> {
    /// Project only the wet pixels; don't allocate fine-grid row, column
    /// or coarse index arrays. A provider returning a short grid is an error.
    fn visit(&self, m: &[bool], width: usize, mut pixel: impl FnMut(usize, usize)) -> Option<()> {
        if self.step == 0 {
            return None;
        }
        for (i, &wet) in m.iter().enumerate() {
            if !wet {
                continue;
            }
            let y = (i / width / self.step).checked_sub(self.origin.0)?;
            let x = (i % width / self.step).checked_sub(self.origin.1)?;
            if y >= self.grid.rows || x >= self.grid.cols {
                return None;
            }
            pixel(i, y * self.grid.cols + x);
        }
        Some(())
    }

    pub fn dry(&self, m: &[bool], width: usize, threshold: f64) -> Option<Vec<bool>> {
        let mut out = vec![false; m.len()];
        self.visit(m, width, |i, j| out[i] = self.elevations[j] > threshold)?;
        Some(out)
    }

    pub fn levels(
        &self,
        m: &[bool],
        width: usize,
        flat_m: f64,
        radius: usize,
        q: f64,
        bank_m: f64,
    ) -> Option<Vec<f32>> {
        let e = self.elevations;
        let mut wet = vec![false; e.len()];
        self.visit(m, width, |_, j| wet[j] = true)?;
        let mut low = vec![f64::NAN; e.len()];
        let mut inner = vec![false; e.len()];
        for (i, &water) in wet.iter().enumerate() {
            if water {
                (low[i], inner[i]) = self.grid.window(i, &wet, e)
            }
        }
        let flat = self.grid.flattened(&wet, e, &low, &inner, flat_m);
        let mut out = vec![f32::NAN; m.len()];
        if flat.contains(&true) {
            let mut sm = self.grid.box_mean(&low, radius);
            for (i, a) in sm.iter_mut().enumerate() {
                let lv = (*a / q).round_ties_even() * q;
                *a = if flat[i] && e[i] <= lv + bank_m && lv.is_finite() {
                    lv
                } else {
                    f64::NAN
                };
            }
            self.visit(m, width, |i, j| out[i] = sm[j] as f32)?;
        }
        Some(out)
    }
}

pub struct Floor {
    pub px: f32,
    pub elevation: f32,
    pub slope: f32,
    pub cap: f32,
    pub shore_slope: f32,
    pub min: f32,
    pub max: f32,
}

impl Floor {
    pub fn carve(
        &self,
        sea: &[bool],
        depth: &mut [f32],
        level: &mut [f32],
        steps: &[i16],
        bathy: Option<&[f32]>,
        bands: Option<&[f32]>,
    ) {
        for (i, &wet) in sea.iter().enumerate() {
            if !wet {
                continue;
            }
            let distance = steps[i] as f32 - 0.5;
            let generic = self.cap.min(self.slope * distance * self.px);
            depth[i] = if let Some(mosaic) = bathy {
                // A land height above a harbour isn't the sea floor. In a
                // mosaic gap, use a depth band or the generic slope.
                let target = if mosaic[i].is_finite() && mosaic[i] < -self.min {
                    (-mosaic[i]).min(self.max)
                } else if let Some(a) = bands.filter(|a| a[i].is_finite() && a[i] >= self.min) {
                    a[i].min(self.max)
                } else {
                    generic
                };
                target.min(self.shore_slope * distance * self.px)
            } else {
                generic
            };
            level[i] = self.elevation;
        }
    }
}

/// Synchronous four-neighbour dilation. Save one row before replacing it
/// so a change can travel only one pixel on each pass.
fn spread<T: Copy>(a: &mut [T], n: usize, count: usize, outside: T, step: impl Fn(T, [T; 4]) -> T) {
    let mut prev = vec![outside; n];
    for _ in 0..count {
        prev.fill(outside);
        for y in 0..n {
            let mut left = outside;
            for x in 0..n {
                let p = y * n + x;
                let here = a[p];
                let down = if y + 1 < n { a[p + n] } else { outside };
                let right = if x + 1 < n { a[p + 1] } else { outside };
                a[p] = step(here, [prev[x], down, left, right]);
                left = here;
                prev[x] = here;
            }
        }
    }
}

pub struct Cell {
    pub n: usize,
    pub pad: usize,
    pub outline_pad: usize,
    pub level_pad: usize,
}

pub struct Planes {
    pub depth: Vec<f32>,
    pub level: Vec<f32>,
    pub outline: Vec<bool>,
}

impl Cell {
    fn crop<T: Copy>(&self, a: &[T]) -> Vec<T> {
        let start = self.pad - 1;
        let end = self.n - start;
        let mut out = Vec::with_capacity((end - start) * (end - start));
        for y in start..end {
            out.extend_from_slice(&a[y * self.n + start..y * self.n + end]);
        }
        out
    }

    pub fn finish(&self, depth: &[f32], levels: &[f32], outline: &[bool]) -> Option<Planes> {
        let mut mask = outline.to_vec();
        spread(
            &mut mask,
            self.n,
            self.outline_pad,
            false,
            |v, [a, b, c, d]| v | a | b | c | d,
        );
        // An outline can reach the cell even when the water itself does
        // not. Test before extending levels for shore lookups.
        let end = self.n - self.pad;
        if !(self.pad..end).any(|y| {
            let row = y * self.n + self.pad..y * self.n + end;
            mask[row.clone()].contains(&true) || levels[row].iter().any(|v| v.is_finite())
        }) {
            return None;
        }
        let outline = self.crop(&mask);
        drop(mask);
        let mut heights = levels.to_vec();
        spread(
            &mut heights,
            self.n,
            self.level_pad,
            f32::NAN,
            |v, adjacent| {
                if !v.is_nan() {
                    return v;
                }
                let mut fill = f32::NEG_INFINITY;
                for h in adjacent {
                    if h.is_finite() && h >= fill {
                        fill = h
                    }
                }
                if fill.is_finite() {
                    fill
                } else {
                    v
                }
            },
        );
        let level = self.crop(&heights);
        drop(heights);
        Some(Planes {
            depth: self.crop(depth),
            level,
            outline,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contact_uses_alternating_diagonals() {
        let g = Grid { rows: 10, cols: 12 };
        let mut a = vec![false; 120];
        let mut b = a.clone();
        a[0] = true;
        b[4 * 12 + 8] = true;
        assert!(g.touches(&a, &b, 8));
        b[4 * 12 + 8] = false;
        b[5 * 12 + 8] = true;
        assert!(!g.touches(&a, &b, 8));
        assert!(g.touches(&a, &b, 9));
        assert!(g.touches(&a, &a, 0));
    }

    #[test]
    fn core_does_not_cross_dry_gap_or_wrap_rows() {
        let g = Grid { rows: 2, cols: 5 };
        let mut outline = [true; 10];
        let mut water = outline;
        water[2] = false;
        g.remove_wide(&water, &[1, 1, 0, 1, 2, 1, 1, 1, 1, 1], &mut outline, 2);
        assert_eq!(
            outline,
            [true, true, true, false, false, true, true, true, false, false]
        );
    }

    #[test]
    fn sparse_smooth_clips_at_grid_edges() {
        let g = Grid { rows: 2, cols: 3 };
        let a = g.box_mean(&[1., 3., f64::NAN, 5., f64::NAN, 7.], 1);
        assert_eq!(a, [3., 4., 5., 3., 4., 5.]);
        assert!(g.box_mean(&[f64::NAN; 6], 2)[0].is_nan());
    }

    #[test]
    fn flatness_needs_an_interior_and_uses_linear_percentiles() {
        assert_eq!(p90(&mut [3., 1., 2., 0., 5., 4.]), 4.5);
        assert!(p90(&mut [0., 0., f64::NAN]).is_nan());
        let d = Dem {
            grid: Grid { rows: 3, cols: 3 },
            elevations: &[2.25; 9],
            step: 1,
            origin: (0, 0),
        };
        let mut m = [true; 9];
        assert_eq!(d.levels(&m, 3, 0.25, 1, 0.5, 1.).unwrap(), [2.; 9]);
        m[8] = false;
        assert!(d
            .levels(&m, 3, 0.25, 1, 0.5, 1.)
            .unwrap()
            .iter()
            .all(|x| x.is_nan()));
        assert!(d.dry(&[true; 10], 5, 0.).is_none());
    }

    #[test]
    fn shoreline_is_synchronous_and_never_fills_infinite_values() {
        let c = Cell {
            n: 7,
            pad: 1,
            outline_pad: 1,
            level_pad: 1,
        };
        let mut level = [f32::NAN; 49];
        let mut mask = [false; 49];
        level[24] = 2.;
        level[26] = 4.;
        level[31] = f32::INFINITY;
        mask[24] = true;
        let p = c.finish(&[0.; 49], &level, &mask).unwrap();
        assert_eq!(p.level[25], 4.);
        assert!(p.level[22].is_nan());
        assert!(p.level[31].is_infinite());
        assert_eq!(p.outline.iter().filter(|&&x| x).count(), 5);
        assert!(c.finish(&[0.; 49], &[f32::NAN; 49], &[false; 49]).is_none());
    }

    #[test]
    fn mosaic_precedes_bands_and_missing_depth_falls_back_to_slope() {
        let f = Floor {
            px: 1.,
            elevation: 0.,
            slope: 0.15,
            cap: 6.,
            shore_slope: 0.3,
            min: 1.,
            max: 80.,
        };
        let mut depth = [0.; 5];
        let mut height = [5.; 5];
        f.carve(
            &[true, true, true, true, false],
            &mut depth,
            &mut height,
            &[400; 5],
            Some(&[-4., -1., f32::NAN, -90., -4.]),
            Some(&[8., 10., f32::INFINITY, 1., 4.]),
        );
        assert_eq!(depth, [4., 10., 6., 80., 0.]);
        assert_eq!(height, [0., 0., 0., 0., 5.]);
    }
}
