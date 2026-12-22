//! Beck et al. (2023), 1991–2020 Köppen-Geiger classes, CC BY 4.0.
//! Coastal votes are resolved at build time. The index and runs are
//! read-only executable data, accessed on demand without a runtime grid.

const OFFSETS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/koppen-offsets.bin"));
const RUNS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/koppen-runs.bin"));

/// Preserve climate.py's division by 0.1 at cell boundaries.
pub fn class(lat: f64, lon: f64) -> u8 {
    let y = (((90. - lat) / 0.1) as usize).min(1799);
    let x = ((lon + 180.).rem_euclid(360.) / 0.1) as usize % 3600;
    let group = 2 * y + x / 1800;
    let offset = |i| u32::from_le_bytes(OFFSETS.as_chunks::<4>().0[i]) as usize;
    let runs = &RUNS.as_chunks::<2>().0[offset(group)..offset(group + 1)];
    let column = (x % 1800) as u16;
    let index = runs.partition_point(|&word| u16::from_le_bytes(word) >> 5 <= column);
    runs[index][0] & 31
}

pub fn regime(lat: f64, lon: f64) -> i64 {
    crate::snow::regime_of_koppen(i64::from(class(lat, lon)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coast_votes_wrap_and_choose_lowest_tied_class() {
        // Both sites on the meridian are sea pixels. The first ties 6
        // with 7, the second ties 6 with 8.
        assert_eq!(class(38.25, -0.05), 6);
        assert_eq!(class(38.35, 0.05), 6);
        assert_eq!(class(71.85, -179.95), 29);
        assert_eq!(class(71.85, 180.05), 29);
        assert_eq!(class(90., 0.), 0);
        assert_eq!(class(-90., 180.), 30);
    }

    #[test]
    fn regimes_use_site_class() {
        assert_eq!(regime(0., 0.), 0);
        assert_eq!(regime(37.75, -122.42), 1);
        assert_eq!(regime(41.88, -87.62), 2);
        assert_eq!(regime(-90., 0.), 4);
    }
}
