//! Where a road's bridges and tunnels really begin and end, and how wide a
//! one-way bridge is at least. The rules for the ranges are the Python
//! server's own; here a prepared layer becomes theirs.
//!
//! One map cell, without lidar. Not here yet: the bridges between lidar
//! stretches, the separations found in the elevation, tunnel ends met in a
//! neighbour cell, the home cell's answer for a road's other copies, the
//! deck widths of India's own rules, and the map's plain ranges that the
//! road system rewrite takes instead (BNE_ROADSYS=surface).
use super::{
    dimensions::formulas::{F_PARK, F_PRIMARY},
    layer::Prepared,
    levels::{ranges, Interval, Kind, Ring, Span, MIN_PART},
    passes, Bounds,
};

#[rustfmt::skip]
#[allow(dead_code)]
#[path = "../../../../earthfast/src/levelrules/core.rs"]
mod rules;
#[rustfmt::skip]
#[allow(dead_code)]
#[path = "../../../../earthfast/src/levelrules/meet.rs"]
mod meet;

/// ONEWAY_DECK_M, ONEWAY_DECK_TERTIARY_M: no deck is widened past these.
const WIDEST_LEAST: f64 = 7.;
/// Nearer than this it is the same road's line, its next piece.
const APART_M: f64 = 0.5;
const SAMPLE_M: f64 = 5.;

/// roads._level_prm, and with it the rule that a tunnel's joint beside a ramp
/// stays a portal (roads.RAMP_JOINTS). cell: the map cell of the layer; not
/// known, no tunnel is held to go on past it.
fn constants(cell: Option<Bounds>) -> [f64; 25] {
    let skew = [1., 1.5, 6., 30., libm::sin(20f64.to_radians()), 0.75];
    let gaps = [1., 60., 1.5, 0.75, 30., MIN_PART];
    let tunnels = [3., 0.35, 10., 30., 2., 60., 8.];
    let mut out = [0.; 25];
    out[..6].copy_from_slice(&skew);
    out[6..12].copy_from_slice(&gaps);
    out[12..19].copy_from_slice(&tunnels);
    // Lidar stretches are allowed; the next one stays 0: only the map's plain
    // ranges have end nodes.
    out[19] = 1.;
    let cell = cell.map_or([f64::NAN; 4], |c| [c.west, c.south, c.east, c.north]);
    out[21..].copy_from_slice(&cell);
    out
}

/// A neighbour cell's layer, asked only by the roads that reach its cell.
#[derive(Clone, Copy)]
pub struct Neighbour<'a> {
    pub layer: &'a Prepared<'a>,
    pub cell: Bounds,
}

fn bounds(points: Ring<'_>) -> Option<Bounds> {
    let &[x, y] = points.first()?;
    let mut b = Bounds {
        west: x,
        east: x,
        south: y,
        north: y,
    };
    for &[x, y] in points {
        if !x.is_finite() || !y.is_finite() {
            return None;
        }
        b.west = b.west.min(x);
        b.east = b.east.max(x);
        b.south = b.south.min(y);
        b.north = b.north.max(y);
    }
    Some(b)
}

struct Segment {
    from: [f64; 2],
    along: [f64; 2],
    length: f64,
}

fn segments(points: Ring<'_>, [lon, lat]: [f64; 2]) -> Vec<Segment> {
    let kx = 111320. * libm::cos(lat.to_radians());
    let m: Vec<_> = (points.iter())
        .map(|p| [(p[0] - lon) * kx, (p[1] - lat) * 110540.])
        .collect();
    m.windows(2)
        .filter_map(|w| {
            let (x, y) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
            let length = (x * x + y * y).sqrt();
            (length > 1e-6).then(|| Segment {
                from: w[0],
                along: [x / length, y / length],
                length,
            })
        })
        .collect()
}

/// numpy.linspace, value by value.
fn linspace(from: f64, to: f64, n: usize) -> impl Iterator<Item = f64> {
    let (div, delta) = ((n - 1) as f64, to - from);
    let step = delta / div;
    (0..n).map(move |i| {
        if i == n - 1 {
            to
        } else if step == 0. {
            i as f64 / div * delta + from
        } else {
            i as f64 * step + from
        }
    })
}

/// The least distance in metres from the line's own bridges (all of it
/// without any) to the other line, where that runs beside it and parallel;
/// limit where that is no less. In metres round the line's own first point,
/// so every map cell finds the same.
fn distance(line: Ring<'_>, bridges: &[Interval], other: Ring<'_>, limit: f64) -> f64 {
    let Some(&origin) = line.first() else {
        return limit;
    };
    let (a, b) = (segments(line, origin), segments(other, origin));
    if a.is_empty() || b.is_empty() {
        return limit;
    }
    let mut arc = vec![0.];
    for s in &a {
        arc.push(arc[arc.len() - 1] + s.length);
    }
    let total = arc[a.len()];
    let parallel = libm::cos(25f64.to_radians());
    let bridges = if bridges.is_empty() {
        &[(0., 1.)]
    } else {
        bridges
    };
    let mut least = limit;
    for &(u, v) in bridges {
        let steps = ((v - u) * total / SAMPLE_M).ceil().max(1.) as usize;
        for at in linspace(u * total, v * total, steps + 1) {
            let k = arc.partition_point(|&s| s <= at).clamp(1, a.len()) - 1;
            let on = &a[k];
            let p: [f64; 2] = std::array::from_fn(|c| on.from[c] + on.along[c] * (at - arc[k]));
            let (mut d, mut near, mut far) = (f64::INFINITY, 0, 0.);
            for (j, s) in b.iter().enumerate() {
                let r = [p[0] - s.from[0], p[1] - s.from[1]];
                let along = r[0] * s.along[0] + r[1] * s.along[1];
                let held = along.max(0.).min(s.length);
                let (x, y) = (r[0] - held * s.along[0], r[1] - held * s.along[1]);
                let e = (x * x + y * y).sqrt();
                if e < d {
                    (d, near, far) = (e, j, along);
                }
            }
            let s = &b[near];
            let past = near == 0 && far < 0. || near == b.len() - 1 && far > s.length;
            let turn = (on.along[0] * s.along[0] + on.along[1] * s.along[1]).abs();
            if !past && turn >= parallel && d >= APART_M {
                least = least.min(d);
            }
        }
    }
    least
}

impl Prepared<'_> {
    /// Does the map give the road a bridge?
    pub fn on_bridge(&self) -> Vec<bool> {
        (self.spans.iter())
            .map(|s| s.iter().any(|s| s.kind == Kind::Bridge))
            .collect()
    }

    /// The room each road's bridge has beside the nearest parallel one-way
    /// bridge, in metres; infinite without one. The two sides of a street
    /// a few metres apart must not be widened into each other.
    pub fn deck_rooms(&self, neighbours: &[Neighbour<'_>]) -> Vec<f64> {
        let rows = self.input.rows;
        let mut room = vec![f64::INFINITY; rows.len()];
        let widths = passes::rules().widths;
        let class = |i: usize| self.input.attributes.class.map_or("unknown", |c| c[i]);
        let mut roads = Vec::new();
        for (i, v) in self.values.iter().enumerate() {
            if !self.attributes.rows[i].eligible
                || v.oneway.is_none()
                || self.generated[i].link
                || v.width.is_some_and(|w| (1. ..=40.).contains(&w))
                || v.osm_width.is_finite()
                || !widths.has(widths.class_of(class(i)), F_PARK | F_PRIMARY)
            {
                continue;
            }
            let Some(mut b) = bounds(rows[i].points) else {
                continue;
            };
            let lat = 1.2 * WIDEST_LEAST / 110540.;
            let lon = lat / libm::cos(b.south.to_radians()).max(0.01);
            b.west -= lon;
            b.east += lon;
            b.south -= lat;
            b.north += lat;
            roads.push((i, b));
        }
        if roads.is_empty() {
            return room;
        }
        let here = std::iter::once((self, None));
        let there = neighbours.iter().map(|n| (n.layer, Some(n.cell)));
        for (layer, cell) in here.chain(there) {
            for (j, bridged) in layer.on_bridge().into_iter().enumerate() {
                // A path beside it is not drawn as a road's bridge.
                let drawn = layer.attributes.rows[j].eligible_pre;
                if !bridged || layer.values[j].oneway.is_none() || !drawn {
                    continue;
                }
                let other = &layer.input.rows[j];
                let Some(beside) = bounds(other.points) else {
                    continue;
                };
                for &(i, b) in &roads {
                    if cell.is_some_and(|c| !c.meets(b))
                        || !b.meets(beside)
                        || rows[i].id == other.id
                    {
                        continue;
                    }
                    let own: Vec<_> = (self.spans[i].iter())
                        .filter(|s| s.kind == Kind::Bridge)
                        .map(|s| (s.start, s.end))
                        .collect();
                    let d = distance(rows[i].points, &own, other.points, WIDEST_LEAST);
                    if d < WIDEST_LEAST {
                        room[i] = room[i].min(d);
                    }
                }
            }
        }
        room
    }

    /// Each road's bridges and tunnels: bridges go on past the roads that
    /// cross under them, short gaps between two decks are closed and tunnel
    /// ends keep clear of the roads over them.
    ///
    /// ground: the width of every road drawn on the ground, from the map
    /// alone (no land cover, no measured widths, right-hand traffic): the
    /// ranges must not depend on what else has loaded. decks: every road's
    /// width as a structure (specs::Layer::deck_widths). cell: the map cell
    /// the layer is of.
    pub fn level_spans(
        &self,
        cell: Option<Bounds>,
        ground: &[Option<f64>],
        decks: &[Option<f64>],
    ) -> Result<Vec<Vec<Span>>, String> {
        let rows = self.input.rows;
        let n = rows.len();
        if ground.len() != n || decks.len() != n {
            return Err("level widths differ from layer".into());
        }
        if self.spans.iter().all(|s| s.is_empty()) {
            return Ok(self.spans.clone());
        }
        let mut geo = rules::Geo {
            ll: Vec::with_capacity(rows.iter().map(|r| r.points.len()).sum()),
            co: vec![0],
            ro: Vec::with_capacity(n + 1),
            po: Vec::with_capacity(n + 1),
        };
        geo.ro.push(0);
        geo.po.push(0);
        for r in rows {
            geo.ll.extend_from_slice(r.points);
            let whole = [r.points];
            for ring in if r.single { &whole } else { r.rings } {
                geo.co.push(geo.co[geo.co.len() - 1] + ring.len());
            }
            // A road without a line has no part, or it would take the next's.
            if geo.co.len() - 1 > geo.ro[geo.ro.len() - 1] {
                geo.ro.push(geo.co.len() - 1);
            }
            geo.po.push(geo.ro.len() - 1);
        }
        let raw: Vec<Vec<ranges::R>> = (self.spans.iter())
            .map(|s| s.iter().map(|&s| range_of(s)).collect())
            .collect();
        let all: Vec<_> = (0..n).collect();
        let width = |w: &[Option<f64>]| w.iter().map(|w| w.unwrap_or(f64::NAN)).collect::<Vec<_>>();
        let (spec_w, sw) = (width(ground), width(decks));
        let classes = self.classes(ground)?;
        let widths = rules::Widths {
            spec: &classes,
            spec_w: &spec_w,
            sk: &(decks.iter())
                .map(|w| if w.is_some() { 2 } else { 1 })
                .collect::<Vec<_>>(),
            sw: &sw,
        };
        let level = rules::Level::new(geo, raw.clone());
        let prm = rules::Prm::new(&constants(cell))?;
        let first = rules::STEP_SKEW | rules::STEP_GAPS;
        let made = level.rules(&widths, &all, raw, &[], first, &prm)?;
        // Once more, as after the lidar's stretches.
        let made = level.rules(&widths, &all, made, &[], rules::STEP_GAPS, &prm)?;
        Ok((made.into_iter())
            .map(|r| r.into_iter().map(span_of).collect())
            .collect())
    }

    /// 0 for a road that is not drawn on the ground, else its class's number
    /// from 1 on (roads._spec_classes). The rules ask only whether there is
    /// one and whether two are the same.
    fn classes(&self, ground: &[Option<f64>]) -> Result<Vec<u8>, String> {
        let mut names: Vec<&str> = Vec::new();
        (ground.iter().enumerate())
            .map(|(i, width)| {
                if width.is_none() {
                    return Ok(0);
                }
                let class = self.input.attributes.class.map_or("unknown", |c| c[i]);
                let at = names.iter().position(|&n| n == class);
                let at = at.unwrap_or_else(|| {
                    names.push(class);
                    names.len() - 1
                });
                // Never: only the few classes that have a style are drawn.
                u8::try_from(at + 1).map_err(|_| "more than 255 road classes".into())
            })
            .collect()
    }
}

fn range_of(s: Span) -> ranges::R {
    let kind = match s.kind {
        Kind::Bridge => ranges::BRIDGE,
        Kind::Tunnel => ranges::TUNNEL,
        Kind::Ground => 0,
    };
    (s.start, s.end, kind)
}

fn span_of((start, end, kind): ranges::R) -> Span {
    let kind = match kind {
        ranges::BRIDGE => Kind::Bridge,
        ranges::TUNNEL => Kind::Tunnel,
        _ => Kind::Ground,
    };
    Span { start, end, kind }
}

#[cfg(test)]
mod tests {
    use super::super::{
        attributes, flow::Correction, layer::*, levels::Tags, locations::Location, specs,
        widths::Rule,
    };
    use super::*;

    /// Metres east and north of a place in Baltimore.
    fn line(points: &[[f64; 2]]) -> Vec<[f64; 2]> {
        (points.iter())
            .map(|p| [-76.6 + p[0] / 86000., 39.3 + p[1] / 111320.])
            .collect()
    }

    struct Map<'a> {
        rows: Vec<Row<'a>>,
        class: Vec<&'a str>,
        tags: Vec<Tags<'a>>,
        oneway: Vec<Rule<f64>>,
    }

    impl<'a> Map<'a> {
        fn new(roads: &'a [(&'a str, Vec<[f64; 2]>, Levels<'a>)], oneway: &[usize]) -> Self {
            const ID: [&str; 4] = ["a", "b", "c", "d"];
            let row = |(i, r): (usize, &'a (&str, Vec<[f64; 2]>, _))| Row {
                id: ID[i],
                points: &r.1,
                first_ring_len: r.1.len(),
                ..Row::default()
            };
            Self {
                rows: roads.iter().enumerate().map(row).collect(),
                class: roads.iter().map(|r| r.0).collect(),
                tags: (roads.iter())
                    .map(|r| Tags {
                        levels: r.2,
                        ..Tags::default()
                    })
                    .collect(),
                oneway: (oneway.iter())
                    .map(|&feature| Rule {
                        feature,
                        start: 0.,
                        end: 1.,
                        value: 1.,
                    })
                    .collect(),
            }
        }
        fn input(&'a self) -> Input<'a> {
            let mut input = Input {
                rows: &self.rows,
                tags: &self.tags,
                attributes: attributes::Columns {
                    class: Some(&self.class),
                    ..Default::default()
                },
                ..Input::default()
            };
            input.values.oneway = &self.oneway;
            input
        }
    }
    type Levels<'a> = &'a [(f64, f64, &'a str)];
    const DECK: Levels<'static> = &[(0., 1., "1")];

    fn prepare<'a>(input: &'a Input<'a>) -> Prepared<'a> {
        let prepared = input.prepare(Options::default(), |_| Location::default());
        prepared.unwrap()
    }
    fn decks(p: &Prepared<'_>, rooms: &[f64]) -> Vec<Option<f64>> {
        let features = p.features();
        let layer = specs::Layer::new(&features, &p.segments).unwrap();
        let none = || Ok(vec![Correction::default(); rooms.len()]);
        layer.deck_widths(&p.on_bridge(), rooms, none).unwrap()
    }

    #[test]
    fn a_one_way_bridge_has_room_for_a_lane_and_shoulders() {
        // The Python server's own numbers, as all below.
        for (gap, rooms, wide) in [
            (3., [3.0050580554882176, 3.0049809304999924], [4., 4.]),
            (
                5.,
                [5.008430092888427, 5.008301551241375],
                [5.008430092888427, 5.008301551241375],
            ),
            (12., [f64::INFINITY; 2], [7., 7.]),
        ] {
            let roads = [
                ("tertiary", line(&[[0., -100.], [0., 100.]]), DECK),
                ("tertiary", line(&[[gap, 100.], [gap, -100.]]), DECK),
            ];
            let map = Map::new(&roads, &[0, 1]);
            let input = map.input();
            let p = prepare(&input);
            let got = p.deck_rooms(&[]);
            assert_eq!(got, rooms, "{gap} m apart");
            assert_eq!(decks(&p, &got), wide.map(Some));
            // A tunnel has no least width, nor has a road on the ground.
            let features = p.features();
            let layer = specs::Layer::new(&features, &p.segments).unwrap();
            let none = || Ok(vec![Correction::default(); 2]);
            let ground = layer.deck_widths(&[false; 2], &got, none).unwrap();
            assert_eq!(ground, [Some(4.); 2]);
            let tunnels = layer.structures(&[true; 2], &[None; 2], none).unwrap();
            assert_eq!(tunnels[0].unwrap().width, 4.);
            let bridges = layer.bridges(&[true; 2], &[None; 2], &got, none).unwrap();
            assert_eq!(bridges[0].unwrap().width, wide[0]);
            assert!(layer.bridges(&[true; 2], &[None; 2], &[7.], none).is_err());
        }
    }

    #[test]
    fn the_room_is_that_of_the_narrowest_place() {
        for (own, beside, room) in [
            (
                [[-100., 0.], [100., 0.]],
                &[[100., 5.], [-100., 5.]][..],
                [4.964965863792088; 2],
            ),
            (
                [[0., -100.], [0., 100.]],
                &[[9., -100.], [4., 0.], [9., 100.]],
                [4.006744073576225, 4.0067440735762245],
            ),
        ] {
            let roads = [
                ("tertiary", line(&own), DECK),
                ("tertiary", line(beside), DECK),
            ];
            let map = Map::new(&roads, &[0, 1]);
            let input = map.input();
            assert_eq!(prepare(&input).deck_rooms(&[]), room);
        }
    }

    #[test]
    fn only_another_one_way_bridge_beside_it_takes_room() {
        let own = line(&[[0., -100.], [0., 100.]]);
        let beside = [[5., 100.], [5., -100.]];
        for (other, levels, oneway, what) in [
            (beside, &[][..], &[0, 1][..], "a road on the ground"),
            (beside, DECK, &[0], "a two-way road's bridge"),
            (beside, DECK, &[1], "a one-way bridge by a two-way one"),
            (
                [[0., 300.], [0., 100.]],
                DECK,
                &[0, 1],
                "its own next piece",
            ),
            ([[5., 400.], [5., 103.]], DECK, &[0, 1], "one further on"),
            (
                [[5., 103.], [5., 400.]],
                DECK,
                &[0, 1],
                "one that begins further on",
            ),
            (
                [[-50., -50.], [50., 50.]],
                DECK,
                &[0, 1],
                "one that crosses it",
            ),
        ] {
            let roads = [
                ("tertiary", own.clone(), DECK),
                ("tertiary", line(&other), levels),
            ];
            let map = Map::new(&roads, oneway);
            let input = map.input();
            assert_eq!(prepare(&input).deck_rooms(&[])[0], f64::INFINITY, "{what}");
        }
    }

    #[test]
    fn only_a_bridge_drawn_as_a_road_takes_room() {
        let own = line(&[[0., -100.], [0., 100.]]);
        for (class, subtype, highway, room) in [
            ("service", "road", "service", 5.008430092888427),
            ("path", "road", "path", f64::INFINITY),
            ("service", "rail", "service", f64::INFINITY),
            ("service", "road", "construction", f64::INFINITY),
        ] {
            let roads = [
                ("tertiary", own.clone(), DECK),
                (class, line(&[[5., 100.], [5., -100.]]), DECK),
            ];
            let map = Map::new(&roads, &[0, 1]);
            let mut input = map.input();
            let (subtypes, highways) = (["road", subtype], ["tertiary", highway]);
            input.attributes.subtype = Some(&subtypes);
            input.attributes.highway = Some(&highways);
            let p = prepare(&input);
            assert_eq!(p.deck_rooms(&[])[0], room, "{class} {subtype} {highway}");
        }
    }

    #[test]
    fn a_bridge_whose_width_is_known_needs_no_room() {
        let roads = [
            ("tertiary", line(&[[0., -100.], [0., 100.]]), DECK),
            ("tertiary", line(&[[5., 100.], [5., -100.]]), DECK),
        ];
        let map = Map::new(&roads, &[0, 1]);
        let input = map.input();
        let room = |width: Option<f64>, osm: f64, link: bool| {
            let mut p = prepare(&input);
            p.values[0].width = width;
            p.values[0].osm_width = osm;
            p.generated[0].link = link;
            p.deck_rooms(&[])[0]
        };
        let beside = 5.008430092888427;
        assert_eq!(room(None, f64::NAN, false), beside);
        assert_eq!(room(Some(4.), f64::NAN, false), f64::INFINITY);
        // Not a width: as if the map had none.
        assert_eq!(room(Some(0.5), f64::NAN, false), beside);
        assert_eq!(room(None, 4., false), f64::INFINITY);
        assert_eq!(room(None, f64::NAN, true), f64::INFINITY);
    }

    #[test]
    fn a_bridge_in_the_next_cell_takes_room_where_the_road_reaches_it() {
        let west = [("tertiary", line(&[[0., -100.], [0., 100.]]), DECK)];
        let east = [("tertiary", line(&[[5., 100.], [5., -100.]]), DECK)];
        let (west, east) = (Map::new(&west, &[0]), Map::new(&east, &[0]));
        let mut east = east;
        let cell = |from: f64| Bounds {
            west: -76.6 + from / 86000.,
            east: -76.5,
            south: 39.2,
            north: 39.4,
        };
        let input = west.input();
        let p = prepare(&input);
        for (id, from, room) in [
            ("b", 3., 5.008430092888427),
            ("b", 30., f64::INFINITY), // no road here reaches that cell
            ("a", 3., f64::INFINITY),  // its own copy there
        ] {
            east.rows[0].id = id;
            let input = east.input();
            let (layer, cell) = (&prepare(&input), cell(from));
            assert_eq!(p.deck_rooms(&[Neighbour { layer, cell }]), [room]);
        }
    }

    /// The ranges of every road, by the widths the map alone gives them.
    fn all_spans(map: &Map<'_>) -> Vec<Vec<Span>> {
        spans_in(None, map)
    }
    fn spans_in(cell: Option<Bounds>, map: &Map<'_>) -> Vec<Vec<Span>> {
        let input = map.input();
        let p = prepare(&input);
        let decks = decks(&p, &p.deck_rooms(&[]));
        let ground: Vec<_> = (p.ground(specs::Options::default(), None).unwrap().iter())
            .map(|g| g.map(|g| g.spec.width))
            .collect();
        assert!(p.level_spans(cell, &ground[1..], &decks).is_err());
        p.level_spans(cell, &ground, &decks).unwrap()
    }
    fn spans(
        first: &[[f64; 2]],
        levels: Levels<'_>,
        class: &str,
        second: &[[f64; 2]],
    ) -> Vec<Span> {
        let roads = [
            ("secondary", line(first), levels),
            (class, line(second), &[][..]),
        ];
        let mut got = all_spans(&Map::new(&roads, &[]));
        assert!(got.pop().unwrap().is_empty());
        got.pop().unwrap()
    }
    fn span(start: f64, end: f64, kind: Kind) -> Span {
        Span { start, end, kind }
    }

    #[test]
    fn a_bridge_goes_on_past_the_road_under_it() {
        let own = [[-100., 0.], [100., 0.]];
        let under = [[8., -80.], [-8., 80.]];
        let got = spans(&own, &[(0.484375, 0.53125, "1")], "primary", &under);
        assert_eq!(
            got,
            [span(0.43529215650562353, 0.5647078434943763, Kind::Bridge)]
        );
    }

    #[test]
    fn a_short_gap_between_two_decks_is_deck_unless_a_road_joins_there() {
        let decks = &[(0.25, 0.4375, "1"), (0.5625, 0.8125, "1")];
        let away = [[0., 60.], [0., 200.]];
        let own = [[-200., 0.], [200., 0.]];
        let got = spans(&own, decks, "residential", &away);
        assert_eq!(got, [span(0.25, 0.8125, Kind::Bridge)]);
        let own = [[-200., 0.], [0., 0.], [200., 0.]];
        let got = spans(&own, decks, "residential", &[[0., 0.], [0., 200.]]);
        let kept = [
            span(0.25, 0.4375, Kind::Bridge),
            span(0.5625, 0.8125, Kind::Bridge),
        ];
        assert_eq!(got, kept);
    }

    #[test]
    fn a_tunnel_begins_clear_of_the_road_over_its_end() {
        let own = [[-100., 0.], [100., 0.]];
        let over = [[-22., -80.], [-22., 80.]];
        let got = spans(&own, &[(0.40625, 0.6875, "-1")], "primary", &over);
        assert_eq!(got, [span(0.35006681478869905, 0.6875, Kind::Tunnel)]);
    }

    #[test]
    fn two_roads_that_meet_are_one_way_for_their_decks() {
        // A short gap at the first one's end, closed by the next one's deck.
        let west = (
            "secondary",
            line(&[[-200., 0.], [0., 0.]]),
            &[(0.25, 0.9375, "1")][..],
        );
        let east = (
            "secondary",
            line(&[[0., 0.], [200., 0.]]),
            &[(0., 0.5, "1")][..],
        );
        let bridge = |a, b| vec![span(a, b, Kind::Bridge)];
        let roads = [west.clone(), east.clone()];
        let got = all_spans(&Map::new(&roads, &[]));
        assert_eq!(got, [bridge(0.25, 1.), bridge(0., 0.5)]);
        // A road without a line between them in the list changes nothing.
        let roads = [west, ("secondary", Vec::new(), &[][..]), east];
        let mut map = Map::new(&roads, &[]);
        map.rows[1].single = false;
        let got = all_spans(&map);
        assert_eq!(got, [bridge(0.25, 1.), vec![], bridge(0., 0.5)]);
        // Nor does one at the end of the list.
        map.rows.swap(1, 2);
        map.tags.swap(1, 2);
        let got = all_spans(&map);
        assert_eq!(got, [bridge(0.25, 1.), bridge(0., 0.5), vec![]]);
        // A bridge that must go on past its road's end goes on onto the next.
        let roads = [
            (
                "secondary",
                line(&[[-100., 0.], [0., 0.]]),
                &[(0.875, 1., "1")][..],
            ),
            ("secondary", line(&[[0., 0.], [100., 0.]]), &[]),
            ("primary", line(&[[-3., -80.], [-3., 80.]]), &[]),
        ];
        let got = all_spans(&Map::new(&roads, &[]));
        assert_eq!(
            got,
            [
                bridge(0.8452087962133558, 1.0),
                bridge(0.0, 0.09479120378933284),
                vec![]
            ]
        );
    }

    #[test]
    fn a_tunnels_joint_beside_a_ramp_of_its_class_stays_a_portal() {
        const TO_JOINT: Levels<'_> = &[(0.5, 1., "-1")];
        const WHOLE: Levels<'_> = &[(0., 1., "-1")];
        const PIECE: f64 = 0.3f32 as f64;
        let tunnel = |a, b| vec![span(a, b, Kind::Tunnel)];
        // A tunnel up to a joint at 0 and its last piece from there to a
        // portal at 90 m. The joint lies in the lanes of a road along both,
        // which a ramp beside the last piece leaves.
        let roads = |from: f64, levels, ramp| {
            [
                ("motorway", line(&[[from, 0.], [0., 0.]]), levels),
                (
                    "motorway",
                    line(&[[0., 0.], [300., 0.]]),
                    &[(0., PIECE, "-1")][..],
                ),
                ("motorway", line(&[[-60., -4.], [10., -4.]]), &[]),
                (
                    ramp,
                    line(&[[10., -4.], [60., -5.], [90., -9.], [250., -40.]]),
                    &[],
                ),
            ]
        };
        let ends = |cell, roads: &[(&str, Vec<[f64; 2]>, Levels<'_>)]| {
            let mut got = spans_in(cell, &Map::new(roads, &[]));
            assert!(got.iter().skip(2).all(|s| s.is_empty()));
            got.truncate(2);
            got
        };
        // The piece as the map has it, and with its joint a portal.
        let (held, open) = (tunnel(0., PIECE), tunnel(0.19966592606159506, PIECE));
        let got = ends(None, &roads(-400., TO_JOINT, "motorway"));
        assert_eq!(got, [tunnel(0.5, 0.8502505554539562), open.clone()]);
        // Neither beside a town's street nor without the ramp.
        let got = ends(None, &roads(-400., TO_JOINT, "residential"));
        assert_eq!(got, [tunnel(0.5, 1.), held.clone()]);
        let got = ends(None, &roads(-400., TO_JOINT, "motorway")[..3]);
        assert_eq!(got, [tunnel(0.5, 1.), held.clone()]);
        // A tunnel from end to end goes on if it reaches the edge of its map
        // cell. Without a known cell it is taken not to.
        let cell = Some(Bounds {
            west: -76.61865234375,
            south: 39.28329386893849,
            east: -76.5966796875,
            north: 39.30029918615029,
        });
        for (cell, from, piece) in [
            (cell, -400., &open),
            (cell, -3000., &held),
            (None, -3000., &open),
        ] {
            let got = ends(cell, &roads(from, WHOLE, "motorway"));
            assert_eq!(got, [tunnel(0., 1.), piece.clone()], "from {from}");
        }
    }

    #[test]
    fn a_short_gap_from_a_tunnel_to_a_bridge_is_bridge() {
        let levels = &[(0.25, 0.5, "-1"), (0.5625, 0.75, "1")];
        let away = [[0., 500.], [0., 600.]];
        let got = spans(&[[-200., 0.], [200., 0.]], levels, "residential", &away);
        let tunnel = span(0.25, 0.5, Kind::Tunnel);
        assert_eq!(got, [tunnel, span(0.5, 0.7499999999999999, Kind::Bridge)]);
        // Without any bridge or tunnel there is nothing to ask.
        let none = spans(&[[-200., 0.], [200., 0.]], &[], "residential", &away);
        assert!(none.is_empty());
    }
}
