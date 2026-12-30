//! Process observations used during Steam handoff and while the renderer
//! chooser is open. The main game PID query has a different exit policy.
use super::core;

#[derive(Clone, Copy)]
pub(super) enum Task {
    Steam,
    Launcher,
}

impl Task {
    pub(super) fn command(self) -> [&'static str; 6] {
        let filter = match self {
            Self::Steam => "IMAGENAME eq steam.exe",
            Self::Launcher => "IMAGENAME eq BeamNG.drive.exe",
        };
        ["tasklist", "/FI", filter, "/FO", "CSV", "/NH"]
    }

    /// None means the query failed. A completed command can still have
    /// useful stdout on a nonzero exit. Only Steam distinguishes unknown.
    pub(super) fn observed(self, output: Option<&[u8]>) -> Option<bool> {
        match self {
            Self::Steam => output.map(core::steam_running),
            Self::Launcher => {
                // UTF-8 replacement can neither emit ASCII nor consume it.
                // Match the quoted image directly, even on a legacy code page.
                const NAME: &[u8] = b"\"BeamNG.drive.exe\"";
                Some(
                    output
                        .unwrap_or_default()
                        .windows(NAME.len())
                        .any(|w| w == NAME),
                )
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Task::*;

    #[test]
    fn failed_query_is_different_from_empty_output_for_steam() {
        assert_eq!(Steam.observed(None), None);
        assert_eq!(Launcher.observed(None), Some(false));
        assert_eq!(Steam.observed(Some(b"")), Some(false));
        assert_eq!(Launcher.observed(Some(b"")), Some(false));
    }

    #[test]
    fn quoted_names_keep_their_own_case_rules() {
        let row = b"\x81\"STEAM.EXE\"\r\n\"beamng.drive.exe\"\xff";
        assert_eq!(Steam.observed(Some(row)), Some(true));
        assert_eq!(Launcher.observed(Some(row)), Some(false));
        let exact = b"\xe2\x82\"BeamNG.drive.exe\",\"12\"\r\n";
        assert_eq!(Launcher.observed(Some(exact)), Some(true));
        for name in [
            b"\"BeamNG.drive.exe.old\"".as_slice(),
            b"BeamNG.drive.exe",
            b"\"xBeamNG.drive.exe\"",
        ] {
            assert_eq!(Launcher.observed(Some(name)), Some(false));
        }
    }
}
