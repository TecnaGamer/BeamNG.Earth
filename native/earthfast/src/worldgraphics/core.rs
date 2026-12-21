//! Per-connection display choices and the distances used by the map.
#[derive(Debug, PartialEq)]
pub(super) struct Settings {
    pub scales: [f64; 3],
    pub pixels: Option<f64>,
    // None leaves the current value alone, Some(None) resets to the horizon.
    pub view: Option<Option<f64>>,
}

pub(super) fn resolve(
    current: [f64; 3],
    values: [Option<f64>; 5],
    (low, high): (f64, f64),
    max_pixels: f64,
    min_view: f64,
) -> Settings {
    let values = values.map(|x| x.filter(|v| v.is_finite()));
    Settings {
        scales: std::array::from_fn(|i| values[i].map_or(current[i], |v| v.max(low).min(high))),
        pixels: values[3].map(|v| v.max(0.).min(max_pixels)),
        view: values[4].map(|v| (v > 0.).then(|| v.max(min_view))),
    }
}

pub(super) fn reach(scale: f64, distance: f64, eye: Option<f64>, ratio: f64, cap: f64) -> f64 {
    let base = distance * scale;
    eye.map_or(base, |e| base.max((e * ratio).min(cap)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn clamped_and_omitted() {
        let s = resolve(
            [1., 2., 3.],
            [Some(0.), None, Some(f64::NAN), Some(9.), Some(1.)],
            (0.5, 3.),
            8.,
            1000.,
        );
        assert_eq!(s.scales, [0.5, 2., 3.]);
        assert_eq!(s.pixels, Some(8.));
        assert_eq!(s.view, Some(Some(1000.)));
        let mut args = [None; 5];
        assert_eq!(resolve(s.scales, args, (0.5, 3.), 8., 1000.).view, None);
        args[4] = Some(0.);
        assert_eq!(
            resolve(s.scales, args, (0.5, 3.), 8., 1000.).view,
            Some(None)
        );
    }
    #[test]
    fn cap_never_shortens_current_reach() {
        assert_eq!(reach(3., 2500., Some(9000.), 1., 6000.), 7500.);
        assert_eq!(reach(1., 2500., Some(9000.), 1., 6000.), 6000.);
    }
}
