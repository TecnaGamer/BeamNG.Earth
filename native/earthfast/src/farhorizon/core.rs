//! Anchor horizon sampling. The plane grid holds each node's four corners,
//! edge midpoints and centre. A one-block margin covers the DEM pixels
//! between samples and the edge of every projected node.
pub type Key = (u32, i64, i64);

pub struct Plan {
    pub zoom: u32,
    pub nb: usize,
    pub side: usize,
    pub width: usize,
    pub height: usize,
    pub origin: (i64, i64),
    pub keys: Vec<Key>,
    points: Vec<(i64, i64)>,
    shift: u32,
}

pub fn merc_y(lat: f64, limit: f64, tan: fn(f64) -> f64, asinh: fn(f64) -> f64) -> f64 {
    0.5 - asinh(tan(lat.clamp(-limit, limit).to_radians())) / std::f64::consts::TAU
}

pub fn merc_x(lon: f64) -> f64 {
    lon / 360. + 0.5
}

pub struct Settings {
    pub zoom: u32,
    pub tile: u32,
    pub block: u32,
    pub max_tiles: i64,
}

impl Plan {
    pub fn new(
        lat: &[f64],
        lon: &[f64],
        side: usize,
        cfg: Settings,
        project_y: impl Fn(f64) -> f64,
    ) -> Option<Self> {
        let stride = side.checked_mul(2)?.checked_add(1)?;
        if stride.checked_mul(stride)? != lat.len() || lat.len() != lon.len() || cfg.zoom > 30 {
            return None;
        }
        let nb = i64::from(cfg.tile.checked_div(cfg.block)?);
        if nb == 0 {
            return None;
        }
        let world = 1_i64 << cfg.zoom;
        let width = world as f64 * f64::from(cfg.tile);
        let anchor = merc_x(lon[lat.len() / 2]) * width;
        let mut points = Vec::with_capacity(lat.len());
        let (mut left, mut right, mut top, mut bottom) = (i64::MAX, i64::MIN, i64::MAX, i64::MIN);
        for (&la, &ln) in lat.iter().zip(lon) {
            let x = merc_x(ln) * width;
            // Unwrap at the anchor before padding; only the download keys wrap.
            let x = x - width * ((x - anchor) / width).round_ties_even();
            let y = project_y(la) * width;
            let bx = (x / f64::from(cfg.block)).floor() as i64;
            let by = ((y / f64::from(cfg.block)).floor() as i64).clamp(0, world * nb - 1);
            left = left.min(bx);
            right = right.max(bx);
            top = top.min(by);
            bottom = bottom.max(by);
            points.push((bx, by));
        }

        // Halving the world width commutes with floor and the y clamp.
        // Work only on the four extrema when trying a coarser zoom.
        let mut zoom = cfg.zoom;
        loop {
            let world = 1_i64 << zoom;
            let x0 = left.checked_sub(1)?.div_euclid(nb);
            let x1 = right.checked_add(1)?.div_euclid(nb);
            let y0 = (top - 1).div_euclid(nb).max(0);
            let y1 = (bottom + 1).div_euclid(nb).min(world - 1);
            let cols = x1.checked_sub(x0)?.checked_add(1)?;
            let rows = y1 - y0 + 1;
            let count = cols.checked_mul(rows)?;
            if count <= cfg.max_tiles || zoom == 0 {
                let mut keys = Vec::new();
                keys.try_reserve_exact(usize::try_from(count).ok()?).ok()?;
                for y in y0..=y1 {
                    for x in x0..=x1 {
                        keys.push((zoom, x.rem_euclid(world), y));
                    }
                }
                return Some(Self {
                    zoom,
                    nb: nb as usize,
                    side,
                    width: usize::try_from(cols.checked_mul(nb)?).ok()?,
                    height: usize::try_from(rows.checked_mul(nb)?).ok()?,
                    origin: (x0.checked_mul(nb)?, y0 * nb),
                    keys,
                    points,
                    shift: cfg.zoom - zoom,
                });
            }
            left >>= 1;
            right >>= 1;
            top >>= 1;
            bottom >>= 1;
            zoom -= 1;
        }
    }

    pub fn mosaic(&self) -> Option<Vec<f64>> {
        let size = self.height.checked_mul(self.width)?;
        let mut m = Vec::new();
        m.try_reserve_exact(size).ok()?;
        m.resize(size, 0.);
        Some(m)
    }

    pub fn place(&self, m: &mut [f64], k: usize, samples: impl Iterator<Item = f64>) {
        let cols = self.width / self.nb;
        let start = (k / cols * self.width + k % cols) * self.nb;
        let mut samples = samples;
        for j in 0..self.nb {
            let pos = start + j * self.width;
            for (v, s) in m[pos..pos + self.nb].iter_mut().zip(samples.by_ref()) {
                *v = s;
            }
        }
    }

    pub fn maxima(&self, m: &[f64]) -> Vec<f64> {
        let mut base = Vec::with_capacity(self.side * self.side);
        let stride = self.side * 2 + 1;
        for j in 0..self.side {
            for i in 0..self.side {
                let (mut x0, mut y0, mut x1, mut y1) = (usize::MAX, usize::MAX, 0, 0);
                for dj in 0..3 {
                    let p = (2 * j + dj) * stride + 2 * i;
                    for &(x, y) in &self.points[p..p + 3] {
                        let x = ((x >> self.shift) - self.origin.0) as usize;
                        let y = ((y >> self.shift) - self.origin.1) as usize;
                        x0 = x0.min(x);
                        x1 = x1.max(x);
                        y0 = y0.min(y);
                        y1 = y1.max(y);
                    }
                }
                let start = x0.saturating_sub(1);
                let end = (x1 + 2).min(self.width);
                let mut high = f64::NEG_INFINITY;
                for row in y0.saturating_sub(1)..(y1 + 2).min(self.height) {
                    let off = row * self.width;
                    for &value in &m[off + start..off + end] {
                        high = maximum(high, value);
                    }
                }
                base.push(high);
            }
        }
        base
    }
}

// numpy maximum propagates NaNs and takes the last of equal heights.
fn maximum(a: f64, b: f64) -> f64 {
    if a > b || a.is_nan() {
        a
    } else {
        b
    }
}

pub fn coarser(data: &[f64], n: usize) -> Vec<f64> {
    let mut out = Vec::with_capacity(n * n / 4);
    for j in (0..n).step_by(2) {
        for i in (0..n).step_by(2) {
            let k = j * n + i;
            out.push(maximum(
                maximum(data[k], data[k + 1]),
                maximum(data[k + n], data[k + n + 1]),
            ));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn date_line_half_world_and_zoom_drop_preserve_wrap_order() {
        let lon = [179., -179., -178., 179., -179., -178., 179., -179., -178.];
        let p = Plan::new(
            &[0.; 9],
            &lon,
            1,
            Settings {
                zoom: 6,
                tile: 512,
                block: 8,
                max_tiles: 1,
            },
            |_| 0.5,
        )
        .unwrap();
        assert_eq!(p.zoom, 0);
        assert_eq!(p.keys, [(0, 0, 0), (0, 0, 0)]);
        assert_eq!(p.origin, (-64, 0));
        let mut m = p.mosaic().unwrap();
        p.place(&mut m, 0, std::iter::repeat(4.));
        p.place(&mut m, 1, std::iter::repeat(7.));
        assert_eq!(p.maxima(&m), [7.]);
    }
    #[test]
    fn polar_bounds_are_clipped_but_include_one_extra_block() {
        let p = Plan::new(
            &[88.; 9],
            &[45.; 9],
            1,
            Settings {
                zoom: 1,
                tile: 8,
                block: 1,
                max_tiles: 8,
            },
            |_| -0.01,
        )
        .unwrap();
        assert_eq!(p.keys, [(1, 1, 0)]);
        let mut m = p.mosaic().unwrap();
        p.place(&mut m, 0, (0..64).map(f64::from));
        assert_eq!(p.maxima(&m), [11.]);
    }
    #[test]
    fn pyramid_carries_highest_samples_and_holes() {
        let mut grid: Vec<_> = (0..16).map(f64::from).collect();
        grid[0] = f64::NAN;
        let upper = coarser(&grid, 4);
        assert!(upper[0].is_nan());
        assert_eq!(upper[1..], [7., 13., 15.]);
    }
}
