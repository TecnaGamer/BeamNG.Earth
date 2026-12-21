//! Server profile policy shared by source and packaged supervisors. Folder
//! joins and drive classification use the host's actual platform rules.
#[derive(Debug, PartialEq)]
pub enum Profile<P> {
    Served(P),
    DriveRelative(P),
}

/// Check the raw supervisor token and the final parsed --user-dir. Joining
/// first could turn C:profile into a seemingly safe absolute path.
pub fn resolve<P: Clone, E>(
    windows: bool,
    supervisor: &P,
    selected: P,
    mut drive_relative: impl FnMut(&P) -> Result<bool, E>,
    join: impl FnOnce(P) -> Result<P, E>,
) -> Result<Profile<P>, E> {
    if windows {
        for raw in [supervisor, &selected] {
            if drive_relative(raw)? {
                return Ok(Profile::DriveRelative(raw.clone()));
            }
        }
    }
    Ok(Profile::Served(join(selected)?))
}

/// The launcher additionally suppresses its default during tests. Consult
/// earthd's existing rule for CI and the environment opt-out.
pub fn default_telemetry<E>(
    testing: bool,
    allowed: impl FnOnce() -> Result<bool, E>,
) -> Result<bool, E> {
    Ok(!testing && allowed()?)
}

pub fn append_telemetry(enabled: bool, offline: bool, explicit: bool) -> bool {
    enabled && !offline && !explicit
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raw_drive_rejected_before_join() {
        for (own, selected) in [("C:x", "D:/ok"), ("C:/ok", "C:x")] {
            assert_eq!(
                resolve::<_, ()>(
                    true,
                    &own,
                    selected,
                    |path| Ok(*path == "C:x"),
                    |_| panic!()
                ),
                Ok(Profile::DriveRelative("C:x"))
            );
        }
    }
    #[test]
    fn posix_keeps_literal_components() {
        let got = resolve::<_, ()>(false, &"D:profile", "/a/link/../b", |_| panic!(), Ok);
        assert_eq!(got, Ok(Profile::Served("/a/link/../b")));
    }
    #[test]
    fn tests_never_enable_the_default() {
        assert_eq!(default_telemetry::<()>(true, || panic!()), Ok(false));
        for allowed in [true, false] {
            assert_eq!(default_telemetry::<()>(false, || Ok(allowed)), Ok(allowed));
        }
    }
    #[test]
    fn explicit_options_and_offline_always_win() {
        assert!(append_telemetry(true, false, false));
        assert!(!append_telemetry(false, false, false));
        assert!(!append_telemetry(true, true, false));
        assert!(!append_telemetry(true, false, true));
    }
}
