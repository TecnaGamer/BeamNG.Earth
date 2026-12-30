//! Windows game startup decisions. Platform calls stay in the launcher.
#[derive(Debug, PartialEq, Eq)]
pub enum Action {
    WaitForSteam,
    Direct,
    Explain,
    Done,
}

pub fn after_handoff(how: &str) -> Action {
    match how {
        "steam" => Action::WaitForSteam,
        "direct" => Action::Direct,
        "none" => Action::Explain,
        _ => Action::Done,
    }
}

pub fn retry<E>(
    known: bool,
    client: impl FnOnce() -> Result<(), E>,
    link: impl FnOnce() -> Result<(), E>,
) -> Result<(), E> {
    if known {
        client()
    } else {
        link()
    }
}

pub fn launcher_running(output: &[u8]) -> bool {
    // Preserve the exact quoted image name and case used by the existing
    // renderer-dialog check without decoding the full task list.
    const NAME: &str = "\"BeamNG.drive.exe\"";
    match std::str::from_utf8(output) {
        Ok(text) => text.contains(NAME),
        // A Windows task list may have an ANSI account name. The quoted
        // executable name remains ASCII and cannot span an invalid byte.
        Err(_) => output.windows(NAME.len()).any(|s| s == NAME.as_bytes()),
    }
}

pub const FAILED:&str=concat!(
    "the game did not start: Steam did not start it, and BeamNG.drive's folder was not found to start it ",
    "directly."
);
pub const HINT: &str = concat!(
    "Press Play on BeamNG.drive in Steam: the world server keeps running for it. Next time, ",
    "--game-dir PATH --launch direct starts it without Steam."
);

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn handoff_actions() {
        assert_eq!(after_handoff("steam"), Action::WaitForSteam);
        assert_eq!(after_handoff("direct"), Action::Direct);
        assert_eq!(after_handoff("none"), Action::Explain);
        assert_eq!(after_handoff("started"), Action::Done);
    }
    #[test]
    fn retry_calls_only_one_route() {
        assert_eq!(
            retry(true, || Err("unavailable"), || panic!()),
            Err("unavailable")
        );
        assert_eq!(retry::<()>(false, || panic!(), || Ok(())), Ok(()));
    }
    #[test]
    fn recognize_only_launcher() {
        assert!(launcher_running(b"\xff\"BeamNG.drive.exe\",\"52\"\n"));
        for line in [
            "BeamNG.drive.exe",
            "\"beamng.drive.exe\"",
            "\"BeamNG.drive.x64.exe\"",
            "\"otherBeamNG.drive.exe\"",
        ] {
            assert!(!launcher_running(line.as_bytes()));
        }
    }
}
