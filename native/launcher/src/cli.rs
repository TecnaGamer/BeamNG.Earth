//! Ordered contract for the interactive launcher. Child process switches
//! take their own early routes before this parser is initialized.
pub enum Kind {
    Switch,
    BeamMpWait,
    #[cfg(feature = "cached-world")]
    Repository,
    Path,
    Launch,
    Text,
    Build(&'static str),
    Graphics,
    Gpu,
    Remainder,
    Language,
}

pub const DESCRIPTION: &str = "Start the BeamNG.Earth world server and BeamNG.drive.";
pub const LAUNCH: &[&str] = &["auto", "steam", "direct"];
pub const GRAPHICS: &[&str] = &["dx11", "dx12", "vk", ""];
pub const GPU: &[&str] = &["auto", "discrete", "off"];

pub const ARGUMENTS: &[(&str, Kind, &str)] = &[
    (
        "--no-game",
        Kind::Switch,
        "only the server (start the game yourself)",
    ),
    (
        "--no-gcpatch",
        Kind::Switch,
        concat!(
            "the game without the engine patches (Linux: the preload library; ",
            "Windows: enginepatch.py)"
        ),
    ),
    (
        "--keep-mod",
        Kind::Switch,
        "leave the game's copy of the mod as it is",
    ),
    (
        "--no-beammp",
        Kind::Switch,
        "do not start BeamMP (multiplayer) with the game (bmplaunch.py)",
    ),
    (
        "--beammp-wait",
        Kind::BeamMpWait,
        concat!(
            "wait up to this long for BeamMP, then continue in single player ",
            "(default: 30; maximum: 600)"
        ),
    ),
    (
        "--cache-dir",
        Kind::Path,
        concat!(
            "where the map download cache goes, e.g. another drive (kept for the next ",
            "starts; 'default' goes back to .cache/beamng-earth in your home folder)"
        ),
    ),
    (
        "--clear-cache",
        Kind::Switch,
        concat!(
            "delete the map download cache before starting (at once: its folders are ",
            "moved aside and deleted in the background while you play; saved areas ",
            "download again)"
        ),
    ),
    (
        "--beammp-launcher",
        Kind::Path,
        concat!(
            "the BeamMP launcher you already have (its file or folder; kept for the ",
            "next starts)"
        ),
    ),
    (
        "--game-dir",
        Kind::Path,
        concat!(
            "where BeamNG.drive is installed, when it is not found in Steam's ",
            "libraries (another launcher, a folder of its own; kept for the next ",
            "starts, 'default' forgets it)"
        ),
    ),
    (
        "--choose-game",
        Kind::Switch,
        concat!(
            "ask which copy of BeamNG.drive to start (Steam, Epic Games, another ",
            "folder) and how, even when one was chosen before (asked by itself when ",
            "several copies are found)"
        ),
    ),
    (
        "--launch",
        Kind::Launch,
        concat!(
            "how the game starts, kept for the next starts: steam (through Steam: its ",
            "overlay, Steam Input, play time), direct (the game's own program with ",
            "-nosteam: no Steam client needed), auto (the default: a Steam copy ",
            "through Steam, an Epic Games copy directly)"
        ),
    ),
    (
        "--user-dir",
        Kind::Text,
        "BeamNG.drive user folder (default: found)",
    ),
    (
        "--proton",
        Kind::Build("proton"),
        "Linux: the game is the Windows build under Proton",
    ),
    (
        "--native",
        Kind::Build("native"),
        "Linux: the game is the native Linux build",
    ),
    (
        "--gfx",
        Kind::Graphics,
        concat!(
            "the Windows build's renderer, skipping its launch options dialog ",
            "(default: the dialog)"
        ),
    ),
    (
        "--gpu",
        Kind::Gpu,
        concat!(
            "Linux: which GPU the game renders on when the machine has two (hybrid ",
            "graphics): auto (default) puts it on the discrete one when the default ",
            "would be the weaker (the integrated one), discrete forces that, off ",
            "never steers; a GPU variable you or Steam's launch options already set ",
            "wins"
        ),
    ),
    (
        "--no-terminal",
        Kind::Switch,
        "Linux: no terminal window (log to a file)",
    ),
    (
        "--no-update-check",
        Kind::Switch,
        "do not ask GitHub for a newer BeamNG.Earth before the game starts",
    ),
    (
        "extra",
        Kind::Remainder,
        "after --: more options for the server",
    ),
    (
        "--language",
        Kind::Language,
        "launcher language (default: system language)",
    ),
];

// Only the offline supervisor has a writable application directory. Keep
// the plain, read-only launcher contract unchanged in other builds.
pub fn arguments() -> impl Iterator<Item = &'static (&'static str, Kind, &'static str)> {
    #[cfg(feature = "cached-world")]
    {
        static ALLOW: (&str, Kind, &str) = (
            "--allow-addon",
            Kind::Repository,
            concat!(
                "allow the add-on program from this GitHub repository to run, where no window can ask ",
                "(docs/ADDONS.md; kept for the next starts)"
            ),
        );
        ARGUMENTS.iter().flat_map(|arg| {
            std::iter::once(arg).chain((arg.0 == "--beammp-launcher").then_some(&ALLOW))
        })
    }
    #[cfg(not(feature = "cached-world"))]
    ARGUMENTS.iter()
}

#[derive(Debug, PartialEq)]
pub enum Output {
    Windows,
    Current,
    Reopened,
    File,
}

/// Only query the TTY on Unix. Opening another terminal transfers ownership
/// away from this process and must not start a second launcher session.
pub fn output<E>(
    windows: bool,
    tty: impl FnOnce() -> Result<bool, E>,
    open: impl FnOnce() -> Result<bool, E>,
) -> Result<Output, E> {
    Ok(if windows {
        Output::Windows
    } else if tty()? {
        Output::Current
    } else if open()? {
        Output::Reopened
    } else {
        Output::File
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_launch_choices_and_remainder() {
        assert_eq!(LAUNCH, ["auto", "steam", "direct"]);
        assert_eq!(ARGUMENTS.len(), 20);
        assert!(matches!(ARGUMENTS[18], ("extra", Kind::Remainder, _)));
        assert!(matches!(ARGUMENTS[19], ("--language", Kind::Language, _)));
        assert!(GRAPHICS.contains(&""));
    }
    #[test]
    fn declarations_are_distinct() {
        for (i, (name, _, help)) in ARGUMENTS.iter().enumerate() {
            assert!(!help.is_empty());
            assert!(!ARGUMENTS[..i].iter().any(|(other, _, _)| name == other));
        }
    }
    #[test]
    fn no_terminal_queries_on_windows() {
        assert_eq!(
            output::<()>(true, || panic!(), || panic!()),
            Ok(Output::Windows)
        );
        assert_eq!(
            output::<()>(false, || Ok(true), || panic!()),
            Ok(Output::Current)
        );
    }
    #[test]
    fn only_a_successful_terminal_stops_this_copy() {
        assert_eq!(
            output::<()>(false, || Ok(false), || Ok(true)),
            Ok(Output::Reopened)
        );
        assert_eq!(
            output::<()>(false, || Ok(false), || Ok(false)),
            Ok(Output::File)
        );
        assert_eq!(output(false, || Err("tty"), || panic!()), Err("tty"));
    }
}
