//! Preflight decisions before a game installation or a server starts.
#[derive(Debug, PartialEq, Eq)]
pub enum Source {
    Explicit,
    Windows,
    Linux,
}

pub fn source(windows: bool, explicit: bool) -> Source {
    if explicit {
        Source::Explicit
    } else if windows {
        Source::Windows
    } else {
        Source::Linux
    }
}

impl Source {
    // A Steam -userpath overrides automatic native discovery. The Proton
    // folder lives in the Windows prefix and cannot take a native path.
    pub fn use_steam_path(&self, proton: bool) -> bool {
        *self != Self::Explicit && !proton
    }
}

pub fn can_ask(server_only: bool, running: bool, wine: bool) -> bool {
    !server_only && !running && !wine
}

pub fn reset_folder(folder: &str) -> bool {
    folder
        .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
        .trim_matches('"')
        .eq_ignore_ascii_case("default")
}

pub fn refusal_end(has_newline: bool) -> &'static str {
    if has_newline {
        ""
    } else {
        "\n"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_folder_always_wins() {
        for windows in [false, true] {
            assert_eq!(source(windows, true), Source::Explicit);
            assert!(!source(windows, true).use_steam_path(false));
        }
    }

    #[test]
    fn steam_userpath_only_for_native_discovery() {
        assert_eq!(source(true, false), Source::Windows);
        assert_eq!(source(false, false), Source::Linux);
        for windows in [false, true] {
            assert!(source(windows, false).use_steam_path(false));
            assert!(!source(windows, false).use_steam_path(true));
        }
    }

    #[test]
    fn ask_only_when_starting_game() {
        assert!(can_ask(false, false, false));
        assert!(!can_ask(true, false, false));
        assert!(!can_ask(false, true, false));
        assert!(!can_ask(false, false, true));
    }

    #[test]
    fn reset_is_a_literal_not_a_folder_suffix() {
        assert!(reset_folder(" \"DeFaULt\" \n"));
        assert!(reset_folder("\u{1f}default"));
        assert!(!reset_folder("\" default \""));
        assert!(!reset_folder("maps/default"));
        assert!(!reset_folder("default/"));
    }

    #[test]
    fn refusal_does_not_add_blank_lines() {
        assert_eq!(refusal_end(true), "");
        assert_eq!(refusal_end(false), "\n");
    }
}
