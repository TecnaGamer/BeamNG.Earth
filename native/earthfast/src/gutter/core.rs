//! A wrapped terrain texture needs imagery beyond the footprint on all sides.
//! Use the same border for sampling, mesh UV0 and provisional DDS playback.
pub fn border(px: i64) -> i64 {
    (px / 32).clamp(1, 8)
}

#[derive(Clone, Copy)]
pub struct Footprint {
    edge: f64,
    margin: f64,
    inner: f64,
}

impl Footprint {
    pub fn new(px: i64) -> Self {
        let edge = px as f64;
        let margin = border(px) as f64;
        Self {
            edge,
            margin,
            inner: edge - 2.0 * margin,
        }
    }

    pub fn square(self, x: f64, y: f64, size: f64) -> Option<(f64, f64, f64)> {
        if self.inner == 0.0 {
            return None;
        }
        let step = size / self.inner;
        let pad = self.margin * step;
        Some((x - pad, y - pad, self.edge * step))
    }

    #[inline]
    pub fn texel(self, u: f64) -> f64 {
        self.margin + u * self.inner
    }

    // Keep the division last. Pre-scaling both terms can change encoded mesh bytes.
    #[inline]
    pub fn uv(self, u: f64) -> f64 {
        self.texel(u) / self.edge
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn border_steps_and_caps() {
        for px in 0..=4096 {
            let expected = match px {
                0..=63 => 1,
                256.. => 8,
                _ => px / 32,
            };
            assert_eq!(border(px), expected);
        }
    }

    #[test]
    fn square_matches_texel_centres() {
        let f = Footprint::new(64);
        assert_eq!(f.square(-30., 60., 60.), Some((-32., 58., 64.)));
        assert_eq!(f.uv(0.), 2. / 64.);
        assert_eq!(f.uv(1.), 62. / 64.);
        assert_eq!(f.uv(0.5), 0.5);
        assert!(Footprint::new(2).square(0., 0., 1.).is_none());
    }

    #[test]
    fn uv_is_unclipped_and_rounded_in_order() {
        let f = Footprint::new(255);
        assert_eq!(
            f.uv(0.3).to_bits(),
            ((7.0_f64 + 0.3 * 241.) / 255.).to_bits()
        );
        assert!(f.uv(-1.) < 0.);
        assert!(f.uv(2.) > 1.);
    }
}
