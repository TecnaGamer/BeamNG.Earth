//! Shared policy for explicit launches and Steam's native Linux fast path.
#[derive(Debug, PartialEq, Eq)]
pub enum Preflight {
    Missing,
    Sandboxed,
    Ready,
}

pub fn check<E>(
    windows: bool,
    installed: bool,
    exists: impl FnOnce() -> Result<bool, E>,
    sandboxed: impl FnOnce() -> Result<bool, E>,
) -> Result<Preflight, E> {
    Ok(if !installed || !exists()? {
        Preflight::Missing
    } else if !windows && sandboxed()? {
        Preflight::Sandboxed
    } else {
        Preflight::Ready
    })
}

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome<T> {
    Running,
    RetrySteam,
    Failed(T),
}

pub fn observe<T, E>(
    direct: Option<T>,
    seconds: f64,
    mut clock: impl FnMut() -> Result<f64, E>,
    mut running: impl FnMut() -> Result<bool, E>,
    mut sleep: impl FnMut(u8) -> Result<(), E>,
) -> Result<Outcome<T>, E> {
    let start = clock()?;
    while clock()? - start < seconds && running()? {
        sleep(1)?;
    }
    // The final check catches exits at the deadline, including a zero timeout.
    Ok(if running()? {
        Outcome::Running
    } else if let Some(info) = direct {
        Outcome::Failed(info)
    } else {
        Outcome::RetrySteam
    })
}

pub const NO_STEAM: &str = "  (Steam's overlay, Steam Input and play time are not there in this mode; --launch steam goes back)";
pub const EPIC_SIGN_IN: &str = "  (an Epic Games copy: if the game asks you to sign in or closes at once, open the Epic Games Launcher, start BeamNG.drive there once, then try again)";
pub const MISSING_HINT: &str = "Point the app at the game's folder with --game-dir PATH, or start through Steam again with --launch steam.";
pub const SANDBOX_MESSAGE: &str = "this copy of BeamNG.drive belongs to a Flatpak / snap Steam: it runs only inside that sandbox, through Steam.";
pub const SANDBOX_HINT: &str = "Start with --launch steam (or --launch auto).";

pub fn failure_hint(store: &str) -> &'static str {
    match store {
        "epic" => "Open the Epic Games Launcher, start BeamNG.drive from your library once, then start BeamNG.Earth again. ",
        "steam" => "This copy may need Steam: start BeamNG.Earth with --launch steam. ",
        _ => "",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn checks_files_before_sandbox_and_only_on_linux() {
        let yes = || Ok::<_, ()>(true);
        assert_eq!(
            check(false, false, || panic!(), || panic!()),
            Ok::<_, ()>(Preflight::Missing)
        );
        assert_eq!(
            check(false, true, || Ok(false), || panic!()),
            Ok::<_, ()>(Preflight::Missing)
        );
        assert_eq!(check(true, true, yes, || panic!()), Ok(Preflight::Ready));
        assert_eq!(check(false, true, yes, yes), Ok(Preflight::Sandboxed));
        assert_eq!(check(false, true, yes, || Err(())), Err(()));
    }

    #[test]
    fn exact_deadline_exit_and_zero_timeout() {
        for seconds in [0, 3, 20] {
            let tick = Cell::new(0);
            let mut polls = 0;
            let result = observe(
                Some(()),
                seconds as f64,
                || Ok::<_, ()>(tick.get() as f64),
                || {
                    polls += 1;
                    Ok(tick.get() < seconds)
                },
                |s| {
                    tick.set(tick.get() + s);
                    Ok(())
                },
            );
            assert_eq!(result, Ok(Outcome::Failed(())));
            assert_eq!(tick.get(), seconds);
            assert_eq!(polls, seconds + 1);
        }
    }

    #[test]
    fn retry_only_after_non_explicit_launch() {
        for explicit in [true, false] {
            let mut polls = 0;
            let outcome = observe(
                explicit.then_some(()),
                20.,
                || Ok::<_, ()>(0.),
                || {
                    polls += 1;
                    Ok(false)
                },
                |_| panic!(),
            );
            assert_eq!(polls, 2);
            assert_eq!(
                outcome,
                Ok(if explicit {
                    Outcome::Failed(())
                } else {
                    Outcome::RetrySteam
                })
            );
            assert_eq!(
                observe(
                    explicit.then_some(()),
                    0.,
                    || Ok::<_, ()>(0.),
                    || Ok(true),
                    |_| panic!()
                ),
                Ok(Outcome::Running)
            );
        }
        assert_ne!(failure_hint("epic"), failure_hint("steam"));
        assert!(failure_hint("standalone").is_empty());
    }

    #[test]
    fn stop_on_poll_or_sleep_error() {
        assert_eq!(
            observe(Some(()), 20., || Ok(0.), || Err(42), |_| panic!()),
            Err(42)
        );
        assert_eq!(
            observe(Some(()), 20., || Ok(0.), || Ok(true), |_| Err(7)),
            Err(7)
        );
    }
}
