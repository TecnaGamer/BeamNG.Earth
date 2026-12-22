//! Reuse resolved layer geometry across provisional terrain blocks.
//! Keep original coordinates borrowed until we know which features are
//! near a block. Duplicate suppression is local to each block.
use super::{
    flatten::Road,
    flatten_grid,
    levels::{self, Ring, Span},
    policy::{Params, Policy, Spec},
    project, Bounds,
};
use crate::geodesy::Frame;
use std::{collections::HashSet, ops::Range};

struct Candidate<'a> {
    id: &'a str,
    bounds: Bounds,
    rings: Range<usize>,
    spans: Range<usize>,
    params: Params,
}

/// Incrementally assemble one block in cell order. A cell can release
/// its decoded layer as soon as extend returns. Only nearby feature IDs
/// and projected ground parts survive until the block is flattened.
pub struct Corridors {
    area: Bounds,
    seen: HashSet<Box<str>>,
    roads: Vec<Road>,
}

impl Corridors {
    pub fn new(block: Bounds) -> Self {
        Self {
            area: block.padded(),
            seen: HashSet::new(),
            roads: Vec::new(),
        }
    }

    pub fn extend(&mut self, frame: &Frame, preview: &Preview<'_>) {
        let seen = &mut self.seen;
        preview.collect_into(frame, self.area, &mut self.roads, |id| {
            !seen.contains(id) && seen.insert(id.into())
        });
    }

    pub fn into_roads(self) -> Vec<Road> {
        self.roads
    }
}

#[derive(Default)]
pub struct Preview<'a> {
    policy: Policy,
    features: Vec<Candidate<'a>>,
    spans: Vec<Span>,
    rings: Vec<Ring<'a>>,
}

impl<'a> Preview<'a> {
    pub fn new(policy: Policy) -> Self {
        Self {
            policy,
            ..Self::default()
        }
    }

    pub fn is_empty(&self) -> bool {
        self.features.is_empty()
    }

    /// Add one eligible feature. The ranges may include grade-separation
    /// refinements. Only geometry and IDs need to outlive this call.
    pub fn push(
        &mut self,
        id: &'a str,
        rings: &[Ring<'a>],
        spans: &[Span],
        spec: &Spec<'_>,
    ) -> Result<(), &'static str> {
        let mut points = rings.iter().flat_map(|r| r.iter());
        let Some(&[x, y]) = points.next() else {
            return Ok(());
        };
        if !x.is_finite() || !y.is_finite() {
            return Err("non-finite preview coordinate");
        }
        let mut bounds = Bounds {
            west: x,
            east: x,
            south: y,
            north: y,
        };
        for &[x, y] in points {
            if !x.is_finite() || !y.is_finite() {
                return Err("non-finite preview coordinate");
            }
            bounds.west = bounds.west.min(x);
            bounds.east = bounds.east.max(x);
            bounds.south = bounds.south.min(y);
            bounds.north = bounds.north.max(y);
        }
        let ring_start = self.rings.len();
        self.rings.extend_from_slice(rings);
        let start = self.spans.len();
        self.spans.extend_from_slice(spans);
        self.features.push(Candidate {
            id,
            bounds,
            rings: ring_start..self.rings.len(),
            spans: start..self.spans.len(),
            params: self.policy.params(spec),
        });
        Ok(())
    }

    pub fn corridors(&self, frame: &Frame, block: Bounds) -> Vec<Road> {
        let mut roads = Vec::new();
        let mut seen = HashSet::new();
        self.collect_into(frame, block.padded(), &mut roads, |id| seen.insert(id));
        roads
    }

    fn collect_into(
        &self,
        frame: &Frame,
        area: Bounds,
        roads: &mut Vec<Road>,
        mut claim: impl FnMut(&'a str) -> bool,
    ) {
        for f in &self.features {
            // The first nearby copy claims its ID even if all its
            // segments turn out to be above or below ground.
            if area.meets(f.bounds) && claim(f.id) {
                levels::for_ground(
                    &self.rings[f.rings.clone()],
                    &self.spans[f.spans.clone()],
                    |part| {
                        roads.push(project(frame, f.params, part));
                    },
                );
            }
        }
    }

    pub fn flatten(
        &self,
        frame: &Frame,
        block: Bounds,
        heights: &mut [f64],
        xs: &[f64],
        ys: &[f64],
    ) -> Result<(usize, f64, usize), &'static str> {
        flatten_grid(heights, xs, ys, &self.corridors(frame, block), &self.policy)
    }

    pub(super) fn append(
        &mut self,
        f: impl FnOnce(&mut Self) -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        let (features, spans, rings) = (self.features.len(), self.spans.len(), self.rings.len());
        f(self).inspect_err(|_| {
            self.features.truncate(features);
            self.spans.truncate(spans);
            self.rings.truncate(rings);
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinct_blocks_choose_their_own_first_nearby_copy() {
        let mut preview = Preview::default();
        let west = &[&[[0., 0.], [0., 0.0003]][..]];
        let east = &[&[[1., 0.], [1., 0.0004]][..]];
        let spec = Spec::new("primary", "paved", 10., false);
        let frame = Frame::new(0., 0., 0.);
        let area = |x| Bounds {
            west: x,
            east: x,
            south: 0.,
            north: 0.,
        };
        preview
            .push(
                "a",
                west,
                &[Span {
                    start: 0.,
                    end: 1.,
                    kind: levels::Kind::Bridge,
                }],
                &spec,
            )
            .unwrap();
        preview.push("a", west, &[], &spec).unwrap();
        preview.push("a", east, &[], &spec).unwrap();
        assert!(preview.corridors(&frame, area(0.)).is_empty());
        assert_eq!(preview.corridors(&frame, area(1.)).len(), 1);
        assert!(preview.corridors(&frame, area(2.)).is_empty());
    }

    #[test]
    fn streaming_cells_preserves_first_nearby_copy_and_projected_order() {
        let frame = Frame::new(0., 0., 0.);
        let block = Bounds {
            west: 0.,
            east: 0.,
            south: 0.,
            north: 0.,
        };
        let edge = block.padded().east;
        let outside = edge.next_up();
        let spec = Spec::new("primary", "paved", 8., false);
        let other = Spec::new("service", "paved", 5., false);
        let bridge = [Span {
            start: 0.,
            end: 1.,
            kind: levels::Kind::Bridge,
        }];
        let near = &[&[[0., 0.], [0., 0.0003]][..]];
        let at_edge = &[&[[edge, 0.], [edge, 0.0002]][..]];
        let beyond = &[&[[outside, 0.], [outside, 0.0001]][..]];
        let mut combined = Preview::default();
        let mut incremental = Corridors::new(block);
        {
            let id = String::from("bridge");
            let mut cell = Preview::default();
            cell.push(&id, near, &bridge, &spec).unwrap();
            cell.push("later", beyond, &[], &spec).unwrap();
            cell.push("edge", at_edge, &[], &spec).unwrap();
            incremental.extend(&frame, &cell);
            combined.push("bridge", near, &bridge, &spec).unwrap();
            combined.push("later", beyond, &[], &spec).unwrap();
            combined.push("edge", at_edge, &[], &spec).unwrap();
        }
        let mut next = Preview::default();
        for p in [&mut next, &mut combined] {
            p.push("bridge", near, &[], &other).unwrap();
            p.push("later", near, &[], &other).unwrap();
            p.push("edge", near, &[], &other).unwrap();
        }
        incremental.extend(&frame, &next);
        let got = incremental.into_roads();
        let expected = combined.corridors(&frame, block);
        assert_eq!(got.len(), 2);
        assert_eq!(got.len(), expected.len());
        assert!(got[0].points[0][0] > 150.);
        assert_eq!(got[1].points[0][0], 0.);
        for (a, b) in got.iter().zip(expected) {
            assert_eq!(a.points, b.points);
            assert_eq!(
                (a.core, a.sigma, a.median_m, a.rank),
                (b.core, b.sigma, b.median_m, b.rank)
            );
        }
    }

    #[test]
    fn invalid_cell_cannot_leave_candidate_ids_claimed() {
        let mut preview = Preview::default();
        let valid = &[&[[0., 0.], [0., 0.0003]][..]];
        let invalid = &[&[[0., 0.], [f64::NAN, 0.]][..]];
        let spec = Spec::new("service", "paved", 6., false);
        assert!(preview
            .append(|p| {
                p.push("a", valid, &[], &spec)?;
                p.push("b", invalid, &[], &spec)
            })
            .is_err());
        assert!(preview.is_empty());
    }
}
