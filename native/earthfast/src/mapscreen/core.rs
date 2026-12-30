//! Screen detail cap for the 3D map and high flight, after visibility votes.
//! Tile bounds and the eye are in the same local coordinate system.
pub type Bounds = (f64, f64, f64, f64);

pub struct Screen {
    pub aspect: f64,
    pub height: f64,
    pub oversample: f64,
    pub minimum: i64,
    pub offscreen: i64,
}

#[derive(Debug, PartialEq)]
pub enum Error {
    ZeroDivision,
    InfiniteExponent,
}

pub struct View {
    pub eye: (f64, f64, f64),
    pub forward: (f64, f64, f64),
    pub ground: f64,
    pub fov_degrees: f64,
}

impl View {
    /// Use the same compensated hypot as the other camera kernels. Keep
    /// the dot product unnormalised until division to preserve cone ties.
    pub fn widths(
        &self,
        screen: &Screen,
        tiles: &[(Bounds, i64)],
        hypot: fn(f64, f64) -> f64,
    ) -> Result<Vec<i64>, Error> {
        let (x, y, z) = self.eye;
        let (fx, fy, fz) = self.forward;
        let norm = (fx * fx + fy * fy + fz * fz).sqrt();
        let norm = if norm == 0. { 1. } else { norm };
        let tv = libm::tan(self.fov_degrees.to_radians() / 2.);
        let half = libm::atan(hypot(tv, tv * screen.aspect));
        let mut out = Vec::with_capacity(tiles.len());
        for &((x0, y0, x1, y1), px) in tiles {
            let edge = x1 - x0;
            let edge = if y1 - y0 > edge { y1 - y0 } else { edge };
            let dx = (x0 + x1) / 2. - x;
            let dy = (y0 + y1) / 2. - y;
            let dz = self.ground - z;
            let distance = (dx * dx + dy * dy + dz * dz).sqrt();
            if distance < edge {
                out.push(px);
                continue;
            }
            if distance == 0. || distance * norm == 0. {
                return Err(Error::ZeroDivision);
            }
            let slack = libm::asin((edge * 0.7071 / distance).min(1.));
            let dot = (dx * fx + dy * fy + dz * fz) / (distance * norm);
            // As in min(1, NaN), an indeterminate dot takes the upper bound.
            let angle = libm::acos(dot.min(1.).max(-1.));
            if angle - slack > half {
                out.push(px.min(screen.offscreen));
                continue;
            }
            // Only a visible tile uses the projection denominator.
            if tv == 0. {
                return Err(Error::ZeroDivision);
            }
            let pixels = edge * (screen.height / (2. * tv)) / distance;
            let exponent = libm::log2((pixels * screen.oversample).max(1.)).ceil();
            if exponent.is_infinite() {
                return Err(Error::InfiniteExponent);
            }
            // Larger integer powers are above every representable input cap.
            let want = if exponent >= 63. {
                i64::MAX
            } else {
                1_i64 << exponent as u32
            };
            out.push(px.min(want).max(screen.minimum));
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const SCREEN: Screen = Screen {
        aspect: 16. / 9.,
        height: 1440.,
        oversample: 1.5,
        minimum: 128,
        offscreen: 128,
    };
    const VIEW: View = View {
        eye: (0., 0., 0.),
        forward: (5., 0., 0.),
        ground: 0.,
        fov_degrees: 60.,
    };
    fn tile(x: f64, cap: i64) -> (Bounds, i64) {
        ((x - 0.5, -0.5, x + 0.5, 0.5), cap)
    }
    #[test]
    fn projection_and_order() {
        let rows = [
            tile(0., 2048),
            tile(-4., 64),
            tile(4., 2048),
            tile(12., 2048),
            tile(100., 64),
            tile(4., 300),
        ];
        assert_eq!(
            VIEW.widths(&SCREEN, &rows, libm::hypot).unwrap(),
            [2048, 64, 512, 256, 128, 300]
        );
    }
    #[test]
    fn strict_near_boundary() {
        let rows = [tile(-0.999, 512), tile(-1., 512), tile(-1.001, 512)];
        assert_eq!(
            VIEW.widths(&SCREEN, &rows, libm::hypot).unwrap(),
            [512, 128, 128]
        );
    }
    #[test]
    fn slack_at_cone_edge() {
        let rows = [((1., 2., 2., 3.), 1024), ((1., 6., 2., 7.), 1024)];
        assert_eq!(
            VIEW.widths(&SCREEN, &rows, libm::hypot).unwrap(),
            [1024, 128]
        );
    }
    #[test]
    fn lazy_projection_errors() {
        let v = View {
            fov_degrees: 0.,
            ..VIEW
        };
        assert_eq!(
            v.widths(&SCREEN, &[tile(-2., 512)], libm::hypot).unwrap(),
            [128]
        );
        assert_eq!(
            v.widths(&SCREEN, &[tile(2., 512)], libm::hypot),
            Err(Error::ZeroDivision)
        );
        let tiny = View {
            fov_degrees: 1e-310,
            ..VIEW
        };
        assert_eq!(
            tiny.widths(&SCREEN, &[tile(2., 512)], libm::hypot),
            Err(Error::InfiniteExponent)
        );
    }
}
