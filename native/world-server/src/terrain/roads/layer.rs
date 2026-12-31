//! Prepare raw map features once for road, deck and tunnel resolution.
//! Input strings, coordinates and independent source rules stay borrowed.
use super::{
    attributes, flow, geometry, lanes,
    levels::{Ring, Span, Tags},
    locations::Location,
    measured, regional, specs, surfaces, urban,
    widths::{self, Lanes, Rule},
};

pub const STYLES: [&str; 14] = [
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "residential",
    "living_street",
    "unclassified",
    "service",
    "track",
    "unknown",
    "raceway",
    "busway",
    "cycleway",
];

pub struct Row<'a> {
    pub id: &'a str,
    /// All rings in source order. For a single line only points and
    /// first_ring_len are needed.
    pub points: Ring<'a>,
    pub first_ring_len: usize,
    pub single: bool,
    pub rings: &'a [Ring<'a>],
    pub subclass: &'a str,
    pub surface: Option<&'a str>,
    pub osm_width: f64,
    pub osm_lanes: f64,
    pub osm_maxspeed: f64,
    pub lane_count: Option<f64>,
    pub lane_tags: Lanes,
    pub pre_split: f64,
    pub lane_parts: &'a [Lanes],
    pub turn_lanes: [Option<&'a str>; 4],
    pub part_keys: &'a [&'a str],
    pub photo: Option<surfaces::Photo>,
}

impl Default for Row<'_> {
    fn default() -> Self {
        Self {
            id: "",
            points: &[],
            first_ring_len: 0,
            single: true,
            rings: &[],
            subclass: "",
            surface: None,
            osm_width: f64::NAN,
            osm_lanes: f64::NAN,
            osm_maxspeed: f64::NAN,
            lane_count: None,
            lane_tags: Lanes {
                total: f64::NAN,
                directions: [f64::NAN; 3],
            },
            pre_split: f64::NAN,
            lane_parts: &[],
            turn_lanes: [None; 4],
            part_keys: &[],
            photo: None,
        }
    }
}

#[derive(Default)]
pub struct Input<'a> {
    pub rows: &'a [Row<'a>],
    pub tags: &'a [Tags<'a>],
    /// Connector counts are taken from connectors when present.
    pub attributes: attributes::Columns<'a>,
    pub values: widths::Rules<'a>,
    pub records: Option<&'a [&'a str]>,
    pub connectors: &'a [Rule<&'a str>],
    pub subclasses: &'a [Rule<&'a str>],
    pub sources: &'a [Rule<&'a str>],
    pub surfaces: &'a [Rule<&'a str>],
}

#[derive(Clone, Copy)]
pub struct Options {
    pub repair: bool,
    pub roundabouts: bool,
    pub regional: bool,
    pub ramps: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            repair: true,
            roundabouts: true,
            regional: true,
            ramps: true,
        }
    }
}

pub struct Prepared<'a> {
    pub(super) input: &'a Input<'a>,
    pub attributes: attributes::Layer,
    pub spans: Vec<Vec<Span>>,
    pub values: Vec<widths::Values>,
    pub generated: Vec<lanes::Generated>,
    pub segments: Vec<flow::Segment<'a>>,
    pub measurements: Vec<geometry::Measurements>,
    pub locations: Vec<Location>,
    pub surfaces: surfaces::Layer<'a>,
}

impl<'a> Input<'a> {
    fn class(&self, i: usize) -> &'a str {
        self.attributes.class.map_or("unknown", |c| c[i])
    }
    /// The location provider can use the host's embedded state index.
    pub fn prepare(
        &'a self,
        options: Options,
        locate: impl FnMut(Ring<'_>) -> Location,
    ) -> Result<Prepared<'a>, &'static str> {
        self.prepare_with(options, locate, |_, local| Ok(local))
    }

    /// Consult a home-cell lane count only for potential width repairs.
    /// The caller can fall back to local evidence for unavailable copies.
    pub fn prepare_with(
        &'a self,
        options: Options,
        mut locate: impl FnMut(Ring<'_>) -> Location,
        mut evidence: impl FnMut(usize, Option<u8>) -> Result<Option<u8>, &'static str>,
    ) -> Result<Prepared<'a>, &'static str> {
        let n = self.rows.len();
        if self.tags.len() != n || self.records.is_some_and(|c| c.len() != n) {
            return Err("road input columns differ in length");
        }
        let mut attributes = self.attributes.resolve(&STYLES, self.tags)?;
        if !self.connectors.is_empty() {
            let mut counts = vec![0; n];
            for rule in self.connectors {
                *counts
                    .get_mut(rule.feature)
                    .ok_or("connector outside road layer")? += 1;
            }
            attributes.connectors = Some(counts);
        }
        let mut spans = Vec::with_capacity(n);
        let mut measurements = Vec::with_capacity(n);
        let mut ways = Vec::with_capacity(n);
        for (i, r) in self.rows.iter().enumerate() {
            if r.single && r.first_ring_len != r.points.len() {
                return Err("single road must contain one complete line");
            }
            let rings = if r.single {
                std::slice::from_ref(&r.points)
            } else {
                if r.rings.first().map_or(0, |p| p.len()) != r.first_ring_len
                    || r.rings.iter().map(|p| p.len()).sum::<usize>() != r.points.len()
                {
                    return Err("ring lengths differ from road coordinates");
                }
                r.rings
            };
            spans.push(self.tags[i].classify(rings));
            measurements.push(geometry::measure(
                attributes.rows[i],
                r.points,
                r.first_ring_len,
                options.roundabouts,
            )?);
            ways.push(lanes::Way {
                class: self.class(i),
                subclass: r.subclass,
                junction: self.attributes.junction.map_or("", |v| v[i]),
                line: r.single.then_some(r.points),
                lane_count: r.lane_count,
                osm_lanes: r.osm_lanes,
                tags: r.lane_tags,
            });
        }
        let origin = self
            .rows
            .iter()
            .find_map(|r| r.points.first().copied())
            .unwrap_or_default();
        let generated = lanes::generate(
            origin,
            &ways,
            self.values.oneway,
            self.subclasses,
            self.connectors,
        )?;
        let numeric: Vec<_> = self
            .rows
            .iter()
            .enumerate()
            .map(|(i, r)| {
                attributes.rows[i].measurements(
                    &STYLES,
                    generated[i].link,
                    r.osm_width,
                    r.osm_lanes,
                    r.osm_maxspeed,
                )
            })
            .collect();
        let widths::Resolved {
            values,
            rejected_osm,
            ..
        } = self.values.resolve(&numeric, options.repair, |i| {
            let r = &self.rows[i];
            evidence(
                i,
                ways[i].width_evidence(generated[i], r.pre_split, r.lane_parts.iter().copied()),
            )
        })?;
        drop(numeric);
        drop(ways);
        let mut segments = Vec::with_capacity(n);
        let mut locations = Vec::with_capacity(n);
        let mut materials = Vec::with_capacity(n);
        for (i, r) in self.rows.iter().enumerate() {
            let class = self.class(i);
            let loc = locate(r.points);
            locations.push(loc);
            segments.push(
                attributes.rows[i].segment(r.id, class, r.points, generated[i], || {
                    flow::RampEvidence {
                        enabled: options.ramps,
                        // The ramp rule sees repaired OSM values before the
                        // narrower 2..40 m range check used for spec widths.
                        has_width: values[i].width.is_some()
                            || (!rejected_osm[i] && r.osm_width.is_finite()),
                        turn_lanes: r.turn_lanes,
                        part_keys: r.part_keys,
                    }
                }),
            );
            materials.push(surfaces::Road {
                class,
                osm: r.surface,
                mapped_lanes: values[i].osm_lanes.is_finite(),
                good: attributes.rows[i].good,
                sweden: loc.sweden,
                photo: r.photo,
            });
        }
        surfaces::correct_merged(&mut materials, self.records, self.sources, self.surfaces)?;
        let surfaces =
            surfaces::resolve(&materials, self.surfaces, self.subclasses, options.regional)?;
        Ok(Prepared {
            input: self,
            attributes,
            spans,
            values,
            generated,
            segments,
            measurements,
            locations,
            surfaces,
        })
    }
}

impl Prepared<'_> {
    pub fn regional_rows(&self) -> Vec<regional::Road<'_>> {
        self.input
            .rows
            .iter()
            .enumerate()
            .map(|(i, r)| regional::Road {
                id: r.id,
                class: self.input.attributes.class.map_or("", |c| c[i]),
                name: self.input.attributes.name.map(|v| v[i]),
                surface: self.surfaces.rows[i].mapped,
                length_m: self.measurements[i].length,
            })
            .collect()
    }

    pub fn regional(&self) -> regional::Decision {
        let rows = self.regional_rows();
        let vote = regional::resolve(&rows, || Ok(Vec::new()));
        let us = self.locations.iter().filter(|l| l.state.is_some()).count();
        if 2 * us > rows.len() {
            vote.in_us(&rows)
        } else {
            vote
        }
    }

    /// A single feature view can serve several spec selections without
    /// copying geometry, recalculating levels or repeating width repair.
    pub fn features(&self) -> Vec<specs::Feature<'_>> {
        self.input
            .rows
            .iter()
            .enumerate()
            .map(|(i, r)| specs::Feature {
                class: self.input.class(i),
                attributes: self.attributes.rows[i],
                points: r.points,
                first_ring_len: r.first_ring_len,
                levels: &self.spans[i],
                geometry: self.measurements[i],
                connectors: self
                    .attributes
                    .connectors
                    .as_ref()
                    .map_or(0, |c| c[i] as usize),
                values: self.values[i],
                generated: self.generated[i],
                location: self.locations[i],
                surface: &self.surfaces.rows[i],
            })
            .collect()
    }

    /// Keep the original ground specs intact for callers that need
    /// unmeasured widths (e.g. bridge reach). Country survey providers
    /// can extend these contexts and use measured::apply directly.
    pub fn measurement_context(&self) -> Result<Vec<measured::Context<'_>>, &'static str> {
        let mut ctx: Vec<_> = self
            .input
            .rows
            .iter()
            .enumerate()
            .map(|(i, r)| measured::Context {
                points: r.points.len(),
                ring: self.attributes.rows[i].ring,
                mapped: self.values[i].width.is_some() || self.values[i].osm_width.is_finite(),
                sidewalk: self.input.attributes.sidewalk.map_or("", |s| s[i]),
                ..Default::default()
            })
            .collect();
        if !self.input.subclasses.is_empty() {
            widths::select(
                &mut vec![usize::MAX; ctx.len()],
                self.input.subclasses,
                &[],
                |i, v| ctx[i].alley = v == "alley",
            )?;
        }
        Ok(ctx)
    }

    pub fn measured<'g>(
        &self,
        ground: &[Option<specs::Ground<'g>>],
        provider: &mut impl measured::Provider,
        width_model: bool,
    ) -> Result<Vec<Option<measured::Section<'g>>>, &'static str> {
        if ground.len() != self.input.rows.len() {
            return Err("measurement ground length differs from layer");
        }
        let ctx = self.measurement_context()?;
        let mut out: Vec<_> = ground.iter().map(|g| g.map(|g| g.spec.into())).collect();
        measured::apply(&mut out, &ctx, provider, width_model)?;
        Ok(out)
    }

    /// Apply indexed building walls without retaining per-road scratch
    /// after this layer. An incomplete cell set is a retryable error.
    pub fn measured_walls<'g>(
        &self,
        ground: &[Option<specs::Ground<'g>>],
        cells: &std::collections::HashMap<(i64, i64), super::walls::Cell<'_>>,
        width_model: bool,
    ) -> Result<Vec<Option<measured::Section<'g>>>, &'static str> {
        let lines: Vec<_> = self.input.rows.iter().map(|r| r.points).collect();
        self.measured(
            ground,
            &mut super::walls::Provider::new(&lines, cells),
            width_model,
        )
    }

    /// Load the selected building cells on demand. A fallback is
    /// flagged even if the resulting width equals the default.
    pub fn measured_cached<'g>(
        &self,
        ground: &[Option<specs::Ground<'g>>],
        cache: &mut super::wall_cache::Cache,
        source: impl FnMut(
            super::wall_cache::Key,
            crate::geodesy::Frame,
        ) -> Result<super::wall_cache::Source, &'static str>,
        width_model: bool,
    ) -> Result<super::wall_cache::Resolution<'g>, &'static str> {
        let lines: Vec<_> = self.input.rows.iter().map(|r| r.points).collect();
        let mut provider = super::walls::Provider::new(&lines, cache.catalog(source));
        let sections = self.measured(ground, &mut provider, width_model)?;
        Ok(super::wall_cache::Resolution {
            sections,
            complete: provider.complete(),
        })
    }

    /// Add this layer in source order, keeping the original lines alive
    /// across blocks. Use the existing level spans or pass refined ones.
    pub fn append_preview<'a>(
        &'a self,
        preview: &mut super::preview::Preview<'a>,
        ground: &[Option<specs::Ground<'_>>],
        refined: Option<&[Vec<Span>]>,
    ) -> Result<(), &'static str> {
        let spans = refined.unwrap_or(&self.spans);
        if ground.len() != self.input.rows.len() || spans.len() != ground.len() {
            return Err("preview columns differ in length");
        }
        preview.append(|preview| {
            for ((row, spec), ranges) in self.input.rows.iter().zip(ground).zip(spans) {
                let Some(g) = spec else { continue };
                let rings = if row.single {
                    std::slice::from_ref(&row.points)
                } else {
                    row.rings
                };
                preview.push(row.id, rings, ranges, &g.spec.corridor())?;
            }
            Ok(())
        })
    }

    /// Isolated layer, e.g. a local map without a cell provider.
    pub fn ground(
        &self,
        options: specs::Options<'_>,
        cover: Option<&mut urban::Cover<'_>>,
    ) -> Result<Vec<Option<specs::Ground<'_>>>, &'static str> {
        self.ground_with(
            options,
            cover,
            || Ok(flow::resolve(&self.segments, Vec::new, 8)),
            || Ok(self.regional().classes()),
        )
    }

    /// Multi-cell callers can share home corrections and neighbouring
    /// votes with subsequent bridge, tunnel and adjacent cell requests.
    pub fn ground_with<T: AsRef<[flow::Correction]>>(
        &self,
        options: specs::Options<'_>,
        cover: Option<&mut urban::Cover<'_>>,
        solve: impl FnOnce() -> Result<T, &'static str>,
        regional: impl FnOnce() -> Result<[bool; 4], &'static str>,
    ) -> Result<Vec<Option<specs::Ground<'_>>>, &'static str> {
        let features = self.features();
        let layer = specs::Layer::new(&features, &self.segments)?;
        let pairing = specs::Pairing {
            names: self.attributes.names.as_deref(),
            ..options.pairing
        };
        layer.ground(
            specs::Options { pairing, ..options },
            solve,
            regional,
            cover,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::super::levels::Kind;
    use super::*;
    fn row(id: &str) -> Row<'_> {
        Row {
            id,
            points: &[[-75., 37.], [-74.999, 37.]],
            first_ring_len: 2,
            ..Row::default()
        }
    }
    fn locate(_: Ring<'_>) -> Location {
        Location::default()
    }

    #[test]
    fn raw_levels_and_sidewalks_feed_ground_and_decks() {
        let rows = [row("bridge"), row("path"), row("cycle")];
        let tags = [
            Tags {
                flags: &[(0., 1., "is_bridge")],
                ..Tags::default()
            },
            Tags::default(),
            Tags::default(),
        ];
        let input = Input {
            rows: &rows,
            tags: &tags,
            attributes: attributes::Columns {
                class: Some(&["primary", "cycleway", "cycleway"]),
                sidewalk: Some(&["", "no", "left"]),
                ..Default::default()
            },
            ..Input::default()
        };
        let p = input.prepare(Options::default(), locate).unwrap();
        assert_eq!(p.spans[0][0].kind, Kind::Bridge);
        let ground = p.ground(specs::Options::default(), None).unwrap();
        assert!(ground[0].is_none() && ground[1].is_none());
        let mut preview = super::super::preview::Preview::default();
        assert!(p.append_preview(&mut preview, &ground, Some(&[])).is_err());
        assert!(preview.is_empty());
        p.append_preview(&mut preview, &ground, None).unwrap();
        assert!(!preview.is_empty());
        let cycle = ground[2].unwrap().spec;
        assert_eq!(cycle.corridor().sides, Some(true));
        let f = p.features();
        let l = specs::Layer::new(&f, &p.segments).unwrap();
        let decks = l
            .structures(&[true, false, false], &[None; 3], || {
                Ok(Vec::<flow::Correction>::new())
            })
            .unwrap();
        assert_eq!(decks[0].unwrap().road.class, "primary");
    }

    #[test]
    fn untagged_roads_overrule_the_gravel_vote_in_the_us_only() {
        let ids: Vec<_> = (0..13).map(|i| i.to_string()).collect();
        let mut rows: Vec<_> = ids.iter().map(|id| row(id)).collect();
        for (i, r) in rows.iter_mut().enumerate() {
            r.points = &[[-83.8, 31.2], [-83.78, 31.2]];
            r.surface = (i < 3).then_some("gravel");
        }
        let tags = [Tags::default(); 13];
        let classes = ["residential"; 13];
        let mut input = Input {
            rows: &rows,
            tags: &tags,
            ..Input::default()
        };
        // Without classes nothing votes.
        let vote = |input: &Input<'_>, states| {
            let mut i = 0;
            let layer = input.prepare(Options::default(), |_| {
                i += 1;
                Location {
                    state: (i <= states).then_some(*b"GA"),
                    ..Location::default()
                }
            });
            layer.unwrap().regional().is_unpaved("residential")
        };
        assert!(!vote(&input, 0));
        input.attributes.class = Some(&classes);
        assert!(vote(&input, 6));
        assert!(!vote(&input, 7));
    }

    #[test]
    fn retry_stand_in_buildings_before_retaining_a_layer() {
        use super::super::wall_cache::{Cache, Source};
        let rows = [row("road")];
        let input = Input {
            rows: &rows,
            tags: &[Tags::default()],
            attributes: attributes::Columns {
                class: Some(&["residential"]),
                ..Default::default()
            },
            ..Input::default()
        };
        let p = input.prepare(Options::default(), locate).unwrap();
        let ground = p.ground(specs::Options::default(), None).unwrap();
        let mut cache = Cache::new(None, 8, 8192);
        let result = p
            .measured_cached(
                &ground,
                &mut cache,
                |_, _| Ok(Source::Fallback(vec![])),
                true,
            )
            .unwrap();
        assert!(!result.complete && cache.is_empty());
        let result = p
            .measured_cached(
                &ground,
                &mut cache,
                |_, _| Ok(Source::Complete(vec![])),
                true,
            )
            .unwrap();
        assert!(result.complete && result.sections[0].is_some());
        assert!(
            p.measured_cached(&ground, &mut cache, |_, _| panic!(), true)
                .unwrap()
                .complete
        );
    }

    #[test]
    fn a_raw_osm_width_suppresses_ramp_repair_even_when_out_of_range() {
        let rows = [Row {
            osm_lanes: 3.,
            osm_width: 1.5,
            subclass: "link",
            ..row("exit")
        }];
        let input = Input {
            rows: &rows,
            tags: &[Tags::default()],
            attributes: attributes::Columns {
                class: Some(&["motorway"]),
                ..Default::default()
            },
            values: widths::Rules {
                oneway: &[Rule {
                    feature: 0,
                    start: 0.,
                    end: 1.,
                    value: 1.,
                }],
                ..Default::default()
            },
            ..Input::default()
        };
        let p = input
            .prepare_with(Options::default(), locate, |_, _| panic!())
            .unwrap();
        assert_eq!(p.generated[0].count, Some(3));
        assert!(p.segments[0].link && !p.segments[0].check_ramp);
        assert!(p.values[0].osm_width.is_nan());
    }

    #[test]
    fn width_repair_can_use_home_copy_and_propagates_errors() {
        let rows = [Row {
            osm_lanes: 2.,
            osm_width: 35.,
            ..row("test")
        }];
        let input = Input {
            rows: &rows,
            tags: &[Tags::default()],
            attributes: attributes::Columns {
                class: Some(&["primary"]),
                ..Default::default()
            },
            ..Input::default()
        };
        let p = input.prepare_with(Options::default(), locate, |i, local| {
            assert_eq!((i, local), (0, Some(2)));
            Err("no home cell")
        });
        assert!(matches!(p, Err("no home cell")));
    }

    #[test]
    fn invalid_geometry_and_inconsistent_columns_fail_before_state_lookup() {
        let rows = [Row {
            first_ring_len: 4,
            ..row("bad")
        }];
        let mut input = Input {
            rows: &rows,
            ..Input::default()
        };
        assert!(input.prepare(Options::default(), |_| panic!()).is_err());
        let tags = [Tags::default()];
        input.tags = &tags;
        assert!(input.prepare(Options::default(), |_| panic!()).is_err());
    }
}
