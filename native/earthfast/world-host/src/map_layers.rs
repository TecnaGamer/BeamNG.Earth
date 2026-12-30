//! Overture layer contracts for PMTiles format 2. Base is opt-in because
//! its zoom 13 tiles omit small features available through parquet.
use crate::pmtiles::{Fetch, Key, Output, Request, Spec};
use std::collections::BTreeSet;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Theme {
    Transportation,
    Buildings,
    Places,
    Base,
}

impl Theme {
    pub fn name(self) -> &'static str {
        match self {
            Self::Transportation => "transportation",
            Self::Buildings => "buildings",
            Self::Places => "places",
            Self::Base => "base",
        }
    }

    pub fn zoom(self) -> u8 {
        if self == Self::Base {
            13
        } else {
            14
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Layer {
    Roads,
    Connectors,
    RoadRoutes,
    Buildings,
    BuildingParts,
    Places,
    Water,
    LandUse,
    Infrastructure,
}

impl Layer {
    pub const ALL: [Self; 9] = [
        Self::Roads,
        Self::Connectors,
        Self::RoadRoutes,
        Self::Buildings,
        Self::BuildingParts,
        Self::Places,
        Self::Water,
        Self::LandUse,
        Self::Infrastructure,
    ];

    pub fn parse(name: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|l| l.name() == name)
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Roads => "roads",
            Self::Connectors => "connectors",
            Self::RoadRoutes => "road_routes",
            Self::Buildings => "buildings",
            Self::BuildingParts => "building_parts",
            Self::Places => "places",
            Self::Water => "water",
            Self::LandUse => "land_use",
            Self::Infrastructure => "infrastructure",
        }
    }

    pub fn theme(self) -> Theme {
        match self {
            Self::Roads | Self::RoadRoutes | Self::Connectors => Theme::Transportation,
            Self::Buildings | Self::BuildingParts => Theme::Buildings,
            Self::Places => Theme::Places,
            Self::Water | Self::LandUse | Self::Infrastructure => Theme::Base,
        }
    }

    fn mvt(self) -> &'static str {
        match self {
            Self::Roads | Self::RoadRoutes => "segment",
            Self::Connectors => "connector",
            Self::Buildings => "building",
            Self::BuildingParts => "building_part",
            Self::Places => "place",
            Self::Water | Self::LandUse | Self::Infrastructure => self.name(),
        }
    }

    pub fn spec(self) -> Spec {
        fn names(keys: &[&str]) -> Vec<String> {
            keys.iter().map(|s| (*s).to_owned()).collect()
        }
        let text: &[&str] = match self {
            Self::Roads => &[
                "subtype",
                "class",
                "subclass",
                "name",
                "src_dataset",
                "src_record",
            ],
            Self::Connectors => &["src_dataset", "src_record"],
            Self::RoadRoutes => &["subtype", "class", "routes_txt"],
            Self::Buildings => &[
                "subtype",
                "class",
                "name",
                "src_dataset",
                "src_record",
                "roof_shape",
                "roof_orientation",
                "roof_material",
                "roof_color",
                "facade_material",
                "facade_color",
                "height_src",
            ],
            Self::BuildingParts => &[
                "building_id",
                "src_dataset",
                "src_record",
                "roof_shape",
                "facade_color",
                "roof_color",
                "facade_material",
                "roof_material",
                "roof_orientation",
            ],
            Self::Places => &[
                "basic_category",
                "taxonomy",
                "brand_wikidata",
                "brand_name",
                "name",
                "src_dataset",
                "src_record",
                "operating_status",
            ],
            Self::Water => &[
                "subtype",
                "class",
                "name",
                "src_dataset",
                "src_record",
                "tags",
            ],
            Self::LandUse | Self::Infrastructure => &[
                "subtype",
                "class",
                "name",
                "src_dataset",
                "src_record",
                "surface",
                "tags",
            ],
        };
        let float: &[&str] = match self {
            Self::Buildings => &[
                "height",
                "min_height",
                "num_floors",
                "num_floors_underground",
                "min_floor",
                "level",
                "roof_height",
                "roof_direction",
            ],
            Self::BuildingParts => &[
                "height",
                "min_height",
                "num_floors",
                "min_floor",
                "roof_height",
                "roof_direction",
            ],
            Self::Places => &["confidence"],
            Self::Water => &["level"],
            Self::LandUse => &["level", "elevation"],
            Self::Infrastructure => &["level", "height"],
            _ => &[],
        };
        let boolean: &[&str] = match self {
            Self::Buildings => &["is_underground", "has_parts"],
            Self::Water => &["is_salt", "is_intermittent"],
            _ => &[],
        };
        Spec {
            layer: self.name().into(),
            text: names(text),
            float: names(float),
            boolean: names(boolean),
            clip: matches!(self, Self::Water | Self::LandUse),
            road_rules: self == Self::Roads,
            src_own: matches!(self, Self::Roads | Self::RoadRoutes),
        }
    }

    /// Include neighbours for features that can cross tile boundaries.
    /// Coordinates outside the world are clipped out of the initial ring.
    pub fn initial(self, (z, x, y): Key) -> Result<impl Iterator<Item = Key>, String> {
        let tz = self.theme().zoom();
        if !(tz..=31).contains(&z) || !(0..1i64 << z).contains(&x) || !(0..1i64 << z).contains(&y) {
            return Err("invalid map cell".into());
        }
        let (cx, cy) = (x >> (z - tz), y >> (z - tz));
        let r = if matches!(self, Self::Places | Self::Connectors) {
            0
        } else {
            1
        };
        let last = (1 << tz) - 1;
        let xs = (cx - r).max(0)..=(cx + r).min(last);
        let ys = (cy - r).max(0)..=(cy + r).min(last);
        Ok(xs.flat_map(move |tx| ys.clone().map(move |ty| (tz, tx, ty))))
    }

    /// Use the same immutable archive identity across themes only when the
    /// backing bytes really are identical. An empty key disables sharing.
    pub fn query(
        self,
        cell: Key,
        cache_key: String,
        fetch: &mut Fetch<'_>,
    ) -> Result<Output, String> {
        let tz = self.theme().zoom();
        let want: Vec<_> = self.initial(cell)?.collect();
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
            spec: self.spec(),
            mvt_layer: self.mvt().into(),
            cell,
            tz,
            cap: if tz == 13 { 3 } else { 6 },
            // Follow a road between two distant junctions far enough to
            // place its bridges (server/pmtiles.py FAR).
            far: if self == Self::Roads { 40 } else { 0 },
            max_rounds: 8,
            cache_key,
        }
        .decode(initial, Some(fetch))
    }
}

/// One ordered batch per theme. Preserve first appearance across themes,
/// sort and deduplicate tiles within each batch before range planning.
pub fn prefetch(needs: &[(Key, Layer)], base: bool) -> Result<Vec<(Theme, Vec<Key>)>, String> {
    let mut groups: Vec<(Theme, BTreeSet<Key>)> = Vec::new();
    for &(cell, layer) in needs {
        let theme = layer.theme();
        if !base && theme == Theme::Base {
            continue;
        }
        let keys = layer.initial(cell)?;
        if let Some((_, set)) = groups.iter_mut().find(|(t, _)| *t == theme) {
            set.extend(keys);
        } else {
            groups.push((theme, keys.collect()));
        }
    }
    Ok(groups
        .into_iter()
        .map(|(theme, set)| (theme, set.into_iter().collect()))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn group_overlapping_tiles_and_keep_first_theme_order() {
        let a = (14, 5, 7);
        let b = (14, 6, 7);
        let needs = [
            (a, Layer::Water),
            (a, Layer::Places),
            (a, Layer::Roads),
            (a, Layer::RoadRoutes),
            (a, Layer::Connectors),
            (b, Layer::Roads),
            (b, Layer::Places),
            (a, Layer::Buildings),
            (a, Layer::BuildingParts),
        ];
        let groups = prefetch(&needs, true).unwrap();
        assert_eq!(
            groups
                .iter()
                .map(|(t, v)| (*t, v.len()))
                .collect::<Vec<_>>(),
            [
                (Theme::Base, 9),
                (Theme::Places, 2),
                (Theme::Transportation, 12),
                (Theme::Buildings, 9)
            ]
        );
        assert_eq!(groups[1].1, [a, b]);
        assert_eq!(groups[0].1[0], (13, 1, 2));
        assert_eq!(groups[0].1[8], (13, 3, 4));
        assert_eq!(prefetch(&needs, false).unwrap(), groups[1..]);
        assert!(prefetch(&[], true).unwrap().is_empty());
    }
    #[test]
    fn schema_selects_layers_and_preserves_read_contract() {
        assert_eq!(Layer::parse("land"), None);
        for layer in Layer::ALL {
            assert_eq!(Layer::parse(layer.name()), Some(layer));
            let spec = layer.spec();
            assert_eq!(spec.layer, layer.name());
            assert_eq!(spec.road_rules, layer == Layer::Roads);
            assert_eq!(spec.src_own, layer.mvt() == "segment");
            assert_eq!(spec.clip, matches!(layer, Layer::LandUse | Layer::Water));
            let z = layer.theme().zoom();
            let edge = (1i64 << z) - 1;
            let point = matches!(layer, Layer::Places | Layer::Connectors);
            let mut calls = 0;
            let output = layer
                .query((z, edge, edge), String::new(), &mut |keys| {
                    calls += 1;
                    assert_eq!(keys.len(), if point { 1 } else { 4 });
                    assert_eq!(keys.last(), Some(&(z, edge, edge)));
                    Ok(vec![Vec::new(); keys.len()])
                })
                .unwrap();
            assert!(output.columns.ids.is_empty());
            assert_eq!(calls, 1);
            for invalid in [(z - 1, 0, 0), (z, -1, 0), (z, 0, edge + 1), (255, 0, 0)] {
                assert!(layer
                    .query(invalid, String::new(), &mut |_| panic!())
                    .is_err());
            }
        }
    }
    #[test]
    fn base_and_transportation_have_distinct_source_levels() {
        let key = (13, 0, 0);
        assert_eq!(Layer::Infrastructure.initial(key).unwrap().count(), 4);
        assert!(Layer::Roads.initial(key).is_err());
        assert_eq!(
            Layer::Connectors
                .initial((16, 31, 28))
                .unwrap()
                .collect::<Vec<_>>(),
            [(14, 7, 7)]
        );
        assert_eq!(
            Layer::RoadRoutes.spec().text,
            ["subtype", "class", "routes_txt"]
        );
        assert_eq!(Layer::Water.spec().boolean, ["is_salt", "is_intermittent"]);
        assert_eq!(Layer::Buildings.spec().float.len(), 8);
        assert_eq!(Layer::BuildingParts.spec().float.len(), 6);
    }

    /// One map tile: a road along y 2048, and the connector at `at` when there is one.
    fn road_tile(line: [i32; 2], at: Option<(i32, &str)>) -> Vec<u8> {
        fn varint(mut v: u64, out: &mut Vec<u8>) {
            while v > 127 {
                out.push(v as u8 | 128);
                v >>= 7;
            }
            out.push(v as u8);
        }
        fn bytes(field: u64, body: &[u8], out: &mut Vec<u8>) {
            varint(field << 3 | 2, out);
            varint(body.len() as u64, out);
            out.extend_from_slice(body);
        }
        let layer = |name: &str, kind: u64, xs: &[i32], props: &[(&str, &str)]| {
            let zigzag = |v: i32| ((v << 1) ^ (v >> 31)) as u32 as u64;
            let mut geometry = Vec::new();
            for v in [9, zigzag(xs[0]), zigzag(2048)] {
                varint(v, &mut geometry);
            }
            if let [a, b] = xs {
                for v in [10, zigzag(b - a), 0] {
                    varint(v, &mut geometry);
                }
            }
            let mut feature = Vec::new();
            bytes(
                2,
                &(0..props.len() as u8)
                    .flat_map(|k| [k, k])
                    .collect::<Vec<_>>(),
                &mut feature,
            );
            varint(3 << 3, &mut feature);
            varint(kind, &mut feature);
            bytes(4, &geometry, &mut feature);
            let mut out = Vec::new();
            bytes(1, name.as_bytes(), &mut out);
            bytes(2, &feature, &mut out);
            for (key, _) in props {
                bytes(3, key.as_bytes(), &mut out);
            }
            for (_, text) in props {
                let mut value = Vec::new();
                bytes(1, text.as_bytes(), &mut value);
                bytes(4, &value, &mut out);
            }
            varint(5 << 3, &mut out);
            varint(4096, &mut out);
            varint(15 << 3, &mut out);
            varint(2, &mut out);
            out
        };
        let mut tile = Vec::new();
        bytes(
            3,
            &layer(
                "segment",
                2,
                &line,
                &[
                    ("id", "long"),
                    ("subtype", "road"),
                    ("class", "motorway"),
                    (
                        "connectors",
                        r#"[{"connector_id":"a","at":0.0},{"connector_id":"b","at":1.0}]"#,
                    ),
                    ("level_rules", r#"[{"value":1,"between":[0.50,0.52]}]"#),
                ],
            ),
            &mut tile,
        );
        if let Some((x, id)) = at {
            bytes(3, &layer("connector", 1, &[x], &[("id", id)]), &mut tile);
        }
        tile
    }

    /// GitHub #1767, as server/tests/test_pmtiles.py tests it: a motorway with a junction at each end only.
    #[test]
    fn a_road_without_exits_is_followed_until_its_bridges_have_a_place() {
        const FIRST: i64 = 4000;
        const LAST: i64 = FIRST + 12;
        let mut read = Vec::new();
        let out = Layer::Roads
            .query((14, FIRST + 1, 6000), String::new(), &mut |keys| {
                read.extend(keys.iter().copied());
                Ok(keys
                    .iter()
                    .map(|&(_, x, y)| match x {
                        FIRST if y == 6000 => road_tile([100, 4160], Some((100, "a"))),
                        LAST if y == 6000 => road_tile([-64, 3996], Some((3996, "b"))),
                        FIRST..=LAST if y == 6000 => road_tile([-64, 4160], None),
                        _ => Vec::new(),
                    })
                    .collect())
            })
            .unwrap();
        assert!(read.contains(&(14, LAST, 6000)), "cut at the cap: {read:?}");
        assert_eq!((out.columns.ids.len(), out.partial), (1, 0));
        let x = |lon: f64| (lon + 180.0) / 360.0 * 16384.0;
        let (a, b) = (
            x(out.columns.lonlat[0][0]),
            x(out.columns.lonlat.last().unwrap()[0]),
        );
        let (from, to) = (FIRST as f64 + 100.0 / 4096.0, LAST as f64 + 3996.0 / 4096.0);
        assert!((a - from).abs() < 1e-3 && (b - to).abs() < 1e-3, "{a} {b}");
        let level = &out.columns.rules["level"];
        for (got, want) in [(level.start[0], 0.50), (level.end[0], 0.52)] {
            assert!((got - want).abs() < 1e-4, "{got} {want}");
        }
    }
}
