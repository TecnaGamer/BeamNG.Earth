//! A generation has one read and at most one checked serialization.
//! A partial read must never be handed to the installer or worker.
pub fn read_snapshot<T, U, E>(
    read: impl FnOnce() -> Result<Option<T>, E>,
    encode: impl FnOnce(&T) -> Result<Option<U>, E>,
) -> Result<Option<(T, U)>, E> {
    let Some(settings) = read()? else {
        return Ok(None);
    };
    Ok(encode(&settings)?.map(|checked| (settings, checked)))
}

pub fn ground_fallback(mode: &str) -> &'static str {
    match mode {
        "off" | "0" | "no" | "false" => "launcher.settings.groundPhotosFallback",
        _ => "launcher.settings.groundGeneratedFallback",
    }
}

/// Consult the saved cache only if the server accepted the player's options
/// and parsed no cache argument. An empty explicit argument is still explicit.
pub fn refresh_cache(refused: bool, explicit: bool) -> bool {
    !refused && !explicit
}

/// A failed publication must drop inherited and partially written restart
/// marks. Keep the original error for the user-facing diagnostic.
pub fn publish<E>(
    write: impl FnOnce() -> Result<(), E>,
    recoverable: impl FnOnce(&E) -> bool,
    clear: impl FnOnce() -> Result<(), E>,
    report: impl FnOnce(E) -> Result<(), E>,
) -> Result<(), E> {
    if let Err(error) = write() {
        if !recoverable(&error) {
            return Err(error);
        }
        clear()?;
        report(error)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_second_view() {
        assert_eq!(
            read_snapshot::<_, _, ()>(|| Ok(Some(1)), |d| Ok(Some(d + 1))),
            Ok(Some((1, 2)))
        );
        assert_eq!(
            read_snapshot::<_, u32, ()>(|| Ok(Some(1)), |_| Ok(None)),
            Ok(None)
        );
        assert_eq!(
            read_snapshot::<u32, u32, ()>(|| Ok(None), |_| panic!()),
            Ok(None)
        );
        assert_eq!(
            read_snapshot::<_, u32, _>(|| Ok(Some(1)), |_| Err("stop")),
            Err("stop")
        );
    }
    #[test]
    fn only_a_default_cache_is_refreshed() {
        assert!(refresh_cache(false, false));
        assert!(!refresh_cache(false, true));
        assert!(!refresh_cache(true, false));
    }
    #[test]
    fn photo_overrides() {
        for mode in ["off", "0", "no", "false"] {
            assert!(ground_fallback(mode).ends_with("PhotosFallback"));
        }
        assert!(ground_fallback("on").ends_with("GeneratedFallback"));
    }
    #[test]
    fn failed_publication_clears_partial_marks() {
        let marks = std::cell::Cell::new(true);
        publish(
            || Err("failed"),
            |_| true,
            || {
                marks.set(false);
                Ok(())
            },
            |e| {
                assert_eq!(e, "failed");
                assert!(!marks.get());
                Ok(())
            },
        )
        .unwrap();
        assert!(!marks.get());
        assert_eq!(
            publish(|| Err("stop"), |_| false, || panic!(), |_| panic!()),
            Err("stop")
        );
        publish::<()>(|| Ok(()), |_| panic!(), || panic!(), |_| panic!()).unwrap();
    }
}
