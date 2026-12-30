//! The same ground distance spans more longitude at higher latitudes.
//! Offset the center using the player's latitude, then expand the window
//! using the latitude at the new center. The map grid handles wrapping.
const METERS_PER_DEGREE: f64 = 111_320.0;

fn degrees_east(meters: f64, lat: f64) -> f64 {
    let cos = libm::cos(lat.to_radians());
    // Do not turn a NaN latitude into a usable width.
    meters / (METERS_PER_DEGREE * if cos < 0.01 { 0.01 } else { cos })
}

pub(super) fn window(lat: f64, lon: f64, east: f64, north: f64, radius: f64) -> [f64; 4] {
    let y = lat + north / METERS_PER_DEGREE;
    let x = lon + degrees_east(east, lat);
    let dy = radius / METERS_PER_DEGREE;
    let dx = degrees_east(radius, y);
    [y - dy, x - dx, y + dy, x + dx]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn moving_player() {
        let bounds = window(40.75, -73.98, 20., 60., 900.);
        assert_eq!(
            bounds.map(f64::to_bits),
            [
                0x40445f08bd201a7e,
                0xc0527f63498e3fef,
                0x4044611a95922ade,
                0xc0527e0594dce363
            ]
        );
    }

    #[test]
    fn west_edge_stays_unwrapped() {
        let bounds = window(-85., -179.999, -20., 1000., 900.);
        assert_eq!(
            bounds.map(f64::to_bits),
            [
                0xc0553ff14835b86f,
                0xc06682ff3f5a551a,
                0xc0553ee85bfcb03f,
                0xc0667d122473afb0
            ]
        );
    }

    #[test]
    fn invalid_latitude_propagates() {
        assert!(window(f64::NAN, 2., 0., 0., 1.)
            .into_iter()
            .all(f64::is_nan));
    }
}
