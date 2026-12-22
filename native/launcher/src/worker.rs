//! A failed Windows worker startup can be attributed to a lost parent only
//! when the innermost frame is multiprocessing's pipe copy and the parent
//! was positively identified as gone. All other failures must propagate.
pub const MESSAGE: &str = "worker process: its server process ended before it started; exiting\n";

pub fn handle_copy(package: &str, file: &str, function: &str) -> bool {
    package == "multiprocessing"
        && matches!(
            (file, function),
            ("reduction.py", "duplicate") | ("spawn.py", "spawn_main")
        )
}

pub fn orphan<P, E>(
    handle_copy: bool,
    parent: impl FnOnce() -> Result<Option<P>, E>,
    gone: impl FnOnce(P) -> Result<bool, E>,
) -> Result<bool, E> {
    if !handle_copy {
        return Ok(false);
    }
    match parent()? {
        Some(pid) => gone(pid),
        None => Ok(false),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_two_matching_worker_frames() {
        assert!(handle_copy("multiprocessing", "spawn.py", "spawn_main"));
        assert!(handle_copy("multiprocessing", "reduction.py", "duplicate"));
        assert!(!handle_copy("multiprocessing", "spawn.py", "duplicate"));
        assert!(!handle_copy("multiprocessing", "spawn.py", "_main"));
        assert!(!handle_copy("extension", "reduction.py", "duplicate"));
    }

    #[test]
    fn unrelated_or_missing_parent_never_probes() {
        assert_eq!(
            orphan::<u32, ()>(false, || panic!(), |_| panic!()),
            Ok(false)
        );
        assert_eq!(
            orphan::<u32, ()>(true, || Ok(None), |_| panic!()),
            Ok(false)
        );
    }

    #[test]
    fn require_positive_probe() {
        for result in [Ok(false), Ok(true), Err(5)] {
            assert_eq!(
                orphan(
                    true,
                    || Ok(Some(42)),
                    |pid| {
                        assert_eq!(pid, 42);
                        result
                    }
                ),
                result
            );
        }
        assert_eq!(orphan::<u32, _>(true, || Err(87), |_| panic!()), Err(87));
    }
}
