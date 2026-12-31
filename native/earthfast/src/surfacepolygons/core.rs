//! Rules and coordinates for the material grid's mapped polygons.
#[derive(Clone, Copy, PartialEq)]
pub enum Rule {
    Class,
    Golf,
    Parking,
    Plaza,
    Grass,
}

fn matches(value: &str, choices: &[String], normalize: bool) -> bool {
    if normalize {
        let value =
            value.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
        if !value.is_ascii() {
            return choices.contains(&value.to_lowercase());
        }
        choices.iter().any(|s| value.eq_ignore_ascii_case(s))
    } else {
        choices.iter().any(|s| value == s)
    }
}

impl Rule {
    /// One-based layer order, zero for non-matches. Only the golf class and
    /// subtype and parking surface are case-insensitive trimmed tag values.
    pub fn layer(
        self,
        class: &str,
        detail: &str,
        groups: &[Vec<String>],
        qualifiers: &[String],
    ) -> u8 {
        if self == Self::Grass && matches(detail, qualifiers, false) {
            return 1;
        }
        let Some(layer) = groups
            .iter()
            .position(|g| matches(class, g, self == Self::Golf))
        else {
            return 0;
        };
        let accept = match self {
            Self::Class | Self::Grass => true,
            Self::Golf => matches(detail, qualifiers, true),
            Self::Parking => !matches(detail, qualifiers, true),
            Self::Plaza => matches(detail, qualifiers, false),
        };
        if accept {
            (layer + 1) as u8
        } else {
            0
        }
    }
}

pub struct Projection {
    pub coef: [[f64; 2]; 3],
    pub lon0: f64,
    pub lat0: f64,
}

impl Projection {
    /// Preserve grid_affine's three-term dnp.matmul order. The outer limits
    /// are inclusive because Pillow truncates coordinates after clipping tests.
    pub fn project(
        &self,
        points: impl Iterator<Item = (f64, f64)>,
        width: usize,
        height: usize,
        pixels: &mut Vec<(f64, f64)>,
    ) -> bool {
        pixels.clear();
        let [east, north, base] = self.coef;
        let (mut left, mut right, mut top, mut bottom) = (true, true, true, true);
        for (lon, lat) in points {
            let (a, b) = (lon - self.lon0, lat - self.lat0);
            let x = a * east[0] + b * north[0] + base[0];
            let y = a * east[1] + b * north[1] + base[1];
            pixels.push((x, y));
            left &= x < 0.;
            right &= x > width as f64;
            top &= y < 0.;
            bottom &= y > height as f64;
        }
        !(left || right || top || bottom)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn class_and_detail_rules_differ() {
        let layers = [vec!["rough".into()], vec!["tee".into(), "fairway".into()]];
        let golf = ["".into(), "golf".into()];
        assert_eq!(Rule::Golf.layer(" Tee ", "GOLF", &layers, &golf), 2);
        assert_eq!(Rule::Golf.layer("rough", "military", &layers, &golf), 0);
        assert_eq!(Rule::Class.layer(" Tee ", "", &layers, &[]), 0);
        assert_eq!(
            Rule::Parking.layer("tee", " Gravel ", &layers, &["gravel".into()]),
            0
        );
        assert_eq!(
            Rule::Plaza.layer("tee", "Pedestrian", &layers, &["pedestrian".into()]),
            0
        );
        assert_eq!(
            Rule::Grass.layer("", "grass", &layers, &["grass".into()]),
            1
        );
    }

    #[test]
    fn straddling_and_clipped_vertices() {
        let affine = Projection {
            coef: [[2., 0.], [1., 3.], [1., 1.]],
            lon0: 10.,
            lat0: 40.,
        };
        let mut pts = Vec::new();
        assert!(affine.project([(9., 40.), (11., 41.)].into_iter(), 4, 5, &mut pts));
        assert_eq!(pts, [(-1., 1.), (4., 4.)]);
        assert!(!affine.project([(9., 40.), (8., 41.)].into_iter(), 4, 5, &mut pts));
        assert!(affine.project([(11., 41.), (12., 41.)].into_iter(), 4, 5, &mut pts));
    }
}
