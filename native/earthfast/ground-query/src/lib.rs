//! Terrain height requests outside the loaded block. No network, file,
//! interpreter or game dependencies. One ordered batch per DEM zoom.
mod norm;
pub use norm::py_hypot;

pub const MAX_POINTS: usize = 512;
const MAX_COORD: f64 = 2.0e7;
const MAX_ZOOM: u32 = 15;

pub fn validate(length: Option<usize>) -> Result<(), &'static str> {
    match length {
        None => Err("bad request"),
        Some(n) if n > 2 * MAX_POINTS || n % 2 != 0 => Err("bad points"),
        _ => Ok(()),
    }
}

#[derive(Debug)]
pub enum Error<E> {
    Count,
    Provider(E),
}

/// Store the output slot before compacting away bad coordinates. Missing
/// values remain None, encoded as false on the wire to preserve Lua indexes.
#[derive(Clone, Copy)]
pub struct Point {
    pub lat: f64,
    pub lon: f64,
    slot: usize,
}

fn level(lat: f64, x: f64, y: f64, cap: u32) -> usize {
    let pixel = 16.0_f64.max(py_hypot(x, y) / 48.);
    let c = 40075016.686 * libm::cos(lat.abs().min(85.0511287798).to_radians()).max(1e-6);
    let zoom = libm::log2(c / (512. * pixel)).ceil();
    (zoom as u32).min(cap).min(MAX_ZOOM) as usize
}

/// The game receives round(float(up), 2). A product at an apparent
/// half-cent can hide which side the original binary value was on.
fn cents(value: f64) -> f64 {
    let scaled = value * 100.;
    if scaled.abs() < (1_u64 << 52) as f64 && scaled.fract().abs() != 0.5 {
        scaled.round_ties_even() / 100.
    } else {
        format!("{value:.2}").parse().unwrap_or(value)
    }
}

pub fn heights<E>(
    coords: &[(f64, f64)],
    cap: u32,
    project: impl Fn(f64, f64) -> (f64, f64),
    mut sample: impl FnMut(u32, &[Point]) -> Result<Vec<f64>, E>,
    up: impl Fn(f64, f64, f64) -> f64,
) -> Result<Vec<Option<f64>>, Error<E>> {
    if coords.len() > MAX_POINTS {
        return Err(Error::Count);
    }
    let mut out = vec![None; coords.len()];
    let mut groups: [Vec<Point>; MAX_ZOOM as usize + 1] = std::array::from_fn(|_| Vec::new());
    for (slot, &(x, y)) in coords.iter().enumerate() {
        if x.abs() < MAX_COORD && y.abs() < MAX_COORD {
            let (lat, lon) = project(x, y);
            groups[level(lat, x, y, cap)].push(Point { lat, lon, slot });
        }
    }
    for (zoom, points) in groups.iter().enumerate() {
        if points.is_empty() {
            continue;
        }
        let values = sample(zoom as u32, points).map_err(Error::Provider)?;
        if values.len() != points.len() && values.len() != 1 {
            return Err(Error::Count);
        }
        for (i, p) in points.iter().enumerate() {
            let h = values[if values.len() == 1 { 0 } else { i }];
            if h.is_finite() {
                out[p.slot] = Some(cents(up(p.lat, p.lon, h)));
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserve_order_and_false_slots() {
        let input = [
            (0., 0.),
            (f64::NAN, 4.),
            (16000., 20.),
            (1., 1.),
            (MAX_COORD, 0.),
        ];
        let mut calls = vec![];
        let got = heights(
            &input,
            15,
            |_, _| (0., 0.),
            |zoom, batch| {
                calls.push((zoom, batch.len()));
                Ok::<_, ()>(if batch.len() == 2 {
                    vec![1.045, f64::INFINITY]
                } else {
                    vec![0.375]
                })
            },
            |_, _, v| v,
        )
        .unwrap();
        assert_eq!(calls, [(8, 1), (13, 2)]);
        assert_eq!(got, [Some(1.04), None, Some(0.38), None, None]);
    }

    #[test]
    fn request_limits_and_no_samples() {
        assert_eq!(validate(None), Err("bad request"));
        assert_eq!(validate(Some(1024)), Ok(()));
        for n in [1, 1025, 1026] {
            assert_eq!(validate(Some(n)), Err("bad points"));
        }
        let got = heights::<()>(
            &[(0., f64::INFINITY); 512],
            1,
            |_, _| unreachable!(),
            |_, _| unreachable!(),
            |_, _, _| unreachable!(),
        )
        .unwrap();
        assert_eq!(got, vec![None; 512]);
    }

    #[test]
    fn exact_half_cents_and_signed_zero() {
        for v in [
            0.125, 0.375, -0.125, -0.375, -0.001, 1.045, 1.075, 1.085, 2.675,
        ] {
            assert_eq!(
                cents(v).to_bits(),
                format!("{v:.2}").parse::<f64>().unwrap().to_bits()
            );
        }
    }

    #[test]
    fn bad_provider_answer_stops_at_first_failed_batch() {
        let points = [(0., 0.), (30000., 0.)];
        let mut calls = 0;
        let result = heights(
            &points,
            15,
            |_, _| (0., 0.),
            |_, _| {
                calls += 1;
                Err("unavailable")
            },
            |_, _, _| unreachable!(),
        );
        assert!(matches!(result, Err(Error::Provider("unavailable"))));
        assert_eq!(calls, 1);
        assert!(matches!(
            heights::<()>(
                &points,
                0,
                |_, _| (0., 0.),
                |_, _| Ok(vec![]),
                |_, _, _| unreachable!()
            ),
            Err(Error::Count)
        ));
    }
}
