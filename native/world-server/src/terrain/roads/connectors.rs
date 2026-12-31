//! A short urban link crossing a divided rural road inherits rural width.
//! Both ends must attach and the combined attachments must include at
//! least two different carriageways.
use super::{
    levels::{Point, Ring},
    passes,
    specs::{Feature, Ground, Spec},
};
#[cfg(test)]
use passes::Index;

const MAX_LENGTH: f64 = 60.; // 2 * URBAN_BESIDE_M
fn ends(line: Ring<'_>) -> Option<[Point; 2]> {
    Some([*line.first()?, *line.last()?])
}

pub(super) fn apply(features: &[Feature<'_>], ground: &mut [Option<Ground<'_>>]) {
    if !(ground.iter().flatten()).any(|g| g.spec.road.link && g.spec.road.urban) {
        return;
    }
    let rules = passes::rules();
    let specs: Vec<_> = (ground.iter())
        .map(|g| g.as_ref().map(|g| g.spec.shared()))
        .collect();
    let links = passes::rural_connectors(
        rules.widths,
        specs.len(),
        |i| specs[i].as_ref(),
        |i| ends(features[i].points),
        |i| features[i].geometry.length,
        MAX_LENGTH,
    );
    for i in links {
        let g = ground[i].as_mut().unwrap();
        // The connector correction uses the raw rule, even outside the
        // ordinary spec's 1..40 m range. No measured street or link default.
        let mut sp = g.spec.shared();
        sp.rural(&rules, features[i].values.mapped());
        g.spec = Spec::from_shared(g.spec.road.class, sp);
    }
}

#[cfg(test)]
mod tests {
    use super::super::{
        attributes,
        dimensions::Road,
        geometry::Measurements,
        lanes::Generated,
        locations::Location,
        specs::Spec,
        surfaces::{self, Kind, Material},
        widths::Values,
    };
    use super::*;

    fn p(x: f64) -> Point {
        [x / 111320., 0.]
    }

    #[test]
    fn require_two_owners_and_two_attached_ends() {
        let index = Index::new(vec![p(0.), p(10.), p(11.), p(30.)], 1);
        assert!(index.connects([p(0.), p(30.)]));
        assert!(index.connects([p(10.), p(0.)])); // two owners at the first end
        assert!(!index.connects([p(10.), p(50.)]));
        assert!(!index.connects([p(0.), p(1.)])); // same owner
        assert!(!index.connects([p(-2.5), p(30.)]));
        assert!(index.connects([p(-2.499), p(30.)]));
    }

    #[test]
    fn neighbouring_cells_match_direct_distance_tests() {
        let mut points = Vec::new();
        for i in -50..50 {
            let x = 12. + (i as f64 * 11.) / 111320.;
            let y = 55. + (i % 7) as f64 / 110540.;
            points.extend([[x, y], [x + 0.0002, y + 0.0005]]);
        }
        let direct = Index::new(points.clone(), 1);
        let grid = Index::new(points, 100);
        assert!(!grid.heads.is_empty());
        let mut hits = 0;
        for pair in direct.points.windows(3) {
            for delta in [-2.51, -2.499, 0., 2.499, 2.51] {
                let [x, y] = pair[0];
                let ends = [[x, y + delta / 110540.], pair[2]];
                let matched = grid.connects(ends);
                assert_eq!(matched, direct.connects(ends));
                hits += usize::from(matched);
            }
        }
        assert!(hits > 0 && hits < 5 * (direct.points.len() - 2));
    }

    const MATERIAL: surfaces::Row<'static> = surfaces::Row {
        mapped: None,
        surface: Material {
            kind: Kind::Paved,
            token: -1,
        },
        regional: false,
        swedish: None,
        aisle: false,
    };

    fn feature(points: Ring<'_>, length: f64, width: Option<f64>) -> Feature<'_> {
        Feature {
            class: "primary",
            attributes: attributes::Row {
                class: 0,
                road: true,
                unbuilt: false,
                eligible: true,
                eligible_pre: true,
                ring: false,
                good: false,
                sides: -1,
            },
            points,
            first_ring_len: points.len(),
            levels: &[],
            geometry: Measurements {
                length,
                radius: None,
            },
            connectors: 0,
            values: Values {
                width,
                oneway: Some(1.),
                speed_kmh: None,
                osm_width: 9.,
                osm_lanes: f64::NAN,
                osm_maxspeed: f64::NAN,
            },
            generated: Generated {
                count: Some(1),
                link: length <= 60.,
                oneway: Some(1.),
            },
            location: Location::default(),
            surface: &MATERIAL,
        }
    }

    fn ground(link: bool) -> Option<Ground<'static>> {
        Some(Ground {
            town: link,
            developed_both: false,
            frontage: None,
            spec: Spec {
                road: Road {
                    class: "primary",
                    kind: Kind::Paved,
                    urban: link,
                    oneway: true,
                    lanes: Some(1),
                    link,
                },
                width: 8.3,
                direction: 1,
                kmh: None,
                gap: None,
                median: (!link).then_some(10.),
                token: -1,
                sides: -1,
                parking: true,
                mountain: false,
            },
        })
    }

    #[test]
    fn use_raw_width_and_preserve_original_town_vote() {
        let a = [p(0.), p(-200.)];
        let b = [p(60.), p(260.)];
        let link = [p(0.), p(60.)];
        let mut roads = [
            feature(&a, 200., None),
            feature(&b, 200., None),
            feature(&link, 60., Some(41.)),
            feature(&link, 60.01, None),
            feature(&link, f64::NAN, None),
            feature(&link, 60., None),
        ];
        roads[5].values.osm_width = f64::NAN;
        let mut out = [
            ground(false),
            ground(false),
            ground(true),
            ground(true),
            ground(true),
            ground(true),
        ];
        apply(&roads, &mut out);
        let corrected = out[2].unwrap();
        assert!(corrected.town && !corrected.spec.road.urban);
        assert_eq!(corrected.spec.width, 41.);
        assert!(out[3].unwrap().spec.road.urban);
        assert_eq!(out[4].unwrap().spec.width, 9.);
        assert_eq!(out[5].unwrap().spec.width, 5.3);
    }
}
