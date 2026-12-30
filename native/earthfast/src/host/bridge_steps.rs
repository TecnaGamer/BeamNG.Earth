//! Road tile index for the bridge-ahead lane. The caller owns cell
//! lifetime and decides when to publish a replacement snapshot.
use crate::geotiles::{tile_of, Frame};
use crate::py_hypot;
use std::collections::BTreeMap;

pub type Step = [f64; 4];
pub type Tiles = BTreeMap<(i64, i64), Vec<Step>>;

#[derive(Debug, PartialEq)]
pub enum Error {
    InvalidGrid,
    Nan,
    Infinite,
    TooLong,
}

fn count(dx: f64, dy: f64, spacing: f64) -> Result<usize, Error> {
    let n = (py_hypot(dx, dy) / spacing).ceil();
    if n.is_nan() {
        return Err(Error::Nan);
    }
    if !n.is_finite() {
        return Err(Error::Infinite);
    }
    if n >= (isize::MAX as usize / std::mem::size_of::<Step>()) as f64 {
        return Err(Error::TooLong);
    }
    Ok((n as usize).max(1))
}

/// Group by the tile under each midpoint. Ordered keys replace the sorted
/// set and per-tile masks. Each tile retains traversal order, even on a loop.
pub fn bridge_tiles(
    origin: [f64; 2],
    zoom: u32,
    spacing: f64,
    lines: &[Vec<[f64; 2]>],
) -> Result<Tiles, Error> {
    if zoom > 62 || !spacing.is_finite() || spacing <= 0. {
        return Err(Error::InvalidGrid);
    }
    let mut tiles = Tiles::new();
    let frame = Frame::new(origin[0], origin[1]);
    for line in lines {
        for pair in line.windows(2) {
            let [x, y] = pair[0];
            let dx = pair[1][0] - x;
            let dy = pair[1][1] - y;
            let n = count(dx, dy, spacing)?;
            // Match arange(n+1) / n and a + t * (b - a), including at
            // t=0 and t=1. Copying the endpoints changes the stored bits.
            let point = |i: usize| {
                let t = i as f64 / n as f64;
                [x + t * dx, y + t * dy]
            };
            let [mut x0, mut y0] = point(0);
            for i in 1..=n {
                let [x1, y1] = point(i);
                let (lat, lon) = frame.world_to_latlon((x0 + x1) * 0.5, (y0 + y1) * 0.5);
                tiles
                    .entry(tile_of(lat, lon, zoom))
                    .or_default()
                    .push([x0, y0, x1, y1]);
                (x0, y0) = (x1, y1);
            }
        }
    }
    Ok(tiles)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ceil_at_step_boundary() {
        assert_eq!(count(0., 0., 16.), Ok(1));
        assert_eq!(count(32., 0., 16.), Ok(2));
        assert_eq!(count(32_f64.next_up(), 0., 16.), Ok(3));
        assert_eq!(count(19.2, 25.6, 16.), Ok(2));
    }

    #[test]
    fn empty_and_singleton_have_no_edges() {
        let got = bridge_tiles([0., 0.], 17, 16., &[vec![], vec![[1., 2.]]]).unwrap();
        assert!(got.is_empty());
    }

    #[test]
    fn crossing_the_meridian_and_returning() {
        let lines = [vec![[-16., 50.], [16., 50.], [-16., 50.]]];
        let got = bridge_tiles([0., 0.], 17, 16., &lines).unwrap();
        assert_eq!(got.len(), 2);
        assert_eq!(
            got[&(65535, 65535)],
            vec![[-16., 50., 0., 50.], [0., 50., -16., 50.]]
        );
        assert_eq!(
            got[&(65536, 65535)],
            vec![[0., 50., 16., 50.], [16., 50., 0., 50.]]
        );
    }

    #[test]
    fn duplicates_and_zero_length_are_retained() {
        let lines = [vec![[0., 0.], [0., 0.], [0., 0.]]];
        let got = bridge_tiles([0., 0.], 17, 16., &lines).unwrap();
        assert_eq!(got[&(65536, 65536)], vec![[0.; 4]; 2]);
    }

    #[test]
    fn interpolation_does_not_snap_last_point() {
        let lines = [vec![[6.7, 9.5], [-0.02, -0.03]]];
        let got = bridge_tiles([0., 0.], 17, 16., &lines).unwrap();
        let step = got.values().next().unwrap()[0];
        assert_eq!(step[2].to_bits(), (6.7_f64 + (-0.02 - 6.7)).to_bits());
        assert_ne!(step[2], -0.02);
    }

    #[test]
    fn invalid_length_and_parameters() {
        assert_eq!(count(f64::NAN, 0., 16.), Err(Error::Nan));
        assert_eq!(count(0., f64::INFINITY, 16.), Err(Error::Infinite));
        assert_eq!(count(1e25, 0., 16.), Err(Error::TooLong));
        assert_eq!(bridge_tiles([0., 0.], 17, 0., &[]), Err(Error::InvalidGrid));
        assert_eq!(
            bridge_tiles([0., 0.], 63, 16., &[]),
            Err(Error::InvalidGrid)
        );
    }
}
