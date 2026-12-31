//! Per-tile far texture budgets and the highest ground under the viewing square.
//! Rows increase northward. The caller owns the immutable planes and result cache.

/// Read rows in logical order even for a transposed or reversed backing grid.
pub trait Grid<T> {
    fn rows(&self) -> usize;
    fn cols(&self) -> usize;
    fn at(&self, row: usize, col: usize) -> T;
    fn contiguous(&self) -> Option<&[T]> {
        None
    }
}

/// Contiguous native storage, with its row width.
impl<T: Copy> Grid<T> for (&[T], usize) {
    fn rows(&self) -> usize {
        self.0.len().checked_div(self.1).unwrap_or(0)
    }
    fn cols(&self) -> usize {
        self.1
    }
    fn contiguous(&self) -> Option<&[T]> {
        Some(self.0)
    }
    fn at(&self, j: usize, i: usize) -> T {
        self.0[j * self.1 + i]
    }
}

#[derive(Debug, PartialEq)]
pub enum RegionError {
    Nan,
    Infinite,
    Empty,
}

/// Prefer the first (finest) ring containing the whole square, edges included.
pub fn region_top<G: Grid<f32>>(
    rings: impl Iterator<Item = (G, f64, f64, f64)>,
    cx: f64,
    cy: f64,
    half: f64,
) -> Result<Option<f64>, RegionError> {
    for (a, x0, y0, cell) in rings {
        let index = |x: f64| {
            let v = x / cell;
            if v.is_nan() {
                Err(RegionError::Nan)
            } else if v.is_infinite() {
                Err(RegionError::Infinite)
            } else {
                Ok(v.floor())
            }
        };
        let i = index(cx - half - x0)?;
        let j = index(cy - half - y0)?;
        let x = index(cx + half - x0)?;
        let y = index(cy + half - y0)?;
        let n = a.rows() as f64;
        if i < 0. || j < 0. || x >= n || y >= n {
            continue;
        }
        // Negative slice ends count back from the end, as in the host.
        let end = |last: f64, len: usize| {
            let stop = last + 1.;
            if stop < 0. {
                (len as f64 + stop) as usize
            } else {
                (stop as usize).min(len)
            }
        };
        let (right, bottom) = (end(x, a.cols()), end(y, a.rows()));
        if i as usize >= right || j as usize >= bottom {
            return Err(RegionError::Empty);
        }
        let mut peak = f32::NEG_INFINITY;
        for row in j as usize..bottom {
            for col in i as usize..right {
                let z = a.at(row, col);
                if z.is_nan() {
                    return Ok(Some(f64::from(z)));
                }
                if z >= peak {
                    peak = z;
                }
            }
        }
        return Ok(Some(f64::from(peak)));
    }
    Ok(None)
}

/// Python's max / min of two floats (the first wins a tie; NaN never replaces an earlier value).
fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

fn pmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

fn floor_i(v: f64) -> i64 {
    v.floor() as i64
}

/// One ring's lowest ground and steepest slope rasters (farpvs.Rings: lo and slopes, n x n, row j north).
pub struct GroundRing<G> {
    pub lo: G,
    pub sl: G,
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
}

/// The rules of farpvs.Set.tex_px (the module's constants).
pub struct TexRules {
    pub min_level: i64,
    pub near_m: f64,
    pub slope_min_level: i64,
    pub slope_near_m: f64,
    pub oversample: f64,
    pub aniso: f64,
    pub r_occ: f64,
    pub slope_px_min: i64,
    pub tex_px: i64,
    pub slope_sizing: bool,
    pub quantile: f64,
}

/// Linear quantile of a nonempty, NaN-free window. Only the order
/// statistics on either side of the interpolation point are needed.
fn quantile(values: &mut [f32], q: f64) -> f64 {
    let pos = q.max(0.) * (values.len() - 1) as f64;
    let k = pos as usize;
    let t = pos - pos.floor();
    let (_, a, rest) = values.select_nth_unstable_by(k, |a, b| a.total_cmp(b));
    let b = rest.iter().copied().reduce(f32::min).unwrap_or(*a);
    let (a, b) = (f64::from(*a), f64::from(b));
    if t >= 0.5 {
        b - (b - a) * (1. - t)
    } else {
        a + (b - a) * t
    }
}

/// Finest ring containing the footprint plus its one-cell border. Reuse
/// scratch between tiles. The default max-slope rule needs no allocation.
fn tile_ground<G: Grid<f32>>(
    rings: &[GroundRing<G>],
    b: &[f64; 4],
    q: f64,
    scratch: &mut Vec<f32>,
) -> Option<(f64, f64)> {
    for r in rings {
        let (i, j) = (
            floor_i((b[0] - r.x0) / r.cell),
            floor_i((b[1] - r.y0) / r.cell),
        );
        let (x, y) = (
            floor_i((b[2] - r.x0) / r.cell),
            floor_i((b[3] - r.y0) / r.cell),
        );
        if i < 1
            || j < 1
            || x < i
            || y < j
            || x >= r.lo.cols() as i64 - 1
            || y >= r.lo.rows() as i64 - 1
        {
            continue;
        }
        let mut low = f32::INFINITY;
        let mut steep = f32::NEG_INFINITY;
        let cols = i as usize - 1..x as usize + 2;
        let rows = j as usize - 1..y as usize + 2;
        if q >= 1. {
            // Use contiguous row slices when available, including the normal
            // row-major DEM. Preserve NaNs separately for each plane.
            let extreme = |grid: &G, minimum: bool| {
                let mut value = if minimum {
                    f32::INFINITY
                } else {
                    f32::NEG_INFINITY
                };
                if let Some(data) = grid.contiguous() {
                    for row in rows.clone() {
                        let offset = row * grid.cols();
                        for &v in &data[offset + cols.start..offset + cols.end] {
                            if v.is_nan() {
                                return v;
                            }
                            value = if minimum { value.min(v) } else { value.max(v) };
                        }
                    }
                } else {
                    for row in rows.clone() {
                        for col in cols.clone() {
                            let v = grid.at(row, col);
                            if v.is_nan() {
                                return v;
                            }
                            value = if minimum { value.min(v) } else { value.max(v) };
                        }
                    }
                }
                value
            };
            return Some((
                f64::from(extreme(&r.lo, true)),
                f64::from(extreme(&r.sl, false)),
            ));
        }
        scratch.clear();
        for row in rows {
            for col in cols.clone() {
                let z = r.lo.at(row, col);
                let slope = r.sl.at(row, col);
                if z.is_nan() || z < low {
                    low = z;
                }
                if slope.is_nan() {
                    steep = slope;
                } else {
                    scratch.push(slope);
                }
            }
        }
        let slope = if steep.is_nan() {
            f64::from(steep)
        } else {
            quantile(scratch, q)
        };
        return Some((f64::from(low), slope));
    }
    None
}

pub type Table<S> = (S, f64, f64, f64, i64);
/// The set (farpvs.Set): its square, the rings' reach, the highest the eye can be in the square (None: no ground
/// under it), the screen's pixels per radian, and whether no viewpoint fell in the rings.
pub struct SetArgs {
    pub cx: f64,
    pub cy: f64,
    pub half: f64,
    pub reach: f64,
    pub eye_top: Option<f64>,
    pub ppr: f64,
    pub empty: bool,
}

/// Set._hidden: no visible block over the footprint (grown by one block) in any ring's summed-area table.
fn hidden<S: Grid<i32>>(
    sats: &[Table<S>],
    st: &SetArgs,
    rules: &TexRules,
    b: &[f64; 4],
    level: i64,
) -> bool {
    if level < rules.min_level || st.empty {
        return false;
    }
    let (x0, y0, x1, y1) = (b[0], b[1], b[2], b[3]);
    let r = st.half + rules.near_m;
    if x0 < st.cx + r && x1 > st.cx - r && y0 < st.cy + r && y1 > st.cy - r {
        return false;
    }
    if x0 < -st.reach || y0 < -st.reach || x1 > st.reach || y1 > st.reach {
        return false;
    }
    for (sat, rx0, ry0, bs, n) in sats {
        let i0 = 0.max(floor_i((x0 - rx0) / bs) - 1);
        let j0 = 0.max(floor_i((y0 - ry0) / bs) - 1);
        let i1 = (*n).min(floor_i((x1 - rx0) / bs) + 2);
        let j1 = (*n).min(floor_i((y1 - ry0) / bs) + 2);
        if i0 >= i1 || j0 >= j1 {
            continue;
        }
        let (i0, j0, i1, j1) = (i0 as usize, j0 as usize, i1 as usize, j1 as usize);
        let v = sat.at(j1, i1) as i64 - sat.at(j0, i1) as i64 - sat.at(j1, i0) as i64
            + sat.at(j0, i0) as i64;
        if v > 0 {
            return false;
        }
    }
    true
}

/// Set._screen_px: the texture px the screen resolves of a tile from the square (full at most, up to top where it
/// resolves more).
#[allow(clippy::too_many_arguments)]
fn screen_px<G: Grid<f32>>(
    rings: &[GroundRing<G>],
    st: &SetArgs,
    rules: &TexRules,
    b: &[f64; 4],
    level: i64,
    size: f64,
    full: i64,
    top: i64,
    scratch: &mut Vec<f32>,
) -> i64 {
    let top = if top != 0 { top } else { full };
    let Some(eye_top) = st.eye_top else {
        return full;
    };
    let dx = pmax(
        pmax(b[0] - (st.cx + st.half), (st.cx - st.half) - b[2]),
        0.0,
    );
    let dy = pmax(
        pmax(b[1] - (st.cy + st.half), (st.cy - st.half) - b[3]),
        0.0,
    );
    let d = libm::hypot(dx, dy);
    let near = level < rules.slope_min_level || d < rules.slope_near_m;
    if near && top <= full {
        return full;
    }
    let need = if near {
        d / (st.ppr * rules.oversample)
    } else {
        let Some((zmin, slope)) = tile_ground(rings, b, rules.quantile, scratch) else {
            return full;
        };
        let sin_a = pmin(
            1.0,
            pmax(0.0, (eye_top - zmin) / d) + d / (2.0 * rules.r_occ) + slope,
        );
        d / (st.ppr * rules.oversample) * pmax(1.0, 1.0 / (rules.aniso * pmax(sin_a, 1e-6)))
    };
    let mut px = full;
    while px > 0 && px <= top / 2 && size / px as f64 > need {
        px *= 2;
    }
    while !near && px > rules.slope_px_min && size / (px.div_euclid(2)) as f64 <= need {
        px = px.div_euclid(2);
    }
    px
}

/// Rows carry [west, south, east, north, level, size, full, top].
pub fn sizes<G: Grid<f32>, S: Grid<i32>>(
    sv: &[Table<S>],
    rv: &[GroundRing<G>],
    st: &SetArgs,
    rules: &TexRules,
    rows: impl ExactSizeIterator<Item = [f64; 8]>,
) -> (Vec<i64>, Vec<bool>) {
    let mut scratch = Vec::new();
    let mut px = Vec::with_capacity(rows.len());
    let mut hid = Vec::with_capacity(rows.len());
    for r in rows {
        let b = [r[0], r[1], r[2], r[3]];
        let (level, size, full, top) = (r[4] as i64, r[5], r[6] as i64, r[7] as i64);
        let h = hidden(sv, st, rules, &b, level);
        let mut p = if rules.slope_sizing {
            screen_px(rv, st, rules, &b, level, size, full, top, &mut scratch)
        } else {
            full
        };
        if h {
            p = p.min(rules.tex_px);
        }
        px.push(p);
        hid.push(h);
    }
    (px, hid)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn first_square_and_inclusive_edges() {
        let hi = [1., 9., 2., 4.];
        let g = (&hi[..], 2);
        let rings = [(g, 0., 0., 1.), (g, 0., 0., 2.)];
        assert_eq!(region_top(rings.into_iter(), 1., 1., 0.), Ok(Some(4.)));
        assert_eq!(region_top(rings.into_iter(), 1., 1., 1.), Ok(Some(9.)));
        assert_eq!(region_top(rings.into_iter(), 2., 2., 2.), Ok(None));
        assert_eq!(
            region_top(rings.into_iter(), f64::NAN, 0., 0.),
            Err(RegionError::Nan)
        );
        assert_eq!(
            region_top(rings.into_iter(), 1., 1., -0.9),
            Err(RegionError::Empty)
        );
    }
    #[test]
    fn slope_order_statistics_match_linear_interpolation() {
        for q in [0., 0.125, 0.25, 0.55, 0.9, 0.999] {
            let mut v = [3., 1., 1., 7., 2.];
            let mut sorted = v;
            sorted.sort_by(f32::total_cmp);
            let x = q * 4.0_f64;
            let k = x as usize;
            let t = x - k as f64;
            let (a, b) = (sorted[k] as f64, sorted[k + 1] as f64);
            let expected = if t >= 0.5 {
                b - (b - a) * (1. - t)
            } else {
                a + (b - a) * t
            };
            assert_eq!(quantile(&mut v, q), expected);
        }
    }
    #[test]
    fn slopes_include_the_border_and_propagate_nan() {
        let mut a = [1.; 25];
        a[6] = -2.;
        let mut b = [1.; 25];
        b[18] = 6.;
        b[0] = f32::NAN;
        let ring = GroundRing {
            lo: (&a[..], 5),
            sl: (&b[..], 5),
            x0: 0.,
            y0: 0.,
            cell: 1.,
        };
        let rings = [ring];
        let mut tmp = Vec::new();
        let point = [2., 2., 2., 2.];
        assert_eq!(tile_ground(&rings, &point, 1., &mut tmp), Some((-2., 6.)));
        assert_eq!(tmp.capacity(), 0);
        assert_eq!(tile_ground(&rings, &point, 0.5, &mut tmp), Some((-2., 1.)));
        for q in [1., 0.9] {
            assert!(tile_ground(&rings, &[1., 1., 2., 2.], q, &mut tmp)
                .unwrap()
                .1
                .is_nan());
        }
    }
}
