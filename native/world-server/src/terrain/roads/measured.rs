//! Apply wall-to-wall measurements, then enforce clearance. Keep the
//! original order of provider calls so adjacent layers can reuse work.
use super::{
    attributes,
    dimensions::{lane_width, parks, Road, PARKING},
    policy,
    specs::Spec,
    surfaces::{words, Kind},
    wall_profile::{CLEAR_SLACK_M, WALK_MAX, WALK_MIN},
};

const SPOT: f64 = 2.5;
const MIN_CHANGE: f64 = 0.3;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Walk<'a> {
    pub width: f64,
    pub setback: f64,
    pub height: f64,
    pub surface: &'a str,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Street<'a> {
    /// Left and right in the order of the road geometry.
    pub edges: [Option<Walk<'a>>; 2],
    pub parking: f64,
    pub village: bool,
}

#[derive(Clone, Debug)]
pub struct Section<'a> {
    pub spec: Spec<'a>,
    pub walk: f64,
    /// Optional street details are sparse outside surveyed areas.
    pub street: Option<Box<Street<'a>>>,
}

#[derive(Default, Clone, Copy)]
pub struct Context<'a> {
    pub points: usize,
    pub mapped: bool,
    pub ring: bool,
    pub alley: bool,
    pub surveyed_lanes: bool,
    pub surveyed_width: Option<f64>,
    pub sidewalk: &'a str,
    pub country: &'a str,
}

/// All indices refer to the original road layer. Batch flags request
/// width (1), clearance (2), or both (3). A missing result is distinct
/// from a provider error, which prevents caching a partial layer.
pub trait Provider {
    fn batch(&mut self, _asks: &[(usize, u8)]) -> Result<(), &'static str> {
        Ok(())
    }
    fn get(&mut self, i: usize) -> Result<Option<(f64, f64)>, &'static str>;
    fn has_cap(&self) -> bool {
        false
    }
    fn cap(&mut self, _i: usize) -> Result<Option<(f64, Option<f64>)>, &'static str> {
        Ok(None)
    }
    fn frontage(&mut self, _i: usize, _width: f64) -> Result<Option<[[f64; 3]; 2]>, &'static str> {
        Ok(None)
    }
}

impl<'a> From<Spec<'a>> for Section<'a> {
    fn from(spec: Spec<'a>) -> Self {
        Self {
            walk: spec.corridor().walk,
            spec,
            street: None,
        }
    }
}

impl<'a> Section<'a> {
    /// Caller owns the two temporary walk slots used by the grading policy.
    pub fn corridor<'s>(&'s self, slots: &'s mut [policy::Walk; 2]) -> policy::Spec<'s> {
        let mut sp = self.spec.corridor();
        sp.walk = self.walk;
        if let Some(edge) = &self.street {
            let mut n = 0;
            for w in edge.edges.iter().flatten() {
                slots[n] = policy::Walk {
                    width: w.width,
                    setback: w.setback,
                };
                n += 1;
            }
            sp.street = Some(&slots[..n]);
        }
        sp
    }

    fn has_walks(&self) -> bool {
        self.street.as_ref().map_or_else(
            || self.spec.corridor().has_sidewalks(),
            |s| s.edges.iter().flatten().any(|w| w.setback == 0.),
        )
    }

    pub fn laned_parking(&self) -> f64 {
        let sp = &self.spec;
        if sp.road.class == "primary" {
            sp.road.assumed_parking(sp.width, sp.parking, true)
        } else {
            0.
        }
    }

    fn default_width(&self) -> f64 {
        Road {
            urban: true,
            ..self.spec.road
        }
        .carriageway(None)
    }

    fn divided(&self) -> bool {
        self.spec.median.is_some_and(|m| m != 0.)
    }

    fn laned_candidate(&self) -> bool {
        let r = self.spec.road;
        r.urban
            && self.spec.parking
            && !self.divided()
            && !r.link
            && self.has_walks()
            && r.lanes
                .is_some_and(|n| n > 0 && n <= if r.oneway { 2 } else { 4 })
    }

    /// An explicit street may only reserve parking already present in
    /// the measured width. Nominal parking uses the pre-change width.
    pub fn finish_width(&mut self, width: f64, walk: Option<f64>, model: bool) {
        let sp = &mut self.spec;
        let Some(edge) = &mut self.street else {
            sp.width = width;
            if let Some(w) = walk {
                self.walk = w;
            }
            return;
        };
        let r = sp.road;
        let nominal = Road {
            urban: true,
            link: false,
            ..r
        }
        .carriageway(None)
            - r.assumed_parking(sp.width, sp.parking, model);
        let curb = edge
            .edges
            .iter()
            .all(|w| w.is_some_and(|w| w.setback == 0.));
        edge.parking = if r.urban
            && !r.oneway
            && !edge.village
            && parks(r.class)
            && curb
            && width - nominal >= 2. * SPOT - 1e-6
        {
            SPOT
        } else {
            0.
        };
        let mut attached: Option<f64> = None;
        for w in edge.edges.iter_mut().flatten() {
            if let Some(m) = walk {
                w.width = m.clamp(0.85, 3.);
            }
            if w.setback == 0. {
                attached = Some(attached.map_or(w.width, |v| v.max(w.width)));
            }
        }
        self.walk = attached.unwrap_or(self.walk);
        sp.width = width;
    }

    fn village(&mut self, c: Context<'_>, houses: [[f64; 3]; 2], model: bool) {
        let sidewalk = attributes::sidewalk(c.sidewalk);
        let yes = words::strip(c.sidewalk).eq_ignore_ascii_case("yes");
        let mut sides = match sidewalk {
            0 => [true, true],
            1 => [true, false],
            2 => [false, true],
            _ => [false, false],
        };
        let [left, right] = houses.map(|v| v[1]);
        let french = c.country == "FR";
        if sidewalk < 0 {
            if french {
                sides =
                    houses.map(|[_, near, along]| near >= 0.23 || (near >= 0.12 && along >= 0.34));
                if sides == [false, false] && yes {
                    sides[usize::from(left <= right)] = true;
                }
            } else {
                let main = matches!(self.spec.road.class, "primary" | "secondary");
                if yes || (main && left.max(right) >= 0.52 && (left - right).abs() >= 0.16) {
                    sides[usize::from(left <= right + 0.05)] = true;
                }
            }
        }
        if let Some(edge) = &mut self.street {
            edge.edges = std::array::from_fn(|i| {
                if !sides[i] {
                    return None;
                }
                let raised = houses[i][0] >= 0.26;
                Some(if french {
                    Walk {
                        width: 1.35,
                        setback: 0.,
                        height: if raised { 0.11 } else { 0.045 },
                        surface: if raised { "asphalt" } else { "light_asphalt" },
                    }
                } else {
                    Walk {
                        width: 1.12,
                        setback: 0.9,
                        height: 0.045,
                        surface: "pavers",
                    }
                })
            });
        }
        self.finish_width(self.spec.width, None, model);
    }
}

fn street(class: &str) -> bool {
    class == "primary" || parks(class)
}

pub fn laned(
    i: usize,
    section: &Section<'_>,
    points: usize,
    provider: &mut impl Provider,
) -> Result<Option<(f64, f64)>, &'static str> {
    if points == 0 || !section.laned_candidate() {
        return Ok(None);
    }
    let Some((measured, side)) = provider.get(i)? else {
        return Ok(None);
    };
    let mut row = measured + 2. * side;
    if provider.has_cap() {
        if let Some((near, _)) = provider.cap(i)? {
            row = row.min(near - 2. * CLEAR_SLACK_M);
        }
    }
    let sp = &section.spec;
    let r = sp.road;
    let mut width = sp.width;
    if r.class == "primary" {
        let drive = f64::from(r.lanes.unwrap_or_default()) * lane_width(r.class);
        if measured >= drive + PARKING && width < drive + PARKING {
            width = measured.min(drive + if r.oneway { PARKING } else { 2. * PARKING });
        }
    }
    let walk = ((row - width) / 2.).min(WALK_MAX);
    Ok((walk >= WALK_MIN
        && ((width - sp.width).abs() >= 0.1 || (walk - section.walk).abs() >= 0.1))
        .then_some((width, walk)))
}

pub fn apply(
    rows: &mut [Option<Section<'_>>],
    ctx: &[Context<'_>],
    provider: &mut impl Provider,
    width_model: bool,
) -> Result<(), &'static str> {
    if rows.len() != ctx.len() {
        return Err("measurement inputs differ in length");
    }
    let mut asks = Vec::new();
    let mut count = 0;
    for (i, (row, &c)) in rows.iter_mut().zip(ctx).enumerate() {
        let Some(s) = row else { continue };
        if s.street.as_ref().is_some_and(|edge| edge.village) {
            if c.points >= 2
                && matches!(c.country, "FR" | "RO")
                && attributes::sidewalk(c.sidewalk) != 3
            {
                if let Some(houses) = provider.frontage(i, s.spec.width)? {
                    s.village(c, houses, width_model);
                }
            }
            continue;
        }
        let r = s.spec.road;
        if !matches!(r.kind, Kind::Paved | Kind::Cobble)
            || !street(r.class)
            || c.mapped
            || !s.spec.parking
            || s.divided()
            || c.ring
        {
            continue;
        }
        let lanes = r.lanes.unwrap_or_default() > 0 && !c.surveyed_lanes;
        if lanes {
            if s.street.is_some() || !s.laned_candidate() {
                continue;
            }
        } else if let Some(edge) = &s.street {
            if !r.urban || !s.has_walks() || edge.edges.iter().flatten().any(|w| w.setback != 0.) {
                continue;
            }
        }
        count += 1;
        if c.points > 0 {
            asks.push((i, if lanes { 3 } else { 1 }));
        }
    }
    // The original batch threshold precedes the empty-geometry filter.
    if count >= 2 {
        provider.batch(&asks)?;
    }
    for &(i, want) in &asks {
        let s = rows[i].as_mut().unwrap();
        if want == 3 {
            if let Some((width, walk)) = laned(i, s, ctx[i].points, provider)? {
                s.spec.width = width;
                s.walk = walk;
            }
            continue;
        }
        let Some((mut width, walk)) = provider.get(i)? else {
            continue;
        };
        if let Some(floor) = ctx[i].surveyed_width {
            width = width.max(floor);
        }
        let default = s.default_width();
        let minimum = if matches!(s.spec.road.class, "primary" | "secondary") {
            0.6 * default
        } else {
            3.
        };
        if width >= minimum
            && width <= 3. * default
            && (s.street.is_none() || width <= s.spec.width + 5.)
        {
            s.finish_width(width, Some(walk), width_model);
        }
    }
    apply_caps(rows, ctx, provider, width_model, asks)
}

pub fn cap(
    rows: &mut [Option<Section<'_>>],
    ctx: &[Context<'_>],
    provider: &mut impl Provider,
    width_model: bool,
) -> Result<(), &'static str> {
    if rows.len() != ctx.len() {
        return Err("clearance inputs differ in length");
    }
    apply_caps(rows, ctx, provider, width_model, Vec::new())
}

fn apply_caps(
    rows: &mut [Option<Section<'_>>],
    ctx: &[Context<'_>],
    provider: &mut impl Provider,
    width_model: bool,
    mut asks: Vec<(usize, u8)>,
) -> Result<(), &'static str> {
    if !provider.has_cap() {
        return Ok(());
    }
    asks.clear();
    for (i, (row, c)) in rows.iter().zip(ctx).enumerate() {
        let Some(s) = row else { continue };
        let r = s.spec.road;
        if !r.link
            && !s.spec.mountain
            && (street(r.class) || (r.class == "service" && c.alley))
            && !c.mapped
            && !c.ring
            && c.points >= 2
        {
            asks.push((i, 2));
        }
    }
    if asks.len() >= 2 {
        provider.batch(&asks)?;
    }
    for (i, _) in asks {
        let Some((near, row)) = provider.cap(i)? else {
            continue;
        };
        let s = rows[i].as_mut().unwrap();
        let r = s.spec.road;
        let room = near - 2. * CLEAR_SLACK_M;
        let outer = if let Some(edge) = &s.street {
            edge.edges
                .iter()
                .flatten()
                .map(|w| w.setback + w.width)
                .fold(0., f64::max)
        } else if s.has_walks() {
            s.walk
        } else {
            0.
        };
        if s.spec.width + 2. * outer <= room + MIN_CHANGE {
            continue;
        }
        let mut floor = if matches!(r.class, "primary" | "secondary") {
            0.6 * s.default_width()
        } else {
            3.
        };
        if !r.oneway && row.is_none_or(|w| w - 2. * CLEAR_SLACK_M >= 5.) {
            floor = floor.max(5.);
        }
        floor = floor.max(2.75 * f64::from(r.lanes.unwrap_or_default()));
        let mut width = room - 2. * outer;
        if width < floor {
            width = floor.max(room.min(s.spec.width));
        }
        if width < s.spec.width - MIN_CHANGE {
            s.finish_width(width, None, width_model);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::layer::{Input, Options, Row};
    use super::super::{levels::Tags, specs};
    use super::*;

    #[derive(Default)]
    struct Walls {
        batches: Vec<Vec<(usize, u8)>>,
        measurements: Vec<usize>,
        caps: Vec<usize>,
    }
    impl Provider for Walls {
        fn batch(&mut self, asks: &[(usize, u8)]) -> Result<(), &'static str> {
            self.batches.push(asks.to_vec());
            Ok(())
        }
        fn get(&mut self, i: usize) -> Result<Option<(f64, f64)>, &'static str> {
            self.measurements.push(i);
            Ok(Some((13., 4.)))
        }
        fn has_cap(&self) -> bool {
            true
        }
        fn cap(&mut self, i: usize) -> Result<Option<(f64, Option<f64>)>, &'static str> {
            self.caps.push(i);
            Ok(Some((21., Some(21.))))
        }
    }

    fn primary() -> Section<'static> {
        Spec {
            road: Road {
                class: "primary",
                kind: Kind::Paved,
                urban: true,
                oneway: false,
                lanes: Some(2),
                link: false,
            },
            width: 6.6,
            direction: 0,
            kmh: None,
            gap: None,
            median: None,
            token: -1,
            sides: -1,
            parking: true,
            mountain: false,
        }
        .into()
    }

    #[test]
    fn measured_primary_adds_parking_and_caps_each_walk() {
        let mut walls = Walls::default();
        let mut rows = [Some(primary()), Some(primary()), None];
        let mut ctx = [Context {
            points: 2,
            ..Default::default()
        }; 3];
        ctx[1].mapped = true;
        apply(&mut rows, &ctx, &mut walls, true).unwrap();
        let first = rows[0].as_ref().unwrap();
        assert_eq!((first.spec.width, first.walk), (11.2, 4.5));
        assert_eq!(first.laned_parking(), 4.6);
        assert_eq!(rows[1].as_ref().unwrap().spec.width, 6.6);
        assert!(walls.batches.is_empty());
        assert_eq!(walls.caps, [0, 0]);
    }

    #[test]
    fn batch_threshold_includes_empty_lines_and_preserves_order() {
        let mut walls = Walls::default();
        let mut rows = [Some(primary()), Some(primary()), Some(primary())];
        rows[1].as_mut().unwrap().spec.road.lanes = None;
        let ctx = [0, 2, 2].map(|points| Context {
            points,
            ..Default::default()
        });
        apply(&mut rows, &ctx, &mut walls, true).unwrap();
        assert_eq!(walls.batches, [vec![(1, 1), (2, 3)], vec![(1, 2), (2, 2)]]);
        assert_eq!(walls.measurements, [1, 2]);
        assert_eq!(walls.caps, [2, 1, 2]);
        assert!(apply(&mut rows, &[], &mut walls, true).is_err());
    }

    #[test]
    fn optional_walks_keep_their_surface_and_setback() {
        let mut section = primary();
        section.street = Some(Box::new(Street {
            edges: [None; 2],
            parking: 0.,
            village: true,
        }));
        section.village(
            Context {
                country: "FR",
                ..Context::default()
            },
            [[0.26, 0.3, 0.], [0., 0.12, 0.34]],
            true,
        );
        let edge = section.street.as_ref().unwrap();
        assert_eq!(edge.edges[0].unwrap().surface, "asphalt");
        assert_eq!(edge.edges[1].unwrap().height, 0.045);
        let mut slots = [policy::Walk {
            width: 0.,
            setback: 0.,
        }; 2];
        assert!(section.corridor(&mut slots).has_sidewalks());
        section.village(
            Context {
                country: "RO",
                ..Context::default()
            },
            [[0., 0.2, 0.], [0., 0.7, 0.]],
            true,
        );
        assert!(!section.corridor(&mut slots).has_sidewalks());
        assert_eq!(slots[0].setback, 0.9);
    }

    #[test]
    fn prepared_alley_requests_clearance_only() {
        let row = Row {
            id: "a",
            points: &[[0., 0.], [0.001, 0.]],
            first_ring_len: 2,
            ..Default::default()
        };
        let input = Input {
            rows: &[row],
            tags: &[Tags::default()],
            attributes: attributes::Columns {
                class: Some(&["service"]),
                ..Default::default()
            },
            subclasses: &[super::super::widths::Rule {
                feature: 0,
                start: 0.,
                end: 1.,
                value: "alley",
            }],
            ..Default::default()
        };
        let p = input
            .prepare(Options::default(), |_| Default::default())
            .unwrap();
        let g = p.ground(specs::Options::default(), None).unwrap();
        let mut walls = Walls::default();
        let out = p.measured(&g, &mut walls, true).unwrap();
        assert!(out[0].is_some());
        assert_eq!(walls.caps, [0]);
        assert!(walls.measurements.is_empty());
    }
}
