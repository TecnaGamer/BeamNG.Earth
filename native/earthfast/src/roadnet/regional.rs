//! How far the mapped surfaces of a cell's roads stand for all of them. No Python and no NumPy in here: the native server
//! compiles this same file (world-server's terrain/roads/regional.rs).
use std::collections::HashSet;

/// roads.REGIONAL_US_TAGGED's share, by length, of the roads (id, has a surface value, length m) with a value; each id
/// once, its first copy. None without such roads.
pub fn tagged_share<'a>(rows: impl Iterator<Item = (&'a str, bool, f64)>) -> Option<f64> {
    let mut seen = HashSet::new();
    let (mut tagged, mut all) = (0.0, 0.0);
    for (id, has, len) in rows {
        if !len.is_finite() || !seen.insert(id) {
            continue;
        }
        all += len;
        if has {
            tagged += len;
        }
    }
    (all > 0.0).then(|| tagged / all)
}
