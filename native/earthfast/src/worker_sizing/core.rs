//! Decisions for the server's worker processes. CPU/RAM samples and the
//! player's overrides come from the host. No ambient environment reads.
#[derive(Clone, Copy)]
pub struct Counts {
    pub roads: i64,
    pub workers: i64,
}

pub struct Defaults {
    pub normal: Counts,
    pub small: Counts,
    pub lean: Counts,
}

#[derive(Default, Debug, PartialEq)]
pub struct Changes {
    pub roads: Option<i64>,
    pub workers: Option<i64>,
}

impl Defaults {
    /// First apply small-machine defaults. The tier read happens after
    /// this, before a lean or compact layout can further lower the counts.
    pub fn small_changes(&self, requested: Counts) -> Changes {
        Changes {
            roads: (requested.roads == self.normal.roads).then_some(self.small.roads),
            workers: (requested.workers == self.normal.workers).then_some(self.small.workers),
        }
    }
    pub fn tier_changes(&self, current: Counts, tier: &str, compact: bool) -> Changes {
        let lean = matches!(tier, "lean" | "emergency");
        Changes {
            roads: (lean && [self.normal.roads, self.small.roads].contains(&current.roads))
                .then_some(self.lean.roads),
            workers: ((lean || (tier == "small" && compact))
                && [self.normal.workers, self.small.workers].contains(&current.workers))
            .then_some(self.lean.workers),
        }
    }
}

pub fn trim(tier: &str, enabled: bool) -> bool {
    tier == "emergency" && enabled
}
pub fn label(tier: &str) -> &'static str {
    match tier {
        "lean" => "low-memory",
        "emergency" => "very low memory",
        _ => "small",
    }
}

pub fn desktop_roads(preferred: i64, cap: Option<i64>) -> i64 {
    cap.map_or(preferred, |n| n.min(preferred))
}
pub fn expand(gb: f64) -> bool {
    gb >= 24.
}

/// The far pool can expand for a paused map or a loading boost. The
/// caller preserves the normal worker floor even on a small CPU set.
pub fn desktop_capacity(
    cpus: i64,
    max: i64,
    ram_cap: Option<i64>,
    cores: i64,
    per_core: i64,
) -> i64 {
    let pinned = cores.saturating_mul(per_core);
    cpus.saturating_sub(4)
        .min(max)
        .min(ram_cap.unwrap_or(99))
        .min(if pinned == 0 { 99 } else { pinned })
}

pub fn far_limit<E>(
    views: impl IntoIterator<Item = Result<bool, E>>,
    boost: impl FnOnce() -> Result<bool, E>,
) -> Result<&'static str, E> {
    for view in views {
        if view? {
            return Ok("far_max");
        }
    }
    Ok(if boost()? { "far_max" } else { "far_drive" })
}

pub enum InvalidMemory {
    Nan,
    Infinite,
}
fn slots(gb: f64, per: f64) -> Result<i64, InvalidMemory> {
    let n = gb / per;
    if n.is_nan() {
        Err(InvalidMemory::Nan)
    } else if n.is_infinite() {
        Err(InvalidMemory::Infinite)
    } else {
        Ok(n as i64)
    }
}
pub struct Pool {
    pub keep: i64,
    pub maximum: i64,
    pub per_total: f64,
    pub per_free: f64,
}
impl Pool {
    /// The game keeps its own memory while paused. Bound work by free
    /// RAM as well as installed RAM to avoid driving it into swap.
    pub fn size(&self, cpus: i64, gb: f64, free: Option<f64>) -> Result<i64, InvalidMemory> {
        let available = match free {
            Some(n) => slots(n, self.per_free)?,
            None => self.maximum,
        };
        Ok(self
            .maximum
            .min(cpus.saturating_sub(self.keep))
            .min(slots(gb, self.per_total)?)
            .min(available)
            .max(2))
    }
}

pub fn threads(cpus: i64, affinity: Option<i64>) -> i64 {
    affinity.map_or(cpus, |n| n.min(cpus))
}
pub fn lean(setting: &str) -> Option<i64> {
    match setting {
        "1" => Some(1),
        "2" => Some(2),
        "4" => Some(4),
        _ => None,
    }
}
pub fn sharing(stage: Option<&str>, fanout: Option<&str>) -> bool {
    stage == Some("on") || fanout == Some("on")
}
pub fn photo_override(setting: &str) -> Option<bool> {
    if setting.eq_ignore_ascii_case("on") {
        Some(true)
    } else if setting.eq_ignore_ascii_case("off") {
        Some(false)
    } else {
        None
    }
}
pub fn photo(cpus: i64, threshold: i64, small: bool) -> bool {
    cpus >= threshold && !small
}
pub fn prefetch<E>(
    cpus: i64,
    gb: f64,
    min_cpus: i64,
    min_gb: f64,
    small: impl FnOnce() -> Result<bool, E>,
) -> Result<i64, E> {
    Ok(if cpus >= min_cpus && gb >= min_gb && !small()? {
        2
    } else {
        1
    })
}
pub fn prefetch_override(n: i64) -> i64 {
    n.clamp(1, 4)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn keep_manual_counts() {
        let rules = Defaults {
            normal: Counts {
                roads: 2,
                workers: 3,
            },
            small: Counts {
                roads: 2,
                workers: 2,
            },
            lean: Counts {
                roads: 1,
                workers: 1,
            },
        };
        let explicit = Counts {
            roads: 0,
            workers: 4,
        };
        assert_eq!(rules.small_changes(explicit), Changes::default());
        assert_eq!(
            rules.tier_changes(explicit, "emergency", true),
            Changes::default()
        );
        assert_eq!(
            rules.tier_changes(rules.small, "small", true),
            Changes {
                roads: None,
                workers: Some(1)
            }
        );
        assert_eq!(
            rules.tier_changes(rules.small, "lean", false),
            Changes {
                roads: Some(1),
                workers: Some(1)
            }
        );
        assert!(!trim("lean", true));
    }
    #[test]
    fn independent_limits() {
        let pool = Pool {
            keep: 2,
            maximum: 24,
            per_total: 2.,
            per_free: 1.5,
        };
        assert_eq!(pool.size(64, 128., Some(6.)).ok(), Some(4));
        assert_eq!(pool.size(8, 128., None).ok(), Some(6));
        assert_eq!(pool.size(i64::MIN, 128., None).ok(), Some(2));
        assert_eq!(desktop_capacity(16, 10, None, i64::MAX, 2), 10);
        assert_eq!(desktop_capacity(16, 10, Some(5), 2, 2), 4);
        assert_eq!(desktop_capacity(16, 10, Some(5), 0, 2), 5);
        assert_eq!(threads(32, Some(6)), 6);
    }
    #[test]
    fn unnecessary_callbacks_are_skipped() {
        assert_eq!(prefetch::<()>(8, 64., 12, 24., || panic!()), Ok(1));
        assert_eq!(
            far_limit::<()>([Ok(true), Err(())], || panic!()),
            Ok("far_max")
        );
        assert_eq!(photo_override("OFF"), Some(false));
        assert_eq!(lean(" 2 "), None);
        assert_eq!(prefetch_override(-8), 1);
    }
}
