//! Dataset host policy, shared by build-pinned and independently verified shards.
pub(super) fn data_root(url: &str) -> Option<&str> {
    if url.len() > 8 && url.starts_with("https://") {
        Some(url.trim_end_matches('/'))
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_original_url_rules() {
        assert_eq!(data_root("https://"), None);
        assert_eq!(data_root("https:///"), Some("https:"));
        assert_eq!(data_root("https://host/ä///"), Some("https://host/ä"));
        assert_eq!(data_root("http://host/"), None);
    }
}

pub(super) fn refresh(now: f64, at: f64, ttl: f64) -> bool {
    now - at >= ttl
}

/// With one missing timestamp, trust the manifest on first inspection. Once
/// skew has been observed the forced check must actually verify the deploy.
pub(super) fn different_deploy(
    manifest: Option<f64>,
    shard: Option<f64>,
    tolerance: f64,
    forced: bool,
) -> bool {
    match (manifest, shard) {
        (Some(m), Some(s)) => (s - m).abs() > tolerance,
        _ => forced,
    }
}

#[cfg(test)]
mod deadlines {
    use super::*;
    #[test]
    fn ttl_is_inclusive_but_deploy_skew_is_strict() {
        assert!(refresh(60.0, 0.0, 60.0));
        assert!(!refresh(59.99, 0.0, 60.0));
        assert!(!different_deploy(Some(0.), Some(1800.), 1800., false));
        assert!(different_deploy(Some(1801.), Some(0.), 1800., false));
        assert!(!different_deploy(None, Some(1801.), 1800., false));
        assert!(different_deploy(None, Some(1801.), 1800., true));
    }
}
