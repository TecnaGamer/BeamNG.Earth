//! Far texture refresh policy. Keep selection order even when a tile was
//! both sent and shown. Sent keys are local to a connection, shown slots
//! include the anchor (or the shared global anchor).
pub fn visible<K, T, S>(
    desired: impl Iterator<Item = (K, T)>,
    slot: impl Fn(&K) -> S,
    shown: impl Fn(&S) -> bool,
    sent: impl Fn(&K) -> bool,
) -> impl Iterator<Item = (S, T)> {
    desired.filter_map(move |(key, tile)| {
        let ck = slot(&key);
        (shown(&ck) || sent(&key)).then_some((ck, tile))
    })
}

/// Some(true) requests a refresh unconditionally. None needs a terrain
/// query before deciding. A coarse tile can stay coarse behind the ridge.
pub fn texture_short(current: i64, needed: i64, coarse: bool) -> Option<bool> {
    if current < needed {
        Some(true)
    } else if coarse {
        None
    } else {
        Some(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sent_or_shown_once_in_desired_order() {
        let rows = [(5, "global"), (3, "both"), (2, "sent"), (1, "old")];
        let got: Vec<_> = visible(
            rows.into_iter(),
            |&key| (if key == 5 { -1 } else { 2 }, key),
            |slot| [(-1, 5), (2, 3), (1, 1)].contains(slot),
            |key| [2, 3].contains(key),
        )
        .collect();
        assert_eq!(
            got,
            [((-1, 5), "global"), ((2, 3), "both"), ((2, 2), "sent")]
        );
    }

    #[test]
    fn a_short_texture_never_probes_terrain() {
        for coarse in [true, false] {
            assert_eq!(texture_short(127, 128, coarse), Some(true));
        }
    }

    #[test]
    fn only_coarse_needs_visibility_at_or_above_target() {
        for current in [128, 256] {
            assert_eq!(texture_short(current, 128, true), None);
            assert_eq!(texture_short(current, 128, false), Some(false));
        }
    }
}
