//! GPS maneuvers share the same distance convention across providers.
//! A malformed maneuver still occupies its part of the route.
#[derive(Default)]
pub struct Progress {
    offset: f64,
    along: f64,
}
impl Progress {
    pub fn advance(&mut self, distance: f64) -> f64 {
        let at = self.offset + self.along;
        self.along += distance;
        at
    }
    pub fn finish_leg(&mut self, distance: Option<f64>) {
        self.offset += distance.unwrap_or(self.along);
        self.along = 0.;
    }
}
pub fn coordinate(lat: f64, lon: f64) -> Option<(f64, f64)> {
    ((-90.0..=90.).contains(&lat) && (-180.0..=180.).contains(&lon)).then_some((lat, lon))
}

pub fn kind(id: i64) -> (&'static str, Option<&'static str>) {
    match id {
        1 => ("depart", None),
        2 => ("depart", Some("right")),
        3 => ("depart", Some("left")),
        4 => ("arrive", None),
        5 => ("arrive", Some("right")),
        6 => ("arrive", Some("left")),
        7 => ("new name", Some("straight")),
        8 => ("continue", Some("straight")),
        9 => ("turn", Some("slight right")),
        10 => ("turn", Some("right")),
        11 => ("turn", Some("sharp right")),
        12 | 13 => ("turn", Some("uturn")),
        14 => ("turn", Some("sharp left")),
        15 => ("turn", Some("left")),
        16 => ("turn", Some("slight left")),
        17 => ("on ramp", Some("straight")),
        18 => ("on ramp", Some("right")),
        19 => ("on ramp", Some("left")),
        20 => ("off ramp", Some("slight right")),
        21 => ("off ramp", Some("slight left")),
        22 => ("fork", Some("straight")),
        23 => ("fork", Some("slight right")),
        24 => ("fork", Some("slight left")),
        25 => ("merge", Some("straight")),
        26 => ("roundabout", None),
        27 => ("exit roundabout", None),
        28 | 29 => ("continue", Some("straight")), // onto a ferry, off it
        37 => ("merge", Some("slight right")),
        38 => ("merge", Some("slight left")),
        _ => ("continue", None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_leg_distance_takes_precedence() {
        let mut p = Progress::default();
        assert_eq!(p.advance(12.), 0.);
        p.finish_leg(Some(9.));
        assert_eq!(p.advance(4.), 9.);
        p.finish_leg(None);
        assert_eq!(p.advance(0.), 13.);
    }
    #[test]
    fn exits_and_extreme_coordinates() {
        assert_eq!(kind(26), ("roundabout", None));
        assert_eq!(kind(27), ("exit roundabout", None));
        assert_eq!(kind(28), ("continue", Some("straight")));
        assert_eq!(kind(29), ("continue", Some("straight")));
        assert_eq!(kind(70), ("continue", None));
        assert!(coordinate(-90., 180.).is_some());
        assert!(coordinate(0., f64::NAN).is_none());
    }
}
