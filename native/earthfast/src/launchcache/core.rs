//! The app remembers explicit choices only. Looking ahead to the Overture
//! release for a start must neither create a directory nor save the choice.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Choice {
    Previous,
    Forget,
    New,
}

impl Choice {
    pub fn parse(trimmed: Option<&str>) -> Self {
        match trimmed {
            None => Self::Previous,
            Some(s) if s.is_empty() || s.eq_ignore_ascii_case("default") => Self::Forget,
            Some(_) => Self::New,
        }
    }

    pub fn resolve<P, E>(
        self,
        persist: bool,
        previous: impl FnOnce() -> Result<Option<P>, E>,
        path: impl FnOnce() -> Result<P, E>,
        prepare: impl FnOnce(&P) -> Result<(), E>,
        remember: impl FnOnce(Option<&P>) -> Result<(), E>,
    ) -> Result<Option<P>, E> {
        let selected = match self {
            Self::Previous => return previous(),
            Self::Forget => None,
            Self::New => {
                let p = path()?;
                if persist {
                    prepare(&p)?;
                }
                Some(p)
            }
        };
        if persist {
            remember(selected.as_ref())?;
        }
        Ok(selected)
    }
}

/// None indicates a refused command. The supervisors skip the Pick in that
/// case, and options_cache independently prevents any online fallback.
pub fn server<P>(parsed: Option<(Option<P>, bool)>, default: Option<P>) -> (Option<P>, bool) {
    let (path, offline) = parsed.unwrap_or((None, true));
    // An explicitly empty --cache-dir= names the child's working directory.
    (path.or(default), offline)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn forget_is_checked_before_unquoting() {
        assert_eq!(Choice::parse(None), Choice::Previous);
        for s in ["", "DeFaUlT"] {
            assert_eq!(Choice::parse(Some(s)), Choice::Forget);
        }
        assert_eq!(Choice::parse(Some("\"default\"")), Choice::New);
    }

    #[test]
    fn opening_previous_or_preview_never_writes() {
        for (choice, persist, expected) in [
            (Choice::Previous, true, Some("saved")),
            (Choice::Forget, false, None),
            (Choice::New, false, Some("other")),
        ] {
            let result = choice.resolve(
                persist,
                || Ok::<_, ()>(Some("saved")),
                || Ok("other"),
                |_| panic!("created a folder"),
                |_| panic!("saved a setting"),
            );
            assert_eq!(result, Ok(expected));
        }
    }

    #[test]
    fn prepare_failure_cannot_replace_last_working_path() {
        let result = Choice::New.resolve(
            true,
            || panic!(),
            || Ok("path"),
            |_| Err("denied"),
            |_| panic!("saved a setting"),
        );
        assert_eq!(result, Err("denied"));
    }

    #[test]
    fn refusal_forces_offline_and_explicit_path_wins() {
        assert_eq!(server(None, Some("fallback")), (Some("fallback"), true));
        assert_eq!(
            server(Some((None, false)), Some("fallback")),
            (Some("fallback"), false)
        );
        assert_eq!(
            server(Some((Some(""), false)), Some("fallback")),
            (Some(""), false)
        );
        assert_eq!(server(Some((Some("dir"), true)), None), (Some("dir"), true));
    }
}
