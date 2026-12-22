//! Borrow one decoded Overture segment layer for native road preparation.
//!
//! This is a map-only input. The original source records and interval IDs
//! identify OSM ways but do not supply joined OSM tags, split lanes, lidar
//! or aerial measurements. Leave those fields absent for later enrichment.
//! Attribution and max_height_m remain on the source columns for consumers
//! outside road preparation.

use crate::pmtiles::{Columns, Fetch, Key, Output, Request, Rule, Spec};
use earth_world::terrain::roads::{
    attributes,
    layer::{Input, Row},
    levels::{Ring, Tags},
    locations,
    policy::Policy,
    preview::Preview,
    urban::Cover,
    widths::{self, Rule as SpanRule},
};
use std::{borrow::Cow, cell::OnceCell};

/// Overture's roads selection from the "segment" MVT layer. Request whole
/// features so rule fractions still refer to the original line.
pub fn spec() -> Spec {
    Spec {
        layer: "roads".into(),
        text: [
            "subtype",
            "class",
            "subclass",
            "name",
            "src_dataset",
            "src_record",
        ]
        .into_iter()
        .map(String::from)
        .collect(),
        road_rules: true,
        src_own: true,
        ..Default::default()
    }
}

/// Read one roads layer using the transportation archive. The caller
/// supplies bodies in key order, using an empty body for an absent tile.
/// Use a new archive identity whenever the release or ETag changes, or
/// pass an empty string to disable the shared decompressed tile cache.
pub fn query(cell: Key, archive_key: String, fetch: &mut Fetch<'_>) -> Result<Output, String> {
    const Z: u8 = 14;
    let (z, x, y) = cell;
    if !(Z..=31).contains(&z) || !(0..1i64 << z).contains(&x) || !(0..1i64 << z).contains(&y) {
        return Err("invalid transportation cell".into());
    }
    let (cx, cy) = (x >> (z - Z), y >> (z - Z));
    let last = (1 << Z) - 1;
    let mut want = Vec::with_capacity(9);
    for tx in (cx - 1).max(0)..=(cx + 1).min(last) {
        for ty in (cy - 1).max(0)..=(cy + 1).min(last) {
            want.push((Z, tx, ty));
        }
    }
    let bodies = fetch(&want)?;
    if bodies.len() != want.len() {
        return Err("fetch gave another number of tiles than asked".into());
    }
    let initial = want
        .into_iter()
        .zip(bodies)
        .map(|((z, x, y), bytes)| (z, x, y, bytes))
        .collect();
    Request {
        spec: spec(),
        mvt_layer: "segment".into(),
        cell,
        tz: Z,
        cap: 6,
        max_rounds: 8,
        cache_key: archive_key,
    }
    .decode(initial, Some(fetch))
}

/// Resolve decoded cells in source order. Only original strings and
/// coordinates remain borrowed after each layer's temporary rules and
/// measurements have been released. The owner tracks coverage and must
/// retry missing or partial data before publishing a permanent result.
pub fn map_only_preview<'a>(
    layers: impl IntoIterator<Item = &'a Columns>,
    policy: Policy,
    mut cover: Option<&mut Cover<'_>>,
) -> Result<Preview<'a>, &'static str> {
    let mut preview = Preview::new(policy);
    let mut rings = Vec::new();
    for c in layers {
        with_road_input(c, |input| {
            let prepared = input.prepare(Default::default(), |line| {
                locations::classify(line, crate::states::at)
            })?;
            let ground = prepared.ground(Default::default(), cover.as_deref_mut())?;
            for (i, g) in ground.iter().enumerate() {
                let Some(g) = g else {
                    continue;
                };
                // Offsets were validated by with_road_input. Reborrow from
                // the original columns so the temporary Input can drop.
                let start = c.ring_off[c.part_off[i] as usize] as usize;
                let end = c.ring_off[c.part_off[i + 1] as usize] as usize;
                rings.clear();
                rings.extend(
                    c.coord_off[start..=end]
                        .windows(2)
                        .map(|w| &c.lonlat[w[0] as usize..w[1] as usize]),
                );
                preview.push(
                    text(&c.ids[i]),
                    &rings,
                    &prepared.spans[i],
                    &g.spec.corridor(),
                )?;
            }
            Ok::<(), &'static str>(())
        })??;
    }
    Ok(preview)
}

fn offsets_valid(offsets: &[i64], children: usize) -> bool {
    offsets.first() == Some(&0)
        && offsets.last() == Some(&(children as i64))
        && offsets.windows(2).all(|w| w[0] <= w[1])
}

// The old fixed-width Unicode columns dropped trailing NULs but retained
// spaces and interior NULs. The road resolver handles whitespace per field.
fn text(value: &str) -> &str {
    value.trim_end_matches('\0')
}

fn rows<'a>(
    c: &'a Columns,
    ring_views: &'a OnceCell<Vec<Ring<'a>>>,
) -> Result<Vec<Row<'a>>, &'static str> {
    if c.part_off.len() != c.ids.len() + 1
        || c.ring_off.is_empty()
        || c.coord_off.is_empty()
        || !offsets_valid(&c.part_off, c.ring_off.len() - 1)
        || !offsets_valid(&c.ring_off, c.coord_off.len() - 1)
        || !offsets_valid(&c.coord_off, c.lonlat.len())
    {
        return Err("invalid road geometry offsets");
    }
    let subclasses = c.text.get("subclass");
    let mut rows = Vec::with_capacity(c.ids.len());
    for (i, part) in c.part_off.windows(2).enumerate() {
        let first = c.ring_off[part[0] as usize] as usize;
        let end = c.ring_off[part[1] as usize] as usize;
        let start = c.coord_off[first] as usize;
        let points = &c.lonlat[start..c.coord_off[end] as usize];
        let single = part[1] - part[0] == 1 && end - first == 1;
        let rings = if single || first == end {
            &[][..]
        } else {
            // Most cells only contain simple lines. Build the index of
            // borrowed ring slices once, only if a multipart row needs it.
            let views = ring_views.get_or_init(|| {
                c.coord_off
                    .windows(2)
                    .map(|w| &c.lonlat[w[0] as usize..w[1] as usize])
                    .collect::<Vec<_>>()
            });
            &views[first..end]
        };
        rows.push(Row {
            id: text(&c.ids[i]),
            points,
            first_ring_len: if single {
                points.len()
            } else {
                rings.first().map_or(0, |r| r.len())
            },
            single,
            rings,
            subclass: subclasses.map_or("", |v| text(&v[i])),
            ..Row::default()
        });
    }
    Ok(rows)
}

fn rules<'a, T>(
    c: &'a Columns,
    key: &str,
    is_text: bool,
    value: impl Fn(&'a Rule, usize) -> T,
) -> Result<Vec<SpanRule<T>>, &'static str> {
    let Some(r) = c.rules.get(key) else {
        return Ok(Vec::new());
    };
    let n = r.feat.len();
    let values = if is_text { r.text.len() } else { r.num.len() };
    if r.is_text != is_text || r.start.len() != n || r.end.len() != n || values != n {
        return Err("invalid road rule columns");
    }
    let mut result = Vec::with_capacity(n);
    for (i, &feature) in r.feat.iter().enumerate() {
        if feature < 0 || feature as usize >= c.ids.len() {
            return Err("road rule outside layer");
        }
        result.push(SpanRule {
            feature: feature as usize,
            start: r.start[i],
            end: r.end[i],
            value: value(r, i),
        });
    }
    // The decoder already groups rules by feature. Also accept interleaved
    // columns, preserving the order of ties for first/longest-rule decisions.
    if !result.is_sorted_by_key(|r| r.feature) {
        result.sort_by_key(|r| r.feature);
    }
    Ok(result)
}

fn text_rules<'a>(c: &'a Columns, key: &str) -> Result<Vec<SpanRule<&'a str>>, &'static str> {
    rules(c, key, true, |r, i| text(&r.text[i]))
}

fn numbers(c: &Columns, key: &str) -> Result<Vec<SpanRule>, &'static str> {
    rules(c, key, false, |r, i| f64::from(r.num[i]))
}

// Return slices from one flat tag array, visiting each feature in order.
fn grouped<'a, T, V>(rules: &'a [SpanRule<T>], values: &'a [V]) -> impl FnMut(usize) -> &'a [V] {
    let mut pos = 0;
    move |feature| {
        let start = pos;
        while pos < rules.len() && rules[pos].feature == feature {
            pos += 1;
        }
        &values[start..pos]
    }
}

fn level_text(value: f32) -> Cow<'static, str> {
    // Preserve float32 decimal precision without allocating common levels.
    match value {
        -1.0 => Cow::Borrowed("-1.0"),
        0.0 if value.is_sign_negative() => Cow::Borrowed("-0.0"),
        0.0 => Cow::Borrowed("0.0"),
        1.0 => Cow::Borrowed("1.0"),
        2.0 => Cow::Borrowed("2.0"),
        _ if value.is_nan() => Cow::Borrowed("nan"),
        _ => Cow::Owned(format!("{value:?}")),
    }
}

/// Use the input inside the callback, e.g. call Input::prepare and resolve
/// its output there. Coordinates and stored strings borrow the original
/// columns. The adapter owns only temporary views, rule rows and level text.
pub fn with_road_input<T>(
    c: &Columns,
    callback: impl FnOnce(&Input<'_>) -> T,
) -> Result<T, &'static str> {
    if c.text.values().any(|values| values.len() != c.ids.len()) {
        return Err("road text columns differ in length");
    }
    let ring_views = OnceCell::new();
    let rows = rows(c, &ring_views)?;
    // A missing column uses the resolver's default. An empty value in a
    // present column must stay empty, even for class and subtype.
    let column = |key: &str| {
        c.text
            .get(key)
            .map(|v| v.iter().map(|s| text(s)).collect::<Vec<_>>())
    };
    let class = column("class");
    let subtype = column("subtype");
    let name = column("name");
    let records = column("src_record");
    let flags = text_rules(c, "flags")?;
    let levels = rules(c, "level", false, |r, i| level_text(r.num[i]))?;
    let sources = text_rules(c, "src_ways")?;
    let flag_tags: Vec<_> = flags
        .iter()
        .map(|r| (f64::from(r.start), f64::from(r.end), r.value))
        .collect();
    let level_tags: Vec<_> = levels
        .iter()
        .map(|r| (f64::from(r.start), f64::from(r.end), r.value.as_ref()))
        .collect();
    let ways: Vec<_> = sources
        .iter()
        .map(|r| (f64::from(r.start), f64::from(r.end)))
        .collect();
    let mut flags_for = grouped(&flags, &flag_tags);
    let mut levels_for = grouped(&levels, &level_tags);
    let mut ways_for = grouped(&sources, &ways);
    let tags: Vec<_> = (0..rows.len())
        .map(|i| Tags {
            flags: flags_for(i),
            levels: levels_for(i),
            ways: ways_for(i),
        })
        .collect();
    let input = Input {
        rows: &rows,
        tags: &tags,
        attributes: attributes::Columns {
            class: class.as_deref(),
            subtype: subtype.as_deref(),
            name: name.as_deref(),
            ..Default::default()
        },
        records: records.as_deref(),
        values: widths::Rules {
            widths: &numbers(c, "width")?,
            oneway: &numbers(c, "oneway")?,
            speed_kmh: &numbers(c, "max_speed_kmh")?,
        },
        connectors: &text_rules(c, "connectors")?,
        subclasses: &text_rules(c, "subclass")?,
        sources: &sources,
        surfaces: &text_rules(c, "surface")?,
    };
    Ok(callback(&input))
}

#[cfg(test)]
mod tests {
    #[test]
    fn edges_clip_the_first_batch_and_bad_sources_are_retryable() {
        for (cell, count) in [((14, 0, 0), 4), ((14, 16383, 80), 6), ((15, 250, 360), 9)] {
            let out = query(cell, String::new(), &mut |keys| {
                assert_eq!(keys.len(), count);
                assert!(keys.windows(2).all(|w| w[0] < w[1]));
                Ok(vec![vec![]; count])
            })
            .unwrap();
            assert_eq!(out.rounds, 1);
            assert!(out.columns.ids.is_empty());
        }
        assert!(query((13, 0, 0), String::new(), &mut |_| panic!()).is_err());
        assert!(query((14, 0, 0), String::new(), &mut |_| Ok(vec![])).is_err());
        assert!(query((14, 0, 0), String::new(), &mut |_| Err("offline".into())).is_err());
    }

    #[test]
    fn decoded_primary_reaches_the_terrain_grid() {
        // A z14 MVT segment from (1980,2048) to (2116,2048).
        let tile=b"\x1a\x56\x78\x02\x0a\x07segment\x12\x17\x08\x01\x12\x06\x00\x00\x01\x01\x02\x02\x18\x02\x22\x09\x09\xf8\x1e\x80\x20\x0a\x90\x02\x00\x1a\x02id\x1a\x07subtype\x1a\x05class\x22\x06\x0a\x04west\x22\x06\x0a\x04road\x22\x09\x0a\x07primary\x28\x80\x20";
        let cell = (14, 4706, 6245);
        let out = query(cell, String::new(), &mut |keys| {
            Ok(keys
                .iter()
                .map(|&k| if k == cell { tile.to_vec() } else { Vec::new() })
                .collect())
        })
        .unwrap();
        let c = &out.columns;
        assert_eq!(c.ids, ["west"]);
        let preview = map_only_preview([c], Policy::default(), None).unwrap();
        let (x, y) = (c.cx[0], c.cy[0]);
        let frame = earth_world::geodesy::Frame::new(y, x, 0.);
        let bounds = earth_world::terrain::roads::Bounds {
            west: x,
            east: x,
            south: y,
            north: y,
        };
        let axis: Vec<_> = (-16..=16).map(f64::from).collect();
        let mut heights: Vec<_> = (0..33 * 33).map(|i| (i / 33) as f64 * 0.1).collect();
        assert_eq!(preview.corridors(&frame, bounds).len(), 1);
        let (changed, delta, _) = preview
            .flatten(&frame, bounds, &mut heights, &axis, &axis)
            .unwrap();
        assert!(changed > 0 && delta > 0.);
    }

    use super::*;
    use earth_world::terrain::roads::levels::Kind;

    fn lines() -> Columns {
        Columns {
            ids: vec!["a".into(), "b".into(), "c".into()],
            kind: vec![2; 3],
            part_off: vec![0, 1, 2, 3],
            ring_off: vec![0, 1, 2, 3],
            coord_off: vec![0, 2, 4, 6],
            lonlat: (0..6).map(|i| [-75. + i as f64 * 0.001, 37.]).collect(),
            ..Default::default()
        }
    }

    fn strings(values: [&str; 3]) -> Vec<String> {
        values.into_iter().map(String::from).collect()
    }

    fn labels(values: &[(i32, &str, f32, f32)]) -> Rule {
        let mut r = Rule::new(true);
        for &(i, s, a, b) in values {
            r.feat.push(i);
            r.text.push(s.to_owned());
            r.start.push(a);
            r.end.push(b);
        }
        r
    }

    fn number(i: i32, value: f32) -> Rule {
        Rule {
            feat: vec![i],
            num: vec![value],
            start: vec![0.],
            end: vec![1.],
            ..Default::default()
        }
    }

    #[test]
    fn missing_fields_are_distinct_from_empty_properties() {
        let mut c = lines();
        with_road_input(&c, |input| {
            let p = input
                .prepare(Default::default(), |_| Default::default())
                .unwrap();
            assert!(p.attributes.rows.iter().all(|r| r.eligible));
            assert!(p.attributes.names.is_none());
            assert!(input.records.is_none());
        })
        .unwrap();
        c.text
            .insert("class".into(), strings(["primary", "", "primary"]));
        c.text
            .insert("subtype".into(), strings(["road", "road", ""]));
        c.text
            .insert("name".into(), strings([" Road ", "", "Road"]));
        c.text
            .insert("src_record".into(), strings(["way/11", "", "way/17"]));
        with_road_input(&c, |input| {
            assert_eq!(input.records.unwrap()[0], "way/11");
            assert!(input.rows[0].osm_width.is_nan());
            assert!(input.rows[0].lane_count.is_none());
            assert!(input.rows[0].photo.is_none());
            assert!(input.attributes.highway.is_none());
            let p = input
                .prepare(Default::default(), |_| Default::default())
                .unwrap();
            let rows = &p.attributes.rows;
            assert!(rows[0].eligible && !rows[1].eligible && !rows[2].eligible);
            assert!(rows[1].road && !rows[2].road);
            assert_eq!(p.attributes.names.unwrap(), [0, -1, 0]);
        })
        .unwrap();
    }

    #[test]
    fn stored_rules_reach_the_resolver_without_inventing_osm_lanes() {
        let mut c = lines();
        c.text
            .insert("class".into(), strings(["primary", "tertiary", "service"]));
        c.text.insert("subclass".into(), strings(["", "link", ""]));
        c.rules.insert(
            "flags".into(),
            labels(&[
                (2, "is_under_construction", 0., 0.25),
                (0, "is_bridge", 0., 1.),
                (2, "is_under_construction", 0.75, 1.),
            ]),
        );
        c.rules.insert(
            "src_ways".into(),
            labels(&[(1, "way/5", 0., 0.5), (1, "way/4", 0.5, 1.)]),
        );
        c.rules.insert(
            "connectors".into(),
            labels(&[(0, "A", 0., 0.), (0, "B", 1., 1.)]),
        );
        c.rules
            .insert("surface".into(), labels(&[(0, "asphalt\0", 0., 1.)]));
        c.rules
            .insert("subclass".into(), labels(&[(0, "link", 0., 1.)]));
        c.rules.insert("width".into(), number(0, 6.3));
        c.rules.insert("oneway".into(), number(0, -1.));
        c.rules.insert("max_speed_kmh".into(), number(0, 65.));
        c.rules.insert("level".into(), number(1, 1.2));
        with_road_input(&c, |input| {
            assert_eq!(input.tags[1].ways, [(0., 0.5), (0.5, 1.)]);
            assert_eq!(input.sources[1].value, "way/4");
            assert_eq!(input.tags[1].levels, [(0., 1., "1.2")]);
            assert!(input.tags[1].flags.is_empty());
            assert_eq!(input.tags[2].flags[0].0, 0.);
            assert_eq!(input.tags[2].flags[1].0, 0.75);
            let p = input
                .prepare(Default::default(), |_| Default::default())
                .unwrap();
            assert!(p.attributes.rows[2].unbuilt);
            assert_eq!(p.attributes.connectors.unwrap(), [2, 0, 0]);
            assert_eq!(p.spans[0][0].kind, Kind::Bridge);
            assert!(p.generated[0].link && p.generated[1].link);
            assert_eq!(p.surfaces.rows[0].mapped, Some("asphalt"));
            assert_eq!(p.values[0].width, Some(f64::from(6.3f32)));
            assert_eq!(p.values[0].oneway, Some(-1.));
            assert_eq!(p.values[0].speed_kmh, Some(65.));
            assert!(p.values[0].osm_lanes.is_nan());
        })
        .unwrap();
    }

    #[test]
    fn empty_and_multipart_rows_borrow_source_coordinates() {
        let empty = Columns {
            part_off: vec![0],
            ring_off: vec![0],
            coord_off: vec![0],
            ..Default::default()
        };
        with_road_input(&empty, |input| assert!(input.rows.is_empty())).unwrap();
        let mut c = lines();
        c.part_off = vec![0, 0, 2, 3];
        with_road_input(&c, |input| {
            let rows = input.rows;
            assert!(!rows[0].single && rows[0].points.is_empty());
            assert!(!rows[1].single);
            assert_eq!(rows[1].first_ring_len, 2);
            assert_eq!(rows[1].rings, [&c.lonlat[..2], &c.lonlat[2..4]]);
            assert!(std::ptr::eq(rows[1].points, &c.lonlat[..4]));
            assert!(rows[2].single && rows[2].rings.is_empty());
            assert!(std::ptr::eq(rows[2].points, &c.lonlat[4..]));
        })
        .unwrap();
    }

    #[test]
    fn reject_inconsistent_columns_before_callback() {
        fn reject(c: &Columns) {
            assert!(with_road_input(c, |_| panic!("unexpected input")).is_err());
        }
        let mut c = lines();
        c.coord_off[1] = -1;
        reject(&c);
        c.coord_off[1] = 2;
        c.ring_off[2] = 4;
        reject(&c);
        c.ring_off[2] = 2;
        c.text.insert("class".into(), vec![]);
        reject(&c);
        c.text.clear();
        c.rules.insert("width".into(), number(3, 4.));
        reject(&c);
        c.rules.insert("width".into(), number(-1, 4.));
        reject(&c);
        c.rules.insert("width".into(), labels(&[]));
        reject(&c);
        let mut bad = number(0, 4.);
        bad.start.clear();
        c.rules.insert("width".into(), bad);
        reject(&c);
    }
}
