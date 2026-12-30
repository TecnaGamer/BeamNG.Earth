//! Mapterhorn's list of its files (download_urls.json): which zoom 6 cells
//! have lidar, and how deep. An untrusted list with one entry that cannot be
//! right is refused whole, as by the Python server.
use super::pack::MAX_ZOOM;
use crate::elevation::mirror::Key;
use serde_json::Value;
use std::collections::HashMap;

/// The cells of the list are tiles of this zoom.
pub(super) const ZOOM: u32 = 6;
const MAX_DEPTH: u64 = 30;

pub(super) struct List(HashMap<(i64, i64), u32>);

/// ASCII digits, eight at most, and a tile of zoom 6 (mtarchive.z6_coord).
pub(super) fn coordinate(text: &str) -> Option<i64> {
    let digits = (1..=8).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_digit());
    let value = text.parse().ok().filter(|_| digits)?;
    (value < 1 << ZOOM).then_some(value)
}

impl List {
    pub(super) fn parse(data: &[u8], release: &str) -> Result<Self, &'static str> {
        let list: Value = serde_json::from_slice(data).map_err(|_| "no JSON")?;
        if list.get("version").and_then(Value::as_str) != Some(release) {
            return Err("file list of another release");
        }
        let items = list.get("items").and_then(Value::as_array);
        let mut cells = HashMap::new();
        for item in items.ok_or("no items in the file list")? {
            let item = item.as_object().ok_or("no items in the file list")?;
            let name = item.get("name").and_then(Value::as_str).unwrap_or("");
            let stem = name.split('.').next().unwrap_or("");
            let (mut parts, depth) = (stem.split('-'), item.get("max_zoom"));
            let (Some("6"), Some(x), Some(y), None, Some(depth)) = (
                parts.next(),
                parts.next(),
                parts.next(),
                parts.next(),
                depth,
            ) else {
                continue; // the planet's file, or another kind
            };
            let depth = depth.as_u64().filter(|&z| z <= MAX_DEPTH);
            let (Some(x), Some(y), Some(depth)) = (coordinate(x), coordinate(y), depth) else {
                return Err("no such cell or zoom in the file list");
            };
            cells.insert((x, y), depth as u32);
        }
        if cells.is_empty() {
            return Err("no cells in the file list");
        }
        Ok(Self(cells))
    }

    /// The deepest zoom that exists above or below this tile.
    fn depth(&self, (zoom, x, y): Key) -> u32 {
        let shift = zoom.saturating_sub(ZOOM).min(63);
        let cell = (x >> shift, y >> shift);
        self.0.get(&cell).copied().unwrap_or(MAX_ZOOM)
    }

    /// Zoom 13 or more exists in the cell of this tile.
    pub(super) fn regional(&self, key: Key) -> bool {
        self.depth(key) > MAX_ZOOM
    }

    /// This tile of zoom 13 or more does not exist. The packs know the rest.
    pub(super) fn unlisted(&self, key: Key) -> bool {
        key.0 > MAX_ZOOM && self.depth(key) < key.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_list_reads_as_in_python() {
        // Made with dem.read_file_list(body, "0.0.13") of dev c329067d.
        type Cells = &'static [((i64, i64), u32)];
        let bodies: [(&str, Option<Cells>); 22] = [
            (
                r#"[{"name": "planet.pmtiles", "max_zoom": 12},
                {"name": "6-31-24.pmtiles", "max_zoom": 17}, {"name": "6-4-28.pmtiles", "max_zoom": 13}]"#,
                Some(&[((4, 28), 13), ((31, 24), 17)]),
            ),
            // The last entry of a cell counts.
            (
                r#"[{"name": "6-31-24", "max_zoom": 0}, {"name": "6-31-024.x-y", "max_zoom": 14}]"#,
                Some(&[((31, 24), 14)]),
            ),
            (
                r#"[{"name": "6-31-24", "max_zoom": 14}, {"name": "6-31-24", "max_zoom": 15},
                {"name": "6-1-2-3", "max_zoom": 99}, {"name": "7-1-1", "max_zoom": 99}, {"name": "6-9-9"},
                {"max_zoom": 3}, {"name": 6, "max_zoom": 99}]"#,
                Some(&[((31, 24), 15)]),
            ),
            (r#"[{"name": "planet.pmtiles", "max_zoom": 12}]"#, None),
            ("[]", None),
            (r#"[{"name": "6-31-24", "max_zoom": 17}, 3]"#, None),
            (r#"{"a": 1}"#, None),
            (r#"[{"name": "6-64-0", "max_zoom": 17}]"#, None),
            (r#"[{"name": "6--0", "max_zoom": 17}]"#, None),
            (r#"[{"name": "6-+1-0", "max_zoom": 17}]"#, None),
            (r#"[{"name": "6-000000001-0", "max_zoom": 17}]"#, None),
            (
                r#"[{"name": "6-00000001-0", "max_zoom": 17}]"#,
                Some(&[((1, 0), 17)]),
            ),
            (r#"[{"name": "6-1-\u0663", "max_zoom": 17}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": 31}]"#, None),
            (
                r#"[{"name": "6-1-1", "max_zoom": 30}]"#,
                Some(&[((1, 1), 30)]),
            ),
            (r#"[{"name": "6-1-1", "max_zoom": -1}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": true}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": 17.0}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": "17"}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": null}]"#, None),
            (r#"[{"name": "6-1-1", "max_zoom": 1e999}]"#, None),
            (
                r#"[{"name": "6-1-1", "max_zoom": 99999999999999999999999}]"#,
                None,
            ),
        ];
        for (items, cells) in bodies {
            let body = format!(r#"{{"version": "0.0.13", "items": {items}}}"#);
            let list = List::parse(body.as_bytes(), "0.0.13").ok().map(|l| l.0);
            assert_eq!(list, cells.map(|c| c.iter().copied().collect()), "{items}");
        }
        let item = r#""items": [{"name": "6-31-24", "max_zoom": 17}]"#;
        for body in [
            format!(r#"{{"version": "0.0.14", {item}}}"#),
            format!(r#"{{"version": null, {item}}}"#),
            format!("{{{item}}}"),
            r#"{"version": "0.0.13"}"#.into(),
            "[]".into(),
            "{".into(),
            String::new(),
        ] {
            assert!(List::parse(body.as_bytes(), "0.0.13").is_err(), "{body}");
        }
    }

    #[test]
    fn only_zoom_13_and_deeper_can_be_unlisted() {
        let list = List([((31, 24), 17), ((4, 28), 13)].into());
        // Python's dem_listed(index, zoom, x, y, 6, 12) for the same list.
        for (key, listed) in [
            ((13, 3968, 3072), true),
            ((17, 63488, 49152), true),
            ((18, 126976, 98304), false),
            ((13, 512, 3584), true),
            ((14, 1024, 7168), false),
            ((13, 0, 0), false),
            ((16, 40000, 30000), false),
            ((12, 0, 0), true),
            ((12, 1984, 1536), true),
        ] {
            assert_eq!(list.unlisted(key), !listed, "{key:?}");
        }
        assert!(list.regional((12, 1984, 1536)));
        assert!(!list.regional((12, 0, 0)));
        assert!(!List([((0, 0), 12)].into()).regional((12, 0, 0)));
    }
}
