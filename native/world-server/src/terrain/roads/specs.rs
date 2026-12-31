//! Assemble ground and structure specifications from a common typed layer.
//! Geometry and corrected material strings stay owned by the layer. A single
//! layer can resolve ground, bridges and tunnels with different selections.
use super::{
    attributes, bends,
    dimensions::{self, Road},
    flow::{Correction, Segment},
    geometry::Measurements,
    junctions,
    lanes::Generated,
    levels::{Ring, Span},
    locations::Location,
    passes::{self, Base, Sp, Swedish},
    policy, regional,
    surfaces::{self, Kind, Material},
    urban,
    widths::Values,
};

pub struct Feature<'a> {
    pub class: &'a str,
    pub attributes: attributes::Row,
    pub points: Ring<'a>,
    pub first_ring_len: usize,
    pub levels: &'a [Span],
    pub geometry: Measurements,
    pub connectors: usize,
    pub values: Values,
    pub generated: Generated,
    pub location: Location,
    pub surface: &'a surfaces::Row<'a>,
}

pub struct Layer<'s, 'a> {
    features: &'s [Feature<'a>],
    segments: &'s [Segment<'a>],
    lanes: Vec<junctions::Road<'a>>,
}

#[derive(Clone, Copy, Debug)]
pub struct Spec<'a> {
    pub road: Road<'a>,
    pub width: f64,
    pub direction: i8,
    pub kmh: Option<f64>,
    pub gap: Option<f64>,
    pub median: Option<f64>,
    pub token: i32,
    pub sides: i8,
    pub parking: bool,
    pub mountain: bool,
}

#[derive(Clone, Copy, Debug)]
pub struct Ground<'a> {
    pub spec: Spec<'a>,
    /// Preserve the urban result from before adjustments to rings and
    /// roads in Sweden. Pairing consumes the other two cover decisions.
    pub town: bool,
    pub developed_both: bool,
    pub frontage: Option<[f64; 2]>,
}

#[derive(Clone, Copy, Debug)]
pub struct Divided {
    pub median: f64,
    pub direction: i8,
}

#[derive(Clone, Copy, Debug)]
pub struct Settings {
    pub urban: urban::Settings,
    pub width_model: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            urban: urban::Settings::default(),
            width_model: true,
        }
    }
}

#[derive(Clone, Copy, Default)]
pub struct Pairing<'a> {
    /// A missing column disables all pairs. Within it, -1 permits
    /// overlap correction for unnamed one-way roads only.
    pub names: Option<&'a [i64]>,
    /// Results of europe::tertiary. None when details are disabled.
    pub european_tertiary: Option<&'a [bool]>,
    pub left_hand: bool,
}

#[derive(Clone, Copy, Default)]
pub struct Options<'a> {
    pub settings: Settings,
    pub pairing: Pairing<'a>,
    pub bends: bends::Options,
}

impl<'a> Feature<'a> {
    pub(super) fn mapped(&self) -> bool {
        self.values.width.is_some() || self.values.osm_width.is_finite()
    }
    fn direction(&self) -> i8 {
        match self.values.oneway {
            None => 0,
            Some(v) if v < 0. => -1,
            Some(_) => 1,
        }
    }
    fn base(&self, lanes: Option<u8>, kind: Kind) -> Base {
        Base {
            cls: passes::rules().widths.class_of(self.class),
            kind: kind as i8,
            surf: self.surface.surface.token,
            oneway: self.values.oneway.is_some(),
            dir: self.direction().into(),
            lanes: lanes.map(i64::from),
            link: self.generated.link,
            mapped: self.values.mapped(),
        }
    }

    fn swedish(&self, sp: &mut Sp, widths_only: bool) {
        if self.location.sweden {
            let tag = self.surface.swedish.map(|m| (m.kind as i8, m.token));
            let se = Swedish {
                tag,
                aisle: self.surface.aisle,
                town_kmh: 70.,
                widths_only,
            };
            sp.swedish(&passes::rules(), self.values.mapped(), se);
        }
    }

    fn ground(&self, vote: urban::Vote, lanes: Option<u8>, model: bool) -> Ground<'a> {
        let rules = passes::rules();
        let table = model.then_some(&dimensions::rules().1);
        let region = (table, dimensions::place(self.location.region));
        let mut sp = self
            .base(lanes, vote.kind)
            .ground(&rules, vote.urban, region);
        sp.kmh = passes::speed(self.values.speed_kmh, self.values.osm_maxspeed);
        sp.gap = passes::junction_gap(self.connectors as i64, self.geometry.length);
        self.swedish(&mut sp, false);
        if self.attributes.ring {
            sp.ring(&rules, self.values.mapped(), self.geometry.radius);
        }
        Ground {
            spec: Spec::from_shared(self.class, sp),
            town: vote.urban,
            developed_both: vote.developed_both,
            frontage: vote.frontage,
        }
    }

    fn structure(
        &self,
        lanes: Option<u8>,
        divided: Option<Divided>,
        room: Option<f64>,
    ) -> Spec<'a> {
        let rules = passes::rules();
        let base = self.base(lanes, self.surface.surface.kind);
        let (mut sp, free) = base.structure(&rules, room);
        self.swedish(&mut sp, true);
        if let Some(d) = divided {
            sp.divided(&rules, free, d.median, d.direction.into(), f64::NAN);
        }
        Spec::from_shared(self.class, sp)
    }
}

impl<'s, 'a> Layer<'s, 'a> {
    pub fn new(
        features: &'s [Feature<'a>],
        segments: &'s [Segment<'a>],
    ) -> Result<Self, &'static str> {
        if features.len() != segments.len() {
            return Err("one flow segment per road");
        }
        let mut lanes = Vec::with_capacity(features.len());
        for f in features {
            let first = f
                .points
                .get(..f.first_ring_len)
                .ok_or("first ring exceeds feature span")?;
            lanes.push(junctions::Road::new(
                f.attributes,
                f.class,
                first,
                f.values,
                f.generated,
            ));
        }
        Ok(Self {
            features,
            segments,
            lanes,
        })
    }

    /// Resolve the complete ground layer before optional wall and
    /// street measurements. Reject misaligned columns before reading cover.
    pub fn ground<T: AsRef<[Correction]>>(
        &self,
        options: Options<'_>,
        flow: impl FnOnce() -> Result<T, &'static str>,
        gravel: impl FnOnce() -> Result<[bool; 4], &'static str>,
        cover: Option<&mut urban::Cover<'_>>,
    ) -> Result<Vec<Option<Ground<'a>>>, &'static str> {
        let mut pairing = options.pairing;
        if !options.settings.urban.european {
            pairing.european_tertiary = None;
        }
        if pairing
            .names
            .is_some_and(|v| v.len() != self.features.len())
            || pairing
                .european_tertiary
                .is_some_and(|v| v.len() != self.features.len())
        {
            return Err("pairing columns differ from layer");
        }
        let mut ground = self.ground_before_pairing(options.settings, flow, gravel, cover)?;
        super::pairing::apply(self.features, &mut ground, pairing);
        super::connectors::apply(self.features, &mut ground);
        self.finish(&mut ground, options.settings.width_model, options.bends)?;
        Ok(ground)
    }

    /// Perform only the selected solves. The provider can return a borrowed
    /// result so a subsequent structure request reuses the same flow solve.
    pub fn ground_before_pairing<T: AsRef<[Correction]>>(
        &self,
        settings: Settings,
        flow: impl FnOnce() -> Result<T, &'static str>,
        gravel: impl FnOnce() -> Result<[bool; 4], &'static str>,
        cover: Option<&mut urban::Cover<'_>>,
    ) -> Result<Vec<Option<Ground<'a>>>, &'static str> {
        let mut selected = Vec::new();
        let mut regional = false;
        for (i, f) in self.features.iter().enumerate() {
            if f.attributes.needs_spec(f.levels) {
                selected.push(i);
                regional |= f.surface.regional && surfaces::REGIONAL_CLASSES.contains(&f.class);
            }
        }
        let counts = junctions::lane_counts(&self.lanes, &selected, self.segments, flow)?;
        let classes = if regional { gravel()? } else { [false; 4] };
        let roads: Vec<_> = selected
            .iter()
            .map(|&i| {
                let f = &self.features[i];
                let regional = f.surface.regional
                    && surfaces::REGIONAL_CLASSES
                        .iter()
                        .position(|&c| c == f.class)
                        .is_some_and(|j| classes[j]);
                urban::Road {
                    class: f.class,
                    points: f.points,
                    kind: f.surface.surface.kind,
                    regional,
                    eligible: true,
                }
            })
            .collect();
        let votes = urban::resolve(&roads, settings.urban, cover)?;
        drop(roads);
        let mut out = vec![None; self.features.len()];
        for ((i, count), vote) in selected.into_iter().zip(counts).zip(votes) {
            out[i] = Some(self.features[i].ground(vote, count, settings.width_model));
        }
        Ok(out)
    }

    /// Apply after divided road pairing and rural connector corrections.
    /// For independent roads pass the original ground results directly.
    pub fn finish(
        &self,
        ground: &mut [Option<Ground<'a>>],
        model: bool,
        options: bends::Options,
    ) -> Result<(), &'static str> {
        if ground.len() != self.features.len() {
            return Err("ground spec count differs from layer");
        }
        for (f, g) in self.features.iter().zip(ground) {
            let Some(g) = g else { continue };
            let mut shared = g.spec.shared();
            shared.sidewalks(&passes::rules(), f.attributes.sides);
            let sp = &mut g.spec;
            sp.sides = shared.sides;
            let bend = options.adjust(
                sp.road,
                &f.points[..f.first_ring_len],
                sp.width,
                f.mapped(),
                sp.median,
                model.then_some(f.location.region),
            );
            sp.width = bend.width;
            sp.mountain = bend.mountain;
        }
        Ok(())
    }

    /// Bridge and tunnel specs are selected independently of ground spans.
    pub fn structures<T: AsRef<[Correction]>>(
        &self,
        want: &[bool],
        divided: &[Option<Divided>],
        flow: impl FnOnce() -> Result<T, &'static str>,
    ) -> Result<Vec<Option<Spec<'a>>>, &'static str> {
        self.structures_with(want, divided, None, flow)
    }

    /// The bridges among them, each with the room it has beside the next
    /// one-way bridge (Prepared::deck_rooms): a one-way street's deck has
    /// a least width, a tunnel has none.
    pub fn bridges<T: AsRef<[Correction]>>(
        &self,
        want: &[bool],
        divided: &[Option<Divided>],
        rooms: &[f64],
        flow: impl FnOnce() -> Result<T, &'static str>,
    ) -> Result<Vec<Option<Spec<'a>>>, &'static str> {
        self.structures_with(want, divided, Some(rooms), flow)
    }

    /// Every road's width as a structure, whose ranges are not yet known:
    /// a deck by bridge (Prepared::on_bridge), else as a tunnel's.
    pub fn deck_widths<T: AsRef<[Correction]>>(
        &self,
        bridge: &[bool],
        rooms: &[f64],
        flow: impl FnOnce() -> Result<T, &'static str>,
    ) -> Result<Vec<Option<f64>>, &'static str> {
        if bridge.len() != self.features.len() || rooms.len() != bridge.len() {
            return Err("deck count differs from layer");
        }
        let selected: Vec<_> = (self.features.iter().enumerate())
            .filter_map(|(i, f)| f.attributes.eligible.then_some(i))
            .collect();
        let counts = junctions::lane_counts(&self.lanes, &selected, self.segments, flow)?;
        let rules = passes::rules();
        let mut out = vec![None; bridge.len()];
        for (i, lanes) in selected.into_iter().zip(counts) {
            let f = &self.features[i];
            let base = f.base(lanes, f.surface.surface.kind);
            let room = bridge[i].then_some(rooms[i]);
            out[i] = Some(base.structure(&rules, room).0.width);
        }
        Ok(out)
    }

    fn structures_with<T: AsRef<[Correction]>>(
        &self,
        want: &[bool],
        divided: &[Option<Divided>],
        rooms: Option<&[f64]>,
        flow: impl FnOnce() -> Result<T, &'static str>,
    ) -> Result<Vec<Option<Spec<'a>>>, &'static str> {
        if want.len() != self.features.len()
            || divided.len() != want.len()
            || rooms.is_some_and(|r| r.len() != want.len())
        {
            return Err("structure spec count differs from layer");
        }
        let selected: Vec<_> = self
            .features
            .iter()
            .enumerate()
            .filter_map(|(i, f)| (f.attributes.eligible && want[i]).then_some(i))
            .collect();
        let counts = junctions::lane_counts(&self.lanes, &selected, self.segments, flow)?;
        let mut out = vec![None; want.len()];
        for (i, lanes) in selected.into_iter().zip(counts) {
            out[i] = Some(self.features[i].structure(lanes, divided[i], rooms.map(|r| r[i])));
        }
        Ok(out)
    }
}

impl<'a> Spec<'a> {
    /// Pass the provisional cross section directly to terrain grading.
    /// Later street and wall measurements can override walk and street.
    pub fn corridor(self) -> policy::Spec<'a> {
        let kind = match self.road.kind {
            Kind::Paved => "paved",
            Kind::Cobble => "cobble",
            Kind::Gravel => "gravel",
            Kind::Dirt => "dirt",
        };
        policy::Spec {
            oneway: self.road.oneway,
            kmh: self.kmh,
            gap: self.gap,
            link: self.road.link,
            sides: (self.sides >= 0).then_some(self.sides != 3),
            mountain: self.mountain,
            ..policy::Spec::new(self.road.class, kind, self.width, self.road.urban)
        }
    }

    pub fn divided(self) -> Option<Divided> {
        self.median.map(|median| Divided {
            median,
            direction: self.direction,
        })
    }
}

impl regional::Decision {
    pub fn classes(self) -> [bool; 4] {
        surfaces::REGIONAL_CLASSES.map(|c| self.is_unpaved(c))
    }
}

#[cfg(test)]
mod tests {
    use super::super::levels;
    use super::*;
    const SURFACE: surfaces::Row<'static> = surfaces::Row {
        mapped: None,
        surface: Material {
            kind: Kind::Paved,
            token: -1,
        },
        regional: false,
        swedish: None,
        aisle: false,
    };
    const SEGMENT: Segment<'static> = Segment {
        id: "",
        ends: None,
        direction: 0,
        count: None,
        link: false,
        default: None,
        check_ramp: false,
    };
    fn service() -> Feature<'static> {
        Feature {
            class: "service",
            attributes: attributes::Row {
                class: 8,
                road: true,
                unbuilt: false,
                eligible: true,
                eligible_pre: true,
                ring: false,
                good: false,
                sides: 2,
            },
            points: &[[12., 60.], [12.001, 60.]],
            first_ring_len: 2,
            levels: &[],
            geometry: Measurements {
                length: 56.,
                radius: None,
            },
            connectors: 3,
            values: Values {
                width: None,
                oneway: None,
                speed_kmh: Some(70.),
                osm_width: f64::NAN,
                osm_lanes: f64::NAN,
                osm_maxspeed: 30.,
            },
            generated: Generated {
                count: None,
                link: false,
                oneway: None,
            },
            location: Location {
                sweden: true,
                ..Location::default()
            },
            surface: &SURFACE,
        }
    }
    fn no_flow() -> Result<Vec<Correction>, &'static str> {
        panic!("two-way service roads do not need flow")
    }
    #[test]
    fn high_speed_swedish_road_retains_original_cover_vote() {
        let mut slower = service();
        slower.values.speed_kmh = Some(69.);
        let roads = [service(), slower];
        let segments = [SEGMENT; 2];
        let layer = Layer::new(&roads, &segments).unwrap();
        let mut ground = layer
            .ground_before_pairing(
                Settings::default(),
                no_flow,
                || panic!(),
                Some(&mut |p| Ok(vec![true; p.len()])),
            )
            .unwrap();
        layer
            .finish(&mut ground, true, bends::Options::default())
            .unwrap();
        let high = ground[0].unwrap();
        assert!(high.town && !high.spec.road.urban && !high.spec.parking);
        assert_eq!(high.spec.road.kind, Kind::Gravel);
        assert_eq!(high.spec.gap, Some(28.));
        assert_eq!(high.spec.sides, -1);
        let low = ground[1].unwrap().spec;
        assert!(low.road.urban);
        assert_eq!(low.road.kind, Kind::Paved);
        assert_eq!(low.sides, 2);
    }

    #[test]
    fn full_bridge_has_no_ground_and_inherits_divider() {
        let mut elevated = service();
        elevated.levels = &[Span {
            start: 0.,
            end: 1.,
            kind: levels::Kind::Bridge,
        }];
        elevated.values.width = Some(8.);
        let mut excluded = service();
        excluded.attributes.eligible = false;
        let roads = [elevated, excluded];
        let segments = [SEGMENT; 2];
        let layer = Layer::new(&roads, &segments).unwrap();
        let ground = layer
            .ground_before_pairing(Settings::default(), no_flow, || panic!(), None)
            .unwrap();
        assert!(ground.iter().all(Option::is_none));
        let decks = layer
            .structures(
                &[true, true],
                &[
                    Some(Divided {
                        median: 3.,
                        direction: -1,
                    }),
                    None,
                ],
                no_flow,
            )
            .unwrap();
        assert!(decks[1].is_none());
        let deck = decks[0].unwrap();
        assert!(deck.road.oneway && !deck.parking);
        assert_eq!(
            (deck.direction, deck.median, deck.width),
            (-1, Some(3.), 3.5)
        );
        assert_eq!(deck.road.kind, Kind::Paved);
    }

    #[test]
    fn reject_inconsistent_layer_lengths() {
        let mut broken = service();
        broken.first_ring_len = 3;
        assert!(Layer::new(&[broken], &[SEGMENT]).is_err());
        let roads = [service()];
        assert!(Layer::new(&roads, &[]).is_err());
        let segments = [SEGMENT];
        let layer = Layer::new(&roads, &segments).unwrap();
        assert!(layer.structures(&[true], &[], no_flow).is_err());
        assert!(layer
            .finish(&mut [], true, bends::Options::default())
            .is_err());
    }

    fn primary(points: Ring<'static>) -> Feature<'static> {
        Feature {
            class: "primary",
            points,
            location: Location::default(),
            ..service()
        }
    }
    #[test]
    fn spatial_order_cannot_break_an_equal_gap_tie() {
        let roads = [
            primary(&[[0., 0.], [0.001, 0.]]),
            primary(&[[0., 0.0001], [0.001, 0.0001]]),
            primary(&[[0., -0.0001], [0.001, -0.0001]]),
        ];
        let segments = [SEGMENT; 3];
        let layer = Layer::new(&roads, &segments).unwrap();
        for left_hand in [false, true] {
            let pairing = Pairing {
                names: Some(&[0; 3]),
                left_hand,
                ..Pairing::default()
            };
            let result = layer
                .ground(
                    Options {
                        pairing,
                        ..Options::default()
                    },
                    no_flow,
                    || panic!(),
                    None,
                )
                .unwrap();
            let middle = result[0].unwrap().spec;
            assert!(middle.road.oneway);
            let pair = middle.divided().unwrap();
            assert_eq!(pair.direction, if left_hand { -1 } else { 1 });
            assert_eq!(pair.median, 0.0001 * 110540.);
            let corridor = middle.corridor();
            assert!(corridor.oneway && corridor.has_sidewalks());
            assert_eq!(corridor.gap, Some(28.));
            assert_eq!(corridor.width, middle.width);
        }
    }

    #[test]
    fn missing_name_column_and_explicitly_absent_walks() {
        let mut a = primary(&[[0., 0.], [0.001, 0.]]);
        a.attributes.sides = 3;
        let roads = [a, primary(&[[0., 0.0001], [0.001, 0.0001]])];
        let segments = [SEGMENT; 2];
        let layer = Layer::new(&roads, &segments).unwrap();
        let result = layer
            .ground(Options::default(), no_flow, || panic!(), None)
            .unwrap();
        let first = result[0].unwrap().spec;
        assert!(!first.road.oneway && first.divided().is_none());
        assert_eq!(first.corridor().sides, Some(false));
        let pairing = Pairing {
            names: Some(&[0]),
            ..Pairing::default()
        };
        assert!(layer
            .ground(
                Options {
                    pairing,
                    ..Options::default()
                },
                no_flow,
                || panic!(),
                Some(&mut |_| panic!())
            )
            .is_err());
    }
}
