//! Dataset host policy, shared by build-pinned and independently verified shards.
pub(super) fn data_root(url: &str) -> Option<&str> {
    if url.len() > 8 && url.starts_with("https://") {
        Some(url.trim_end_matches('/'))
    } else {
        None
    }
}

pub(super) enum Failure<E> {
    Terminal(E),
    Retry(E),
}

pub(super) enum FetchError<E> {
    Single(E),
    Both { primary: E, pages: E },
}

/// A missing shard or deferred request is authoritative. Only a transient host
/// failure can use Pages, and a failed retry must preserve the original fault.
pub(super) fn fetch<T, E>(
    has_host: bool,
    host: impl FnOnce() -> Result<T, Failure<E>>,
    pages: impl FnOnce() -> Result<T, Failure<E>>,
) -> Result<T, FetchError<E>> {
    let primary = if has_host {
        match host() {
            Ok(bytes) => return Ok(bytes),
            Err(Failure::Terminal(e)) => return Err(FetchError::Single(e)),
            Err(Failure::Retry(e)) => Some(e),
        }
    } else {
        None
    };
    pages().map_err(|failure| match (primary, failure) {
        (Some(primary), Failure::Retry(pages)) => FetchError::Both { primary, pages },
        (_, Failure::Terminal(e) | Failure::Retry(e)) => FetchError::Single(e),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mirror_must_not_hide_first_error() {
        let result = fetch::<(), _>(
            true,
            || Err(Failure::Retry(503)),
            || Err(Failure::Retry(404)),
        );
        assert!(matches!(
            result,
            Err(FetchError::Both {
                primary: 503,
                pages: 404
            })
        ));
        let result = fetch::<(), _>(true, || Err(Failure::Terminal(404)), || panic!());
        assert!(matches!(result, Err(FetchError::Single(404))));
        assert_eq!(fetch::<_, ()>(false, || panic!(), || Ok(7)).ok(), Some(7));
    }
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
