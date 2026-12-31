//! Decisions shared by snow pack readers. Short names are only lookup hints.
//! The session ID and the digest verified on every read remain full length.

pub fn namespace(source: &[u8]) -> (String, String) {
    use crate::snowpack::{hex, sha256};
    let digest = hex(&sha256(source));
    let folder = digest[..8].to_owned();
    (digest, folder)
}

pub fn filename(name: &str, digest: &str, suffix: &str) -> String {
    format!("{name}-{digest:.12}.{suffix}")
}

/// Use the difference of the original readings. Integer clocks may have
/// more precision than converting each timestamp separately would keep.
pub fn hold_clock(back: f64, limit: f64) -> bool {
    back > 0. && back <= limit
}

pub fn hour(utc: i64, start: i64, hours: i64, hold: i64) -> Option<i64> {
    let elapsed = utc.checked_sub(start)?;
    (elapsed >= 0 && elapsed < hours.checked_add(hold)?).then(|| elapsed.min(hours - 1))
}

/// parse_index guarantees strictly increasing starts. Try active builds
/// newest first, then held builds in the same order, without sorting.
pub fn candidates(windows: &[(i64, i64)], utc: i64, hold: i64) -> Vec<usize> {
    let mut result = Vec::new();
    for held in [false, true] {
        for (i, &(start, hours)) in windows.iter().enumerate().rev() {
            if let Some(dt) = utc.checked_sub(start) {
                if dt >= 0 && dt < hours.saturating_add(hold) && (dt >= hours) == held {
                    result.push(i);
                }
            }
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn active_before_newer_held_and_exclude_expired() {
        let windows = [(0, 6), (24, 36), (30, 6), (36, 6), (44, 1), (51, 36)];
        assert_eq!(candidates(&windows, 50, 24), [1, 4, 3, 2]);
        assert_eq!(candidates(&windows, 60, 24), [5, 4, 3, 1]);
        assert!(candidates(&windows, -1, 24).is_empty());
    }
    #[test]
    fn end_of_hold_is_exclusive() {
        for (t, h) in [
            (9, None),
            (10, Some(0)),
            (45, Some(35)),
            (46, Some(35)),
            (69, Some(35)),
            (70, None),
        ] {
            assert_eq!(hour(t, 10, 36, 24), h);
        }
        assert_eq!(hour(i64::MIN, 10, 36, 24), None);
    }
    #[test]
    fn hold_small_backsteps_only() {
        for gap in [-10., 0., 301., f64::NAN] {
            assert!(!hold_clock(gap, 300.));
        }
        for gap in [0.01, 300.] {
            assert!(hold_clock(gap, 300.));
        }
    }
    #[test]
    fn short_names_do_not_truncate_identity() {
        let (hash, dir) = namespace(b"abc");
        assert_eq!(
            hash,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(dir, "ba7816bf");
        assert_eq!(
            filename("manifest", &hash, "json"),
            "manifest-ba7816bf8f01.json"
        );
        assert_eq!(filename("2-31", &hash, "bsp"), "2-31-ba7816bf8f01.bsp");
    }
}
