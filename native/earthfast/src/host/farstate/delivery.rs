//! Far tile publication policy shared by the host and the native server.

pub fn wanted(same_slot: bool, desired: bool, shown: bool, sent: bool) -> bool {
    same_slot && desired && !shown && !sent
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Publication {
    Failed,
    Retry,
    Renew,
    Cached,
    Fresh,
}

/// A failed writer can leave a usable published record. Only warn when
/// actually delivering it, after checking the material lease.
pub fn publication(failed: bool, cached: bool, published: bool, renew: bool) -> Publication {
    // A record seen on the writer-error path can be evicted before delivery.
    if failed && cached && !published {
        return Publication::Retry;
    }
    match (failed, published, renew) {
        (true, false, _) => Publication::Failed,
        (false, false, _) => Publication::Retry,
        (_, true, true) => Publication::Renew,
        (true, true, false) => Publication::Cached,
        (false, true, false) => Publication::Fresh,
    }
}

pub fn check_texture(material: bool, stale: bool, first_ramp: bool) -> bool {
    material && !stale && !first_ramp
}

pub fn progress(sent: i64) -> bool {
    sent % 50 == 0
}

pub fn fits(pending: usize, bytes: usize, limit: usize) -> bool {
    pending.checked_add(bytes).is_some_and(|n| n <= limit)
}

#[cfg(test)]
mod tests {
    use super::{Publication::*, *};

    #[test]
    fn superseded_errors_cannot_block_the_active_key() {
        for mask in 0..16 {
            assert_eq!(
                wanted(mask & 1 != 0, mask & 2 != 0, mask & 4 != 0, mask & 8 != 0),
                mask == 3
            );
        }
    }

    #[test]
    fn publication_and_ownership_precede_delivery() {
        assert_eq!(publication(true, false, false, false), Failed);
        assert_eq!(publication(true, true, false, false), Retry);
        assert_eq!(publication(false, false, false, false), Retry);
        assert_eq!(publication(false, false, true, true), Renew);
        assert_eq!(publication(true, true, true, true), Renew);
        assert_eq!(publication(true, true, true, false), Cached);
        assert_eq!(publication(false, false, true, false), Fresh);
    }

    #[test]
    fn ramp_and_material_gate_the_texture_probe() {
        for mask in 0..8 {
            assert_eq!(
                check_texture(mask & 1 != 0, mask & 2 != 0, mask & 4 != 0),
                mask == 1
            );
        }
        assert_eq!(
            (1..=101).filter(|&n| progress(n)).collect::<Vec<_>>(),
            [50, 100]
        );
    }

    #[test]
    fn exact_buffer_limit_and_overflow() {
        assert!(fits(39, 3, 42));
        assert!(!fits(39, 4, 42));
        assert!(!fits(usize::MAX, 1, usize::MAX));
    }
}
