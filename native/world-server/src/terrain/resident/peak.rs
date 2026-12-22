//! Maximum finite ground elevation in a 0.1° hourly forcing cell.
//! Only the two axes need projecting. Interpolate each crossing in
//! place and never materialize the 41 × 41 grid or its heights.
use super::{Error, PointPlan, Tiles, SIDE};

const N: usize = 41;
pub struct CellPeak(PointPlan);

fn axes(lat: f64, lon: f64) -> ([f64; N], [f64; N]) {
    // Match the operation order and exact endpoint of linspace.
    let offset = |i: usize| {
        if i == N - 1 {
            0.05
        } else {
            i as f64 * (0.1 / (N - 1) as f64) - 0.05
        }
    };
    (
        std::array::from_fn(|i| (lat + offset(i)).clamp(-89.9, 89.9)),
        std::array::from_fn(|i| ((lon + offset(i)) + 180.).rem_euclid(360.) - 180.),
    )
}

impl CellPeak {
    pub const ZOOM: u32 = 9;
    pub const MAX_TILES: usize = 6;

    pub fn new(lat: f64, lon: f64) -> Result<Self, Error> {
        if !(-90.0..=90.).contains(&lat) || !(-180.0..=180.).contains(&lon) {
            return Err(Error::InvalidGrid);
        }
        let (lat, lon) = axes(lat, lon);
        // Even at the highest supported latitude the full cell occupies
        // at most 2 columns × 3 rows. Neither this diagonal nor the full
        // grid crosses the sparse-group threshold. Both use the same first
        // longitude and local origin, including at the antimeridian.
        let plan = Tiles::new(Self::ZOOM)?.plan_points(&lat, &lon, || false)?;
        Ok(Self(plan))
    }

    /// Admit all corners, including off-diagonal tiles and zero weights.
    pub fn cells(&self) -> impl Iterator<Item = (i64, i64)> {
        let lo = &self.0.samples[0];
        let hi = &self.0.samples[N - 1];
        let index = |i: i64| i.div_euclid(SIDE as i64);
        let columns = index(lo.ix)..=index(hi.ix + 1);
        (index(hi.iy)..=index(lo.iy + 1)).flat_map(move |y| {
            columns
                .clone()
                .map(move |x| (x.rem_euclid(1 << Self::ZOOM), y))
        })
    }

    /// Missing tiles invalidate the whole estimate. Nonfinite pixels
    /// invalidate only the individual samples that touch them.
    pub fn maximum(&self, tiles: &Tiles<'_>) -> Result<Option<i64>, Error> {
        if tiles.zoom != Self::ZOOM {
            return Err(Error::InvalidGrid);
        }
        let mut current = None;
        let mut peak = f64::NEG_INFINITY;
        for y in &self.0.samples {
            for x in &self.0.samples {
                let z = tiles.height(&mut current, x.ix, y.iy, x.wx, y.wy)?;
                if z.is_finite() && z > peak {
                    peak = z;
                }
            }
        }
        Ok(peak.is_finite().then(|| peak.ceil() as i64))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;
    #[test]
    fn diagonal_projection_covers_every_crossing() {
        for (lat, lon) in [
            (0., 0.),
            (0.2, 0.3),
            (84.8, -180.),
            (-84.8, 180.),
            (48.1, -126.2),
        ] {
            let peak = CellPeak::new(lat, lon).unwrap();
            let (a, b) = axes(lat, lon);
            let la: Vec<_> = a
                .into_iter()
                .flat_map(|y| std::iter::repeat_n(y, N))
                .collect();
            let lo = b.repeat(N);
            let mut tiles = Tiles::new(CellPeak::ZOOM).unwrap();
            let full = tiles.plan_points(&la, &lo, || false).unwrap();
            let keys = peak.cells().collect::<BTreeSet<_>>();
            assert_eq!(keys, full.cells().collect());
            assert!(keys.len() <= CellPeak::MAX_TILES);
            let data: Vec<_> = (0..SIDE * SIDE).map(|i| (i % 1973) as f32 / 18.).collect();
            for (x, y) in keys {
                tiles.insert(x, y, &data).unwrap();
            }
            let expected = full
                .sample(&tiles, || false)
                .unwrap()
                .into_iter()
                .fold(f64::NEG_INFINITY, f64::max)
                .ceil() as i64;
            assert_eq!(peak.maximum(&tiles).unwrap(), Some(expected));
        }
    }

    #[test]
    fn missing_and_nonfinite_pixels_cannot_invent_a_height() {
        assert!(matches!(CellPeak::new(89., 0.), Err(Error::Polar)));
        let peak = CellPeak::new(0., 0.).unwrap();
        let nan = vec![f32::NAN; SIDE * SIDE];
        let ground = vec![-12.2; SIDE * SIDE];
        let mut tiles = Tiles::new(9).unwrap();
        assert!(peak.maximum(&tiles).is_err());
        for (x, y) in peak.cells() {
            tiles
                .insert(x, y, if x == 256 { &ground } else { &nan })
                .unwrap();
        }
        assert_eq!(peak.maximum(&tiles).unwrap(), Some(-12));
    }
}
