//! Traffic model inputs and cache layout. The caller owns all archive and disk I/O.
use std::collections::BTreeSet;

pub const MAX_MARKER: u64 = 64_000;
pub const MAX_SHAPE: u64 = 16_000_000;
pub const MAX_MEMBERS: usize = 3000;
pub type Entry = (String, u64, u32);

#[derive(Clone, Copy)]
pub enum Source {
    Stock,
    Agent,
}

impl Source {
    fn prefix(self) -> &'static str {
        match self {
            Self::Stock => "vehicles/simple_traffic/",
            Self::Agent => "vehicles/agent_traffic_",
        }
    }
    fn limit(self) -> u64 {
        match self {
            Self::Stock => 1_000_000_000,
            Self::Agent => 1_500_000_000,
        }
    }
    fn error(self) -> &'static str {
        match self {
            Self::Stock => "unexpectedly large traffic archive",
            Self::Agent => "unexpected Agent Traffic archive size",
        }
    }
}

pub struct Directory {
    source: Source,
    remaining: u64,
    entries: Vec<Entry>,
}

impl Directory {
    pub fn new(source: Source) -> Self {
        Self {
            source,
            remaining: source.limit(),
            entries: Vec::new(),
        }
    }

    pub fn push(&mut self, name: &str, size: u64, crc: u32) -> Result<(), &'static str> {
        if !name.starts_with(self.source.prefix())
            || ![".jbeam", ".pc", ".dae", ".materials.json"]
                .iter()
                .any(|ext| name.ends_with(ext))
        {
            return Ok(());
        }
        if self.entries.len() == MAX_MEMBERS || size > self.remaining {
            return Err(self.source.error());
        }
        self.remaining -= size;
        self.entries.push((name.to_owned(), size, crc));
        Ok(())
    }

    pub fn sorted(mut self) -> Vec<Entry> {
        // Identically named ZIP entries still count and sort by size and CRC.
        self.entries.sort_unstable();
        self.entries
    }
}

pub fn usable_subset(allowed: &[String], cached: &[String]) -> bool {
    !cached.is_empty() && cached.iter().all(|key| allowed.contains(key))
}

const SUFFIXES: [&str; 4] = ["", "_body", "_F", "_R"];
const LEVELS: &[Option<f64>] = &[None, Some(0.105), Some(0.26)];
const AXLE: &[Option<f64>] = &[None];

/// Only the requested keys determine filenames and read order, never the marker.
pub fn expected(keys: &[String], actual: &[String]) -> Option<Vec<String>> {
    let set = |names: &[String]| names.iter().cloned().collect::<BTreeSet<_>>();
    if set(keys) != set(actual) {
        return None;
    }
    Some(
        keys.iter()
            .flat_map(|key| SUFFIXES.map(|suffix| format!("{key}{suffix}.cdae")))
            .collect(),
    )
}

pub struct Output {
    pub shape: String,
    pub cells: &'static [Option<f64>],
}

pub fn outputs(key: &str) -> [Output; 4] {
    SUFFIXES.map(|suffix| Output {
        shape: format!("{key}{suffix}"),
        cells: match suffix {
            "" | "_body" => LEVELS,
            _ => AXLE,
        },
    })
}

pub fn source_triangles(lengths: &[usize]) -> u128 {
    lengths.iter().map(|&n| (n / 3) as u128).sum()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_relevant_inputs_count() {
        for source in [Source::Stock, Source::Agent] {
            let mut d = Directory::new(source);
            let name = format!("{}c.dae", source.prefix());
            d.push("vehicles/else/a.dae", u64::MAX, 0).unwrap();
            d.push(&(name.clone() + ".json"), u64::MAX, 0).unwrap();
            d.push(&name, source.limit(), 0).unwrap();
            assert_eq!(d.push(&name, 1, 0), Err(source.error()));
            for _ in 1..MAX_MEMBERS {
                d.push(&name, 0, 0).unwrap();
            }
            assert_eq!(d.push(&name, 0, 0), Err(source.error()));
            assert_eq!(d.sorted().len(), MAX_MEMBERS);
        }
    }
    #[test]
    fn directory_duplicate_names_and_unicode() {
        let mut d = Directory::new(Source::Agent);
        let name = "vehicles/agent_traffic_a/私.pc";
        for (n, c) in [(7, 0), (1, 6), (1, 3), (1, 3)] {
            d.push(name, n, c).unwrap();
        }
        assert_eq!(
            d.sorted(),
            [(1, 3), (1, 3), (1, 6), (7, 0)].map(|(n, c)| (name.into(), n, c))
        );
    }
    #[test]
    fn membership_is_distinct_from_read_order() {
        let keys = ["z".into(), "a".into(), "z".into()];
        let subset = ["a".into()];
        assert!(usable_subset(&keys, &subset));
        assert!(!usable_subset(&keys, &[]));
        assert!(!usable_subset(&subset, &keys));
        assert!(expected(&keys, &subset).is_none());
        let files = expected(&keys, &["a".into(), "z".into()]).unwrap();
        assert_eq!(files.len(), 12);
        assert_eq!(
            &files[..4],
            ["z.cdae", "z_body.cdae", "z_F.cdae", "z_R.cdae"]
        );
        assert_eq!(&files[..4], &files[8..]);
    }
    #[test]
    fn per_piece_rounding_and_lods() {
        assert_eq!(source_triangles(&[2, 2, 4]), 1);
        let out = outputs("test");
        assert_eq!(out.each_ref().map(|x| x.cells.len()), [3, 3, 1, 1]);
        assert_eq!(out[1].cells, [None, Some(0.105), Some(0.26)]);
        assert_eq!(out[3].shape, "test_R");
    }
}
