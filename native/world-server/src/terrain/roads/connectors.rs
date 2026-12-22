//! A short urban link crossing a divided rural road inherits rural width.
//! Both ends must attach and the combined attachments must include at
//! least two different carriageways.
use super::{
    levels::{np_sum, Point, Ring},
    specs::{Feature, Ground},
};
use std::collections::HashMap;

const MAX_LENGTH: f64 = 60.; // 2 * URBAN_BESIDE_M
const REACH: f64 = 2.5;
const CELL: f64 = 4.; // wider than REACH, so one neighbouring cell suffices
const END: usize = usize::MAX;

fn ends(line: Ring<'_>) -> Option<[Point; 2]> {
    Some([*line.first()?, *line.last()?])
}

// Endpoints are kept in adjacent pairs, making j / 2 a unique owner.
// Bucket chains share one allocation regardless of the number of cells.
struct Index {
    scale: f64,
    points: Vec<Point>,
    heads: HashMap<[i32; 2], usize>,
    next: Vec<usize>,
}

impl Index {
    fn new(points: Vec<Point>, candidates: usize) -> Self {
        let lat: Vec<_> = points.iter().map(|p| p[1]).collect();
        let mean = np_sum(&lat) / lat.len() as f64;
        drop(lat);
        let mut index = Self {
            scale: 111320. * libm::cos(mean.to_radians()),
            points,
            heads: HashMap::new(),
            next: Vec::new(),
        };
        // On small layers a linear scan is cheaper than building the grid.
        if index.points.len() > 32 && candidates > 8 {
            index.heads.reserve(index.points.len());
            index.next.reserve(index.points.len());
            for (i, &p) in index.points.iter().enumerate() {
                let cell = index.cell(p);
                index.next.push(index.heads.insert(cell, i).unwrap_or(END));
            }
        }
        index
    }

    fn cell(&self, [x, y]: Point) -> [i32; 2] {
        [
            (x * self.scale / CELL).floor() as i32,
            (y * 110540. / CELL).floor() as i32,
        ]
    }

    fn visit(&self, p: Point, mut stop: impl FnMut(usize) -> bool) {
        let mut test = |i: usize| {
            let q = self.points[i];
            // Subtract the original coordinates before scaling at the
            // exact attachment threshold, even for indexed candidates.
            let dx = (p[0] - q[0]) * self.scale;
            let dy = (p[1] - q[1]) * 110540.;
            (dx * dx + dy * dy).sqrt() < REACH && stop(i / 2)
        };
        if self.heads.is_empty() {
            (0..self.points.len()).any(test);
            return;
        }
        let [x, y] = self.cell(p);
        for u in x.saturating_sub(1)..=x.saturating_add(1) {
            for v in y.saturating_sub(1)..=y.saturating_add(1) {
                let Some(mut i) = self.heads.get(&[u, v]).copied() else {
                    continue;
                };
                while i != END {
                    if test(i) {
                        return;
                    }
                    i = self.next[i];
                }
            }
        }
    }

    fn connects(&self, ends: [Point; 2]) -> bool {
        let mut first = None;
        let mut multiple = false;
        for p in ends {
            let mut attached = false;
            self.visit(p, |owner| {
                attached = true;
                multiple |= *first.get_or_insert(owner) != owner;
                multiple
            });
            if !attached {
                return false;
            }
        }
        multiple
    }
}

pub(super) fn apply(features: &[Feature<'_>], ground: &mut [Option<Ground<'_>>]) {
    let mut candidates = Vec::new();
    for (i, (f, g)) in features.iter().zip(ground.iter()).enumerate() {
        let Some(g) = g else { continue };
        let road = g.spec.road;
        if road.link
            && road.urban
            && matches!(road.class, "trunk" | "primary" | "secondary" | "tertiary")
        {
            // The source tests >, so a missing length (NaN) still qualifies.
            if f.geometry.length > MAX_LENGTH || f.points.is_empty() {
                continue;
            }
            candidates.push(i);
        }
    }
    if candidates.is_empty() {
        return;
    }
    let mut points = Vec::new();
    for (f, g) in features.iter().zip(ground.iter()) {
        let Some(g) = g else { continue };
        let road = g.spec.road;
        if !road.urban
            && road.oneway
            && g.spec.median.is_some_and(|m| m != 0.)
            && matches!(road.class, "motorway" | "trunk" | "primary")
        {
            if let Some(pair) = ends(f.points) {
                points.extend(pair);
            }
        }
    }
    if points.len() < 4 {
        return;
    }
    let index = Index::new(points, candidates.len());
    for i in candidates {
        let f = &features[i];
        if !index.connects(ends(f.points).unwrap()) {
            continue;
        }
        let sp = &mut ground[i].as_mut().unwrap().spec;
        // The connector correction uses the raw rule, even outside the
        // ordinary spec's 1..40 m range. No measured street or link default.
        let raw = f.values.raw_width();
        sp.road.urban = false;
        sp.width = sp.road.carriageway(raw);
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
