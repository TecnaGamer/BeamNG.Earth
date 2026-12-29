//! Two-class startup transaction. Both writes must be verified by the host.
//! The host must still have the snapshot's single-threaded view of the process.
#[derive(Debug, PartialEq, Eq)]
pub(super) enum Outcome {
    Applied,
    Restored,
    Unconfirmed(String),
}

/// Do not expose a failed plan's masks, thread cap or sibling grouping, even
/// when the starting set was successfully restored. A failed restoration
/// needs a fresh observation for diagnostics, never a third write.
pub(super) fn assign<T, E>(
    server: &T,
    original: &T,
    mut set_and_verify: impl FnMut(&T) -> Result<bool, E>,
    observe: impl FnOnce() -> Result<Vec<i64>, E>,
) -> Result<Outcome, E> {
    if set_and_verify(server)? {
        return Ok(Outcome::Applied);
    }
    if set_and_verify(original)? {
        return Ok(Outcome::Restored);
    }
    let mut ids = observe()?;
    let mask = if ids.is_empty() {
        "unknown".into()
    } else {
        ids.sort_unstable();
        ids.iter().map(i64::to_string).collect::<Vec<_>>().join(",")
    };
    Ok(Outcome::Unconfirmed(format!(
        "the two-class split did not read back and the start CPU set was not confirmed back (on CPUs {mask})"
    )))
}
