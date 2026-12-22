//! Portable launcher session. The host brackets play and finish with its
//! existing patch operations and owns cleanup even if a callback fails.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Notice {
    Manual,
    Windowless,
    Already,
    Reloaded,
    Deferred,
    Wine,
    Freeroam,
    Closed,
}

/// The first mod plan and server start must share one settings read.
/// None means keep the current mod and skip installation entirely.
pub fn prepare<T, E>(
    running: bool,
    clear_stale: impl FnOnce() -> Result<(), E>,
    keep: impl FnOnce() -> Result<bool, E>,
    install: impl FnOnce() -> Result<(T, bool), E>,
) -> Result<Option<(T, bool)>, E> {
    if !running {
        clear_stale()?;
    }
    if keep()? {
        return Ok(None);
    }
    let (read, changed) = install()?;
    Ok(Some((read, running && changed)))
}

pub const STATUS_KEYS: [(&str, &str); 5] = [
    ("current", "launcher.mod.current"),
    ("enabled", "launcher.mod.enabled"),
    ("updated", "launcher.mod.updated"),
    ("installed", "launcher.mod.installed"),
    ("kept", "launcher.mod.kept"),
];

pub fn changed(status: &str) -> bool {
    matches!(status, "updated" | "installed" | "enabled")
}

pub struct Game {
    pub manual: bool,
    pub running: bool,
    pub windows: bool,
    pub reload: bool,
    pub wine: bool,
}

#[derive(Debug, PartialEq)]
pub enum Play<P> {
    Manual,
    Existing,
    Started(P),
}

impl Game {
    pub fn play<P, E>(
        self,
        mut report: impl FnMut(Notice) -> Result<(), E>,
        wait_server: impl FnOnce() -> Result<(), E>,
        watch_log: impl FnOnce(u8) -> Result<(), E>,
        windowless: impl FnOnce() -> Result<bool, E>,
        reload: impl FnOnce() -> Result<bool, E>,
        start: impl FnOnce() -> Result<P, E>,
    ) -> Result<Play<P>, E> {
        if self.manual {
            report(Notice::Manual)?;
            wait_server()?;
            return Ok(Play::Manual);
        }
        watch_log(5)?;
        if self.running {
            if self.windows && windowless()? {
                report(Notice::Windowless)?;
            }
            report(if !self.reload {
                Notice::Already
            } else if reload()? {
                Notice::Reloaded
            } else {
                Notice::Deferred
            })?;
            return Ok(Play::Existing);
        }
        if self.wine {
            report(Notice::Wine)?;
        }
        start().map(Play::Started)
    }
}

pub fn finish<E>(
    concurrent: bool,
    follow: impl FnOnce() -> Result<(), E>,
    mut report: impl FnMut(Notice) -> Result<(), E>,
    wait_game: impl FnOnce() -> Result<bool, E>,
) -> Result<(), E> {
    if concurrent {
        follow()?;
    }
    report(Notice::Freeroam)?;
    if wait_game()? {
        report(Notice::Closed)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    #[test]
    fn one_shared_read_only_for_install() {
        for (name, _) in STATUS_KEYS {
            let running = prepare(
                true,
                || panic!(),
                || Ok::<_, ()>(false),
                || Ok((42, changed(name))),
            );
            assert_eq!(running, Ok(Some((42, !matches!(name, "current" | "kept")))));
        }
        assert!(!changed("unknown"));
        let actions = RefCell::new(Vec::new());
        let prepared = prepare(
            false,
            || {
                actions.borrow_mut().push("clear");
                Ok::<_, ()>(())
            },
            || {
                actions.borrow_mut().push("keep");
                Ok(false)
            },
            || {
                actions.borrow_mut().push("install");
                Ok((1, true))
            },
        );
        assert_eq!(prepared, Ok(Some((1, false))));
        assert_eq!(*actions.borrow(), ["clear", "keep", "install"]);
        assert_eq!(
            prepare::<(), ()>(true, || panic!(), || Ok(true), || panic!()),
            Ok(None)
        );
    }

    fn game() -> Game {
        Game {
            manual: false,
            running: false,
            windows: false,
            reload: false,
            wine: false,
        }
    }

    #[test]
    fn manual_never_starts_or_watches_game() {
        let g = Game {
            manual: true,
            running: true,
            ..game()
        };
        assert_eq!(
            g.play::<(), ()>(
                |n| {
                    assert_eq!(n, Notice::Manual);
                    Ok(())
                },
                || Ok(()),
                |_| panic!(),
                || panic!(),
                || panic!(),
                || panic!()
            ),
            Ok(Play::Manual)
        );
    }

    #[test]
    fn running_game_warns_before_optional_reload() {
        for (reload, ok, expected) in [
            (false, false, Notice::Already),
            (true, false, Notice::Deferred),
            (true, true, Notice::Reloaded),
        ] {
            let mut notices = Vec::new();
            let g = Game {
                running: true,
                windows: true,
                reload,
                ..game()
            };
            let outcome = g.play::<(), ()>(
                |n| {
                    notices.push(n);
                    Ok(())
                },
                || panic!(),
                |s| {
                    assert_eq!(s, 5);
                    Ok(())
                },
                || Ok(true),
                || {
                    assert!(reload);
                    Ok(ok)
                },
                || panic!(),
            );
            assert_eq!(outcome, Ok(Play::Existing));
            assert_eq!(notices, [Notice::Windowless, expected]);
        }
    }

    #[test]
    fn startup_and_readiness_precede_wait() {
        let actions = RefCell::new(Vec::new());
        let g = Game {
            wine: true,
            ..game()
        };
        let notice = |n| {
            actions.borrow_mut().push(n);
            Ok::<_, ()>(())
        };
        let outcome = g.play(
            notice,
            || panic!(),
            |_| Ok(()),
            || panic!(),
            || panic!(),
            || Ok(7),
        );
        assert_eq!(outcome, Ok(Play::Started(7)));
        finish(
            true,
            || {
                assert_eq!(*actions.borrow(), [Notice::Wine]);
                Ok(())
            },
            notice,
            || {
                assert_eq!(*actions.borrow(), [Notice::Wine, Notice::Freeroam]);
                Ok(true)
            },
        )
        .unwrap();
        assert_eq!(
            *actions.borrow(),
            [Notice::Wine, Notice::Freeroam, Notice::Closed]
        );
        finish(
            false,
            || panic!(),
            |n| {
                assert_eq!(n, Notice::Freeroam);
                Ok::<_, ()>(())
            },
            || Ok(false),
        )
        .unwrap();
    }

    #[test]
    fn propagate_failures_before_further_callbacks() {
        assert_eq!(
            prepare::<(), _>(false, || Err(1), || panic!(), || panic!()),
            Err(1)
        );
        assert_eq!(
            game().play::<(), _>(
                |_| panic!(),
                || panic!(),
                |_| Err(2),
                || panic!(),
                || panic!(),
                || panic!()
            ),
            Err(2)
        );
        assert_eq!(finish(true, || Err(3), |_| panic!(), || panic!()), Err(3));
        assert_eq!(finish(false, || panic!(), |_| Ok(()), || Err(4)), Err(4));
    }
}
