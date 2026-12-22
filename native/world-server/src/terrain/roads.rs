//! Provisional road corridors for a terrain block. The caller resolves
//! feature specs and splits out bridges and tunnels before flattening.
#[path = "../../../earthfast/src/l0roads/flatten.rs"]
pub mod flatten;
pub mod policy;

use crate::geodesy::{g2e_one, Frame};
use flatten::Road;
use policy::{Policy, Spec};
use std::collections::HashSet;

#[derive(Clone, Copy)]
pub struct Bounds {
    pub west: f64,
    pub east: f64,
    pub south: f64,
    pub north: f64,
}

impl Bounds {
    /// dev compares raw feature bounds to the sampled lat/lon extrema,
    /// even at the dateline. The extra 160 metres include the profile reach.
    fn padded(self) -> Self {
        let lat = 160. / 111320.;
        let mid = (self.south + self.north) / 2.;
        let lon = lat / libm::cos(mid.to_radians()).max(1e-6);
        Self {
            west: self.west - lon,
            east: self.east + lon,
            south: self.south - lat,
            north: self.north + lat,
        }
    }
    fn meets(self, other: Self) -> bool {
        other.east >= self.west
            && other.west <= self.east
            && other.north >= self.south
            && other.south <= self.north
    }
}

#[derive(Clone, Copy)]
pub struct Feature<'a> {
    pub id: &'a str,
    /// All coordinates of the feature, including elevated and underground parts.
    pub bounds: Bounds,
    pub spec: Option<&'a Spec<'a>>,
    /// Ground-only polylines, each point in [longitude, latitude] degrees.
    pub ground: &'a [&'a [[f64; 2]]],
}

/// Preserve input order across cells. A nearby feature with a spec takes
/// ownership of its ID even if all its parts are elevated or too short.
pub fn corridors<'a>(
    frame: &Frame,
    block: Bounds,
    policy: &Policy,
    features: impl IntoIterator<Item = Feature<'a>>,
) -> Vec<Road> {
    let mut roads = Vec::new();
    let mut seen = HashSet::new();
    let area = block.padded();
    for feature in features {
        let Some(spec) = feature.spec else { continue };
        if !area.meets(feature.bounds) || !seen.insert(feature.id) {
            continue;
        }
        let mut parts = feature.ground.iter().filter(|p| p.len() >= 2).peekable();
        if parts.peek().is_none() {
            continue;
        }
        let params = policy.params(spec);
        for part in parts {
            let points = part
                .iter()
                .map(|&[lon, lat]| {
                    let (east, north, _) = g2e_one(lat, lon, 0., &frame.origin, &frame.rotation);
                    [east, north]
                })
                .collect();
            roads.push(params.road(points));
        }
    }
    roads
}

/// Apply the provisional adjustment before quantizing a south-first height grid.
pub fn flatten_grid(
    heights: &mut [f64],
    xs: &[f64],
    ys: &[f64],
    roads: &[Road],
    policy: &Policy,
) -> Result<(usize, f64, usize), &'static str> {
    if roads.is_empty() {
        return Ok((0, 0., 0));
    }
    let settings = policy.grid(xs, ys).ok_or("l0_flatten: missing axis")?;
    flatten::flatten(heights, (ys.len(), xs.len()), roads, settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_nearby_spec_wins_even_without_ground_parts() {
        let frame = Frame::new(0., 0., 0.);
        let area = Bounds {
            west: 0.,
            east: 0.,
            south: 0.,
            north: 0.,
        };
        let spec = Spec::new("service", "paved", 5., false);
        let road = Feature {
            id: "id",
            bounds: area,
            spec: Some(&spec),
            ground: &[&[], &[[0., 0.]], &[[0., 0.], [0., 0.001]]],
        };
        let beyond = Bounds {
            west: 0.002,
            east: 0.003,
            ..area
        };
        let select = |first| corridors(&frame, area, &Policy::default(), [first, road, road]);
        assert!(select(Feature {
            ground: &[],
            ..road
        })
        .is_empty());
        assert_eq!(select(Feature { spec: None, ..road }).len(), 1);
        assert_eq!(
            select(Feature {
                bounds: beyond,
                ..road
            })
            .len(),
            1
        );
        assert_eq!(select(road)[0].points.len(), 2);
        assert!(area.padded().meets(Bounds {
            south: 160. / 111320.,
            north: 1.,
            ..area
        }));
    }

    #[test]
    fn dev_provisional_junction() {
        // dev 8c09ea1 with one crossing and repeated features in adjacent cells.
        let frame = Frame::new(39.2834, -76.5934, 0.);
        let bounds = Bounds {
            west: -76.5934,
            east: -76.5934,
            south: 39.2834,
            north: 39.2834,
        };
        let main = Spec::new("primary", "paved", 10., false);
        let side = Spec::new("residential", "paved", 7.2, false);
        let a = Feature {
            id: "main",
            bounds,
            spec: Some(&main),
            ground: &[&[
                [-76.59572114648265, 39.2834],
                [-76.5934, 39.28342694933525],
                [-76.59107885351736, 39.2834],
            ]],
        };
        let b = Feature {
            id: "side",
            bounds,
            spec: Some(&side),
            ground: &[&[[-76.5934, 39.28178303988501], [-76.5934, 39.28340898311175]]],
        };
        let p = Policy::default();
        let roads = corridors(&frame, bounds, &p, [a, b, a, b]);
        assert_eq!(roads.len(), 2);
        assert_eq!((roads[0].core, roads[1].core), (8., 4.6));
        assert_eq!(
            roads[0].points[0],
            [-200.2679944552527, 0.0025684589767642763]
        );
        let axis: Vec<_> = (-128..128).map(f64::from).collect();
        let mut u: Vec<_> = (0..256 * 256).map(|i| f64::from(i % 53) / 64.).collect();
        assert_eq!(
            flatten_grid(&mut u, &axis, &axis, &roads, &p),
            Ok((8898, 0.5524881239156647, 1))
        );
    }
}
