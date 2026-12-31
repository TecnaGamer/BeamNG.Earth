//! Launcher selection policy. The UI owns discovery, persistence and dialogs.
#[derive(PartialEq, Debug)]
pub enum Selection {
    First,
    FirstWithNotice,
    Menu,
    Folder,
}

pub struct Plan {
    pub build: &'static str,
    interactive: bool,
    explicit: bool,
}

impl Plan {
    pub fn new(
        windows: bool,
        proton: bool,
        gamescope: bool,
        can_ask: bool,
        explicit: bool,
    ) -> Self {
        Self {
            build: if proton {
                "proton"
            } else if windows {
                "windows"
            } else {
                "native"
            },
            interactive: can_ask && !gamescope && !proton,
            explicit,
        }
    }

    pub fn discover(&self) -> bool {
        self.build != "proton"
    }

    pub fn selection(&self, count: usize, saved: bool) -> Selection {
        if saved && !self.explicit {
            return Selection::First;
        }
        if self.interactive {
            if self.explicit || count > 1 {
                return Selection::Menu;
            }
            if count == 0 {
                return Selection::Folder;
            }
        } else if count > 1 {
            return Selection::FirstWithNotice;
        }
        Selection::First
    }
}

pub fn mode(answer: &str) -> &'static str {
    if answer == "d" || answer == "direct" {
        "direct"
    } else {
        "auto"
    }
}

pub fn steam_copy(store: &str) -> bool {
    store == "steam"
}

/// Answer already normalized by the host. Numbering starts at one.
/// Distinguish a closed console from an empty answer, which consumes one retry.
#[derive(PartialEq, Debug)]
pub enum Answer {
    Closed,
    Manual,
    Number(usize),
    Invalid,
}

pub fn menu<T, E>(
    count: usize,
    mut read: impl FnMut(&str) -> Result<Answer, E>,
    mut save: impl FnMut(usize) -> Result<Option<T>, E>,
    folder: impl FnOnce() -> Result<Option<T>, E>,
    mut retry: impl FnMut() -> Result<(), E>,
) -> Result<Option<T>, E> {
    let span = if count == 0 {
        "M".to_string()
    } else {
        format!("1-{count}, M")
    };
    for _ in 0..3 {
        match read(&span)? {
            Answer::Closed => return Ok(None),
            Answer::Manual => return folder(),
            Answer::Number(i) if (1..=count).contains(&i) => {
                if let Some(chosen) = save(i - 1)? {
                    return Ok(Some(chosen));
                }
            }
            _ => {}
        }
        retry()?;
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hidden_console_preserves_first_copy_and_proton_skips_discovery() {
        let deck = Plan::new(false, false, true, true, true);
        assert_eq!(deck.selection(2, false), Selection::FirstWithNotice);
        let proton = Plan::new(false, true, false, true, true);
        assert!(!proton.discover());
        assert_eq!(proton.selection(0, false), Selection::First);
    }
    #[test]
    fn saved_and_explicit_choices() {
        let auto = Plan::new(true, false, false, true, false);
        assert_eq!(auto.selection(2, true), Selection::First);
        assert_eq!(auto.selection(0, false), Selection::Folder);
        let explicit = Plan::new(true, false, false, true, true);
        assert_eq!(explicit.selection(2, true), Selection::Menu);
        assert_eq!(explicit.selection(0, false), Selection::Menu);
        assert!(steam_copy("steam"));
        assert_eq!(mode("direct"), "direct");
        assert_eq!(mode("s"), "auto");
    }
    #[test]
    fn failed_save_retries_and_stops_after_three_answers() {
        let mut input = [
            Answer::Number(1),
            Answer::Number(0),
            Answer::Invalid,
            Answer::Manual,
        ]
        .into_iter();
        let mut rejected = 0;
        let result = menu::<usize, ()>(
            2,
            |s| {
                assert_eq!(s, "1-2, M");
                Ok(input.next().unwrap())
            },
            |i| {
                assert_eq!(i, 0);
                Ok(None)
            },
            || panic!(),
            || {
                rejected += 1;
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(rejected, 3);
        assert_eq!(result, None);
        assert_eq!(input.next(), Some(Answer::Manual));
    }
    #[test]
    fn no_candidate_is_an_explicit_folder_choice() {
        let result = menu::<usize, ()>(
            0,
            |s| {
                assert_eq!(s, "M");
                Ok(Answer::Manual)
            },
            |_| panic!(),
            || Ok(Some(7)),
            || panic!(),
        )
        .unwrap();
        assert_eq!(result, Some(7));
        let result = menu::<usize, ()>(
            3,
            |_| Ok(Answer::Closed),
            |_| panic!(),
            || panic!(),
            || panic!(),
        )
        .unwrap();
        assert_eq!(result, None);
    }
}
