//! Far visibility policy for each pose. All inputs come from one camera and its current field.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CameraError {
    Nan,
    Infinite,
    Overflow,
}

fn finite(x: f64) -> Result<f64, CameraError> {
    if x.is_nan() {
        Err(CameraError::Nan)
    } else if x.is_infinite() {
        Err(CameraError::Infinite)
    } else {
        Ok(x)
    }
}

pub struct LookAhead {
    pub min_half: f64,
    pub max_half: f64,
    pub seconds: f64,
    pub margin: f64,
    pub step: f64,
}

impl LookAhead {
    /// Centre at most halfway to the edge where a new visibility set is needed.
    /// Pass the compensated norm of (vx, vy) for speed to preserve grid boundary ties.
    pub fn region(
        &self,
        x: f64,
        y: f64,
        vx: f64,
        vy: f64,
        speed: f64,
    ) -> Result<(f64, f64, f64), CameraError> {
        let distance = speed * self.seconds;
        let half = self.min_half.max(distance).min(self.max_half);
        let lead = if speed > 0.5 {
            ((half - self.margin) / 2.).min(distance / 2.) / speed
        } else {
            0.
        };
        let snap = |v: f64| {
            let n = finite(v / self.step)?.round_ties_even();
            // Conversion to a Python integer discards a negative zero.
            Ok(if n == 0. { 0. } else { n * self.step })
        };
        Ok((
            snap(x + vx * lead)?,
            snap(y + vy * lead)?,
            finite(half / self.step)?.ceil() * self.step,
        ))
    }
}

/// A previous class belongs only to a set for the same anchor. Retain it when a
/// small camera movement would cross back down over a threshold.
pub fn eye_class(
    clear: f64,
    classes: &[f64],
    margin: f64,
    previous: Option<usize>,
) -> Option<usize> {
    let k = classes.iter().position(|&eye| clear <= eye - margin)?;
    Some(match previous {
        Some(old) if old > k && clear > classes[k] / 2. => old,
        _ => k,
    })
}

/// Pixels per radian rounded upward to a half power of two. Keep the
/// deterministic tan and log2 and apply the minimum before rounding.
pub fn pixels_per_radian(height: f64, fov: f64, minimum: f64) -> Result<f64, CameraError> {
    let value = if height > 0. && fov > 1. && fov < 170. {
        height / (2. * libm::tan(fov.to_radians() / 2.))
    } else {
        0.
    };
    let half_steps = finite(libm::log2(value.max(minimum)) * 2.)?.ceil() as i32;
    let mantissa = if half_steps % 2 == 0 {
        1.
    } else {
        std::f64::consts::SQRT_2
    };
    let result = libm::scalbn(mantissa, half_steps.div_euclid(2));
    if result.is_infinite() {
        Err(CameraError::Overflow)
    } else {
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn grid_ties_and_speed_limits() {
        let rule = LookAhead {
            min_half: 1500.,
            max_half: 5000.,
            seconds: 20.,
            margin: 500.,
            step: 500.,
        };
        let still = rule.region(-250., 750., 0.5, 0., 0.5).unwrap();
        assert_eq!(still.0.to_bits(), 0);
        assert_eq!(still.1, 1000.);
        assert_eq!(
            rule.region(0., 0., 120., -160., 200.).unwrap(),
            (1000., -1500., 4000.)
        );
        assert_eq!(
            rule.region(0., 0., 500., 0., 500.).unwrap(),
            (2000., 0., 5000.)
        );
        assert_eq!(rule.region(f64::NAN, 0., 0., 0., 0.), Err(CameraError::Nan));
    }

    #[test]
    fn drop_only_well_below_class() {
        let choose = |h, old| eye_class(h, &[8., 30., 120., 280.], 2., old);
        assert_eq!(choose(4., Some(3)), Some(0));
        assert_eq!(choose(4.01, Some(3)), Some(3));
        assert_eq!(choose(6., None), Some(0));
        assert_eq!(choose(6.01, Some(0)), Some(1));
        assert_eq!(choose(278.01, Some(3)), None);
    }

    #[test]
    fn half_power_zoom_and_open_fov_limits() {
        let bucket = |fov| pixels_per_radian(1440., fov, 935.).unwrap();
        assert_eq!(bucket(1.), 1024.);
        assert_eq!(bucket(170.), 1024.);
        assert_eq!(bucket(60.), 1024. * std::f64::consts::SQRT_2);
        assert_eq!(
            pixels_per_radian(f64::INFINITY, 60., 935.),
            Err(CameraError::Infinite)
        );
    }
}
