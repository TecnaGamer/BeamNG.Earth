//! S1 pack texture windows at quarter-degree resolution. Row and table
//! order are part of the persistent texture key.
use crate::{
    snowfield::MAX_ROWS,
    snowpack::{CELLS_X, CELLS_Y, SHARD_CELLS},
};
use sha1::{Digest, Sha1};
use std::{collections::BTreeMap, sync::OnceLock};

const MAX_TABLES: usize = super::field::VISIBLE * SHARD_CELLS as usize * SHARD_CELLS as usize;
const PAD: i32 = 1;

/// SnowParams in snowlook order. A rendering change must also bump the
/// look version in the key prefix.
#[rustfmt::skip]
pub const PARAMS: [f64; 88] = [
    300., 0.70, 1.19, 150., 250., 3., 20., 0.4, 0.15, 1.4, 0.2,
    0.20, 0.34, 0.92, 0.97, 1., 0.12, 0.80, 0.45, 1.04,
    236., 240., 246., 222., 225., 230., 204., 207., 212., 186., 183., 178.,
    0., 0.6, 0.85, 1., 1., 1., 1., 4., 256., 6., 1.,
    0.70, 0.98, -0.012, 0.012, 250., -0.06, 0., 0.7, 0.85,
    0.22, 0.38, 0.02, 0.06, 0.08, 0.2, 0.65, 300., 0.55, 0.05, 0.11,
    1.5, 4., 0.3, 0.75, 1.1, 0.35, 0.55, 400., 2., 6.,
    0.0001, 0.0004, 0.4, 0.55, 0.05, 0.1, 700., 1400., 0.85,
    138., 106., 76., 0.9, 0.3, 0.55,
];

#[derive(Debug, PartialEq, Eq)]
pub struct Window {
    pub ci0: i32,
    pub cj0: i32,
    pub idx: Vec<Vec<i32>>,
    pub tables: Vec<Vec<[i32; 6]>>,
    pub counts: Vec<[i32; 17]>,
    pub key: String,
}

// Legacy texture cache identity only. Pack integrity uses SHA-256.
// Match the bytes repr for the v2 look, 9 geodetic nodes, real mode,
// no additional winter grids. Hash this fixed part once per process.
fn prefix() -> Sha1 {
    static PREFIX: OnceLock<Sha1> = OnceLock::new();
    PREFIX
        .get_or_init(|| {
            let mut hash = Sha1::new();
            hash.update(b"('snow', 2, b'");
            for byte in PARAMS.into_iter().flat_map(f64::to_le_bytes) {
                match byte {
                    b'\t' => hash.update(br"\t"),
                    b'\n' => hash.update(br"\n"),
                    b'\r' => hash.update(br"\r"),
                    b'\\' | b'\'' => hash.update([b'\\', byte]),
                    32..=126 => hash.update([byte]),
                    _ => {
                        let hex = b"0123456789abcdef";
                        hash.update([
                            b'\\',
                            b'x',
                            hex[(byte >> 4) as usize],
                            hex[(byte & 15) as usize],
                        ]);
                    }
                }
            }
            hash.update(b"', 9, False, None, False, False)");
            hash
        })
        .clone()
}

impl Window {
    fn signature(&self) -> String {
        let mut hash = prefix();
        hash.update(format!(
            "(0.25, {}, {}, ({}, {}), 's1', ({}, {}, 6))",
            self.ci0,
            self.cj0,
            self.idx.len(),
            self.idx[0].len(),
            self.tables.len(),
            self.tables[0].len()
        ));
        let values = self
            .idx
            .iter()
            .flatten()
            .chain(self.tables.iter().flatten().flatten())
            .chain(self.counts.iter().flatten());
        // Bounded scratch independent of the number of visible cells.
        let mut block = [0u8; 1024];
        let mut used = 0;
        for v in values {
            block[used..used + 4].copy_from_slice(&v.to_le_bytes());
            used += 4;
            if used == block.len() {
                hash.update(&block[..]);
                used = 0;
            }
        }
        hash.update(&block[..used]);
        let mut key = format!("{:x}", hash.finalize());
        key.truncate(20);
        key
    }
}

fn checked_rows(raw: &[[i64; 6]]) -> Result<Vec<[i32; 6]>, &'static str> {
    let mut rows = Vec::with_capacity(raw.len());
    for &[z, pole, pd, equator, ed, age] in raw {
        if !(0..=8).contains(&pole)
            || !(0..=8).contains(&equator)
            || !(0..=6).contains(&pd)
            || !(0..=6).contains(&ed)
            || !(0..=3).contains(&age)
        {
            return Err("snow pack: invalid cover, depth or age");
        }
        let z = i32::try_from(z).map_err(|_| "snow pack: invalid band height")?;
        rows.push([
            z,
            pole as i32,
            pd as i32,
            equator as i32,
            ed as i32,
            age as i32,
        ]);
    }
    rows.sort_unstable();
    if rows.windows(2).any(|p| p[0][0] == p[1][0]) {
        return Err("snow pack: duplicate band height");
    }
    Ok(rows)
}

/// Bounds in south, west, north, east order. Keep unwrapped indices in
/// the window and wrap only lookups. Missing and uncovered cells are -1.
pub fn window<'a>(
    [south, west, north, east]: [f64; 4],
    mut table: impl FnMut(i32, i32) -> Option<&'a [[i64; 6]]>,
) -> Result<Option<Window>, &'static str> {
    if !(-90.0..=90.).contains(&south)
        || !(south..=90.).contains(&north)
        || !(-180.0..=180.).contains(&west)
        || !(west..=180.).contains(&east)
    {
        return Err("snow pack: invalid texture bounds");
    }
    let ci0 = ((west + 180.) * 4.).floor() as i32 - PAD;
    let ci1 = ((east + 180.) * 4.).floor() as i32 + PAD;
    let cj0 = ((90. - north) * 4.).floor() as i32 - PAD;
    let cj1 = ((90. - south) * 4.).floor() as i32 + PAD;
    let width = (ci1 - ci0 + 1) as usize;
    let height = (cj1 - cj0 + 1) as usize;
    let mut idx = Vec::new();
    let mut tables = Vec::new();
    let mut counts = Vec::new();
    let mut seen = BTreeMap::new();
    let mut longest = 0;
    for cj in cj0.max(0)..=cj1.min(i32::from(CELLS_Y) - 1) {
        for ci in ci0..=ci1 {
            let Some(raw) = table(ci.rem_euclid(i32::from(CELLS_X)), cj) else {
                continue;
            };
            if raw.len() > MAX_ROWS {
                return Err("snow pack: too many rows");
            }
            if !raw.iter().any(|r| r[1] > 0 || r[3] > 0) {
                continue;
            }
            // First occurrence in row-major order wins. Deduplicate on
            // original rows before sorting or adding zero padding.
            let id = if let Some(&n) = seen.get(raw) {
                n
            } else {
                if tables.len() >= MAX_TABLES {
                    return Err("snow pack: too many visible tables");
                }
                let n = tables.len() as i32;
                tables.push(checked_rows(raw)?);
                seen.insert(raw, n);
                longest = longest.max(raw.len());
                // NO_ROAD repeats all five 8/8 shares in each zone, no ice.
                let mut count = [8; 17];
                count[0] = raw.len() as i32;
                count[16] = 0;
                counts.push(count);
                n
            };
            if idx.is_empty() {
                idx = vec![vec![-1; width]; height];
            }
            idx[(cj - cj0) as usize][(ci - ci0) as usize] = id;
        }
    }
    if tables.is_empty() {
        return Ok(None);
    }
    drop(seen);
    for rows in &mut tables {
        rows.resize(longest, [0; 6]);
    }
    let mut win = Window {
        ci0,
        cj0,
        idx,
        tables,
        counts,
        key: String::new(),
    };
    win.key = win.signature();
    Ok(Some(win))
}

#[cfg(test)]
mod tests {
    use super::*;

    const HERE: [f64; 4] = [35., 106., 35.25, 106.25];

    #[test]
    fn captured_pack_keys_include_unwrapped_shape_and_location() {
        // First covered band and the sixteen higher bands from the dev
        // sample shard, seed 1, six cells, 2026-11-29 00 UTC.
        let mut rows: [[i64; 6]; 17] =
            std::array::from_fn(|i| [i as i64 * 150 - 450, 8, 6, 8, 6, 0]);
        rows[0] = [-450, 8, 5, 8, 4, 0];
        rows[1][4] = 5;
        let home = window(HERE, |i, j| ((i, j) == (1144, 219)).then_some(&rows[..]))
            .unwrap()
            .unwrap();
        assert_eq!(home.key, "abb91fd00e438b120522");
        assert_eq!((home.ci0, home.cj0), (1143, 218));
        assert_eq!(home.idx[1], [-1, 0, -1, -1]);
        let edge = |i, j| (j == 219 && i >= 1438).then_some(&rows[..]);
        let west = window([35., -180., 35.25, -179.75], edge).unwrap().unwrap();
        let east = window([35., 179.75, 35.25, 180.], edge).unwrap().unwrap();
        assert_eq!(west.key, "c70c3c0eb87ea1fba612");
        assert_eq!(east.key, "f387f8e5408446561d4f");
        assert_eq!(east.idx[1], [0, 0, -1, -1]);
        assert_eq!(east.tables.len(), 1);
        assert_eq!(west.ci0, -1);
    }

    #[test]
    fn sorts_and_pads_after_first_seen_deduplication() {
        let a = [[0, 0, 0, 1, 1, 0]];
        let b = [[150, 2, 1, 0, 0, 3], [-150, 0, 0, 0, 0, 0]];
        let win = window(HERE, |i, _| Some(if i % 2 == 0 { &b[..] } else { &a[..] }))
            .unwrap()
            .unwrap();
        assert_eq!(win.idx, vec![vec![0, 1, 0, 1]; 4]);
        assert_eq!(win.tables[0][1], [0; 6]);
        assert_eq!(win.tables[1][0][0], -150);
        assert_eq!(win.counts[0][0], 1);
        assert_eq!(win.counts[1][0], 2);
        assert_eq!(win.counts[1][1..16], [8; 15]);
        assert_eq!(win.counts[1][16], 0);
    }

    #[test]
    fn empty_windows_have_no_cache_key_and_invalid_inputs_are_bounded() {
        assert!(window(HERE, |_, _| Some(&[[0; 6]])).unwrap().is_none());
        for bounds in [
            [1., 0., 0., 0.],
            [0., 0., f64::NAN, 0.],
            [0., -181., 0., 0.],
            [-91., 0., 0., 0.],
            [0., 0., 0., f64::INFINITY],
        ] {
            assert!(window(bounds, |_, _| panic!("unbounded lookup")).is_err());
        }
        let check = |r: &[[i64; 6]]| window(HERE, |_, _| Some(r)).is_err();
        assert!(check(&[[0, 1, 0, 0, 0, 0]; 41]));
        assert!(check(&[[0, 1, 0, 0, 0, 0]; 2]));
        assert!(check(&[[i64::MAX, 1, 0, 0, 0, 0]]));
        assert!(check(&[[0, 1, 0, 9, 0, 0]]));
        assert!(check(&[[0, 1, 0, 1, 7, 0]]));
        assert!(check(&[[0, 1, 0, 1, 0, 4]]));
    }
}
