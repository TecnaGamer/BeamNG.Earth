//! Web Mercator photo resolution. Unlike terrain heights, imagery has
//! 256-pixel tiles and chooses the nearest zoom in log space.
const TILE: f64 = 256.;
const MAX_LAT: f64 = 85.0511287798;
const CIRCUMFERENCE: f64 = 40075016.686;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Zero,
    Invalid,
    Infinite,
    Exponent,
    Pixels,
}

pub fn scale(lat: f64) -> f64 {
    let angle = if lat.abs() > MAX_LAT {
        MAX_LAT
    } else {
        lat.abs()
    };
    CIRCUMFERENCE * libm::cos(angle.to_radians())
}

pub fn ground(scale: f64, zoom: i32) -> Result<f64, Error> {
    // The reference evaluates 2**z before multiplying by the tile width.
    if zoom < -1074 {
        return Err(Error::Zero);
    }
    if zoom > 1015 {
        return Err(Error::Exponent);
    }
    Ok(scale / (TILE * libm::scalbn(1., zoom)))
}

pub fn zoom(scale: f64, texel: f64, limit: i32) -> Result<i32, Error> {
    if texel == 0. {
        return Err(Error::Zero);
    }
    // The latitude clamp keeps cos above 1e-6 over the whole domain.
    let z = libm::log2(scale / (TILE * texel));
    if z.is_nan() {
        return Err(Error::Invalid);
    }
    if !z.is_finite() {
        return Err(Error::Infinite);
    }
    Ok((z.round_ties_even() as i32).max(0).min(limit))
}

/// Hold the projected circumference across the caller's source lookup.
/// The requested reach bounds which sources need a coverage probe.
pub fn request(lat: f64, size: f64, ceiling: i64) -> Result<(i32, f64), Error> {
    if ceiling == 0 {
        return Err(Error::Zero);
    }
    let projected = scale(lat);
    let reach = zoom(projected, size / ceiling as f64, 19)?;
    Ok((reach, projected))
}

/// Only double when the finer texture still has source detail to show.
/// The output texel must span at least 90% of a source texel.
pub fn pixels(
    projected: f64,
    source: i32,
    size: f64,
    full: i64,
    ceiling: i64,
) -> Result<i64, Error> {
    if full <= 0 {
        return Err(Error::Pixels);
    }
    let threshold = ground(projected, source)? * 0.9;
    let mut px = full;
    while px <= ceiling / 2 && size / ((px * 2) as f64) >= threshold {
        px *= 2;
    }
    Ok(px)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn nearest_zoom_and_clamps() {
        let p = scale(0.);
        assert_eq!(p, CIRCUMFERENCE);
        assert_eq!(scale(-90.), scale(MAX_LAT));
        for z in 0..=22 {
            let t = ground(p, z).unwrap();
            assert_eq!(zoom(p, t, 19), Ok(z.min(19)));
            assert_eq!(zoom(p, t * 1.3, 22), Ok(z));
            assert_eq!(zoom(p, t * 1.5, 22), Ok((z - 1).max(0)));
        }
    }
    #[test]
    fn request_and_source_are_independent() {
        let (reach, p) = request(46., 4096., 2048).unwrap();
        assert_eq!(reach, 16);
        assert_eq!(pixels(p, 13, 4096., 256, 2048), Ok(256));
        assert_eq!(pixels(p, 17, 4096., 256, 2048), Ok(2048));
        assert_eq!(pixels(p, 17, 4096., 256, 1500), Ok(1024));
    }
    #[test]
    fn exact_edge_and_oversized_inputs() {
        let p = scale(42.);
        let edge = ground(p, 16).unwrap() * 0.9 * 512.;
        assert_eq!(pixels(p, 16, edge, 256, 512), Ok(512));
        assert_eq!(
            pixels(p, 16, f64::from_bits(edge.to_bits() - 1), 256, 512),
            Ok(256)
        );
        assert_eq!(pixels(p, 16, edge, i64::MAX, i64::MAX), Ok(i64::MAX));
        assert_eq!(pixels(p, 16, edge, 0, 512), Err(Error::Pixels));
    }
    #[test]
    fn bad_zoom_inputs() {
        assert_eq!(request(5., 512., 0), Err(Error::Zero));
        assert_eq!(request(f64::NAN, 512., 512), Err(Error::Invalid));
        assert_eq!(zoom(scale(4.), -1., 19), Err(Error::Invalid));
        assert_eq!(zoom(scale(4.), f64::INFINITY, 19), Err(Error::Infinite));
        assert_eq!(ground(scale(4.), 1016), Err(Error::Exponent));
        assert_eq!(ground(scale(4.), -1075), Err(Error::Zero));
    }
}
