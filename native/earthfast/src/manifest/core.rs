/// A missing pin gets one disk check unless its caller specifies a retry
/// interval. The deadline itself is still inside the suppression window.
pub(super) fn pin_recheck_due(now: f64, last: f64, interval: f64) -> bool {
    use std::cmp::Ordering;
    matches!(
        (now - last).partial_cmp(&interval),
        Some(Ordering::Greater) | None
    )
}

/// Refreshing a stale pin never replaces the running session's choice. The
/// owner schedules the next refresh at the earliest eligible wall-clock time.
pub(super) fn pin_refresh_at(now: f64, ttl: f64, age: f64) -> f64 {
    let remaining = ttl - age;
    now + if remaining > 0.0 { remaining } else { 0.0 }
}

#[cfg(test)]
mod state_tests {
    use super::{pin_recheck_due, pin_refresh_at};

    #[test]
    fn a_recheck_is_strictly_after_the_interval() {
        assert!(!pin_recheck_due(10.125, 8.125, 2.0));
        assert!(pin_recheck_due(10.126, 8.125, 2.0));
        assert!(!pin_recheck_due(5.0, 8.125, 0.0));
        assert!(pin_recheck_due(5.0, 5.0, -0.1));
        assert!(pin_recheck_due(5.0, 5.0, f64::NAN));
    }

    #[test]
    fn pin_refresh_respects_age_and_future_timestamps() {
        assert_eq!(pin_refresh_at(11.0, 8.0, 2.25), 16.75);
        assert_eq!(pin_refresh_at(11.0, 8.0, -0.5), 19.5);
        assert_eq!(pin_refresh_at(11.0, 8.0, 8.0), 11.0);
        assert_eq!(pin_refresh_at(11.0, 8.0, 9.0), 11.0);
        assert_eq!(pin_refresh_at(11.0, 8.0, f64::NAN), 11.0);
    }
}

// Under the manifest lock, only the first caller that finds neither a
// decision nor a pending event is allowed to start a network request.
#[derive(Debug, PartialEq)]
pub(super) enum FirstRequest<M, E> {
    Decided(M),
    Wait(E),
    Fetch,
}

pub(super) fn first_request<M, E, Error>(
    decided: Option<M>,
    in_flight: impl FnOnce() -> Result<Option<E>, Error>,
    publish_event: impl FnOnce() -> Result<(), Error>,
) -> Result<FirstRequest<M, E>, Error> {
    if let Some(value) = decided {
        return Ok(FirstRequest::Decided(value));
    }
    if let Some(event) = in_flight()? {
        return Ok(FirstRequest::Wait(event));
    }
    publish_event()?;
    Ok(FirstRequest::Fetch)
}

#[cfg(test)]
mod first_request_tests {
    use super::{first_request, FirstRequest};

    #[test]
    fn no_data_is_a_decision() {
        let result = first_request::<_, (), ()>(
            Some(None::<String>),
            || panic!("already decided"),
            || panic!("already decided"),
        );
        assert_eq!(result, Ok(FirstRequest::Decided(None)));
    }

    #[test]
    fn waiters_keep_the_original_event() {
        let result =
            first_request::<(), _, ()>(None, || Ok(Some(7)), || panic!("existing request"));
        assert_eq!(result, Ok(FirstRequest::Wait(7)));
    }

    #[test]
    fn publish_before_fetch_and_propagate_failure() {
        let mut published = false;
        let result = first_request::<(), (), ()>(
            None,
            || Ok(None),
            || {
                published = true;
                Ok(())
            },
        );
        assert_eq!(result, Ok(FirstRequest::Fetch));
        assert!(published);
        let result = first_request::<(), (), _>(None, || Ok(None), || Err("event"));
        assert_eq!(result, Err("event"));
    }
}
