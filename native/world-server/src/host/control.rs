//! The warm-ahead board: earthfast's own source, and what only the native server adds to it.
#[path = "../../../earthfast/src/host/control/core.rs"]
mod core;
pub use core::*;

impl<T> Default for Latest<T> {
    fn default() -> Self {
        Self::new()
    }
}

/// Read a cached plan, otherwise plan only in the producing lane when
/// another process is not already doing so. A failed probe is best effort.
pub fn available<E>(
    read_only: bool,
    has: impl FnOnce() -> Result<bool, E>,
    busy: impl FnOnce() -> Result<bool, E>,
) -> Result<bool, E> {
    Ok(has()? || (!read_only && !busy()?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_only_never_checks_busy() {
        assert_eq!(
            available(true, || Ok::<_, ()>(false), || panic!()),
            Ok(false)
        );
        assert_eq!(
            available(false, || Ok::<_, ()>(true), || panic!()),
            Ok(true)
        );
        assert_eq!(
            available(false, || Ok::<_, ()>(false), || Ok(true)),
            Ok(false)
        );
    }
}
