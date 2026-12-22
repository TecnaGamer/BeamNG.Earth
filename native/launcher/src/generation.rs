//! Restart decisions for an observed world-server process. Identity, not
//! the numeric PID, determines which generation an observer may replace.
pub fn claim<E>(
    current: bool,
    ended: bool,
    restart: impl FnOnce() -> Result<bool, E>,
    mark_ended: impl FnOnce() -> Result<(), E>,
) -> Result<bool, E> {
    if !current {
        return Ok(true);
    }
    if ended {
        return Ok(false);
    }
    let again = restart()?;
    if !again {
        mark_ended()?;
    }
    Ok(again)
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Stop,
    Refuse,
    Restart,
}

pub fn action<E>(
    stopping: bool,
    requested: impl FnOnce() -> Result<bool, E>,
    allowed: impl FnOnce() -> Result<bool, E>,
) -> Result<Action, E> {
    if stopping || !requested()? {
        return Ok(Action::Stop);
    }
    Ok(if allowed()? {
        Action::Restart
    } else {
        Action::Refuse
    })
}

pub fn await_port<E>(
    seconds: f64,
    mut clock: impl FnMut() -> Result<f64, E>,
    mut busy: impl FnMut() -> Result<bool, E>,
    mut sleep: impl FnMut(f64) -> Result<(), E>,
) -> Result<(), E> {
    let deadline = clock()? + seconds;
    while busy()? && clock()? < deadline {
        sleep(0.25)?;
    }
    Ok(())
}

/// stop_server might have seen only the previous generation during start().
/// Check stopping after the replacement is visible, never before publishing.
pub fn publish<P, E>(
    replacement: P,
    set: impl FnOnce(&P) -> Result<(), E>,
    stopping: impl FnOnce() -> Result<bool, E>,
    stop: impl FnOnce(&P) -> Result<(), E>,
    follow: impl FnOnce(&P) -> Result<(), E>,
) -> Result<bool, E> {
    set(&replacement)?;
    if stopping()? {
        stop(&replacement)?;
        return Ok(false);
    }
    follow(&replacement)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn previous_and_finished_exits_are_never_replayed() {
        assert_eq!(
            claim::<()>(false, false, || panic!(), || panic!()),
            Ok(true)
        );
        assert_eq!(claim::<()>(true, true, || panic!(), || panic!()), Ok(false));
        let mut marked = false;
        assert_eq!(
            claim::<()>(
                true,
                false,
                || Ok(false),
                || {
                    marked = true;
                    Ok(())
                }
            ),
            Ok(false)
        );
        assert!(marked);
    }

    #[test]
    fn spend_budget_only_on_a_live_request() {
        assert_eq!(
            action::<()>(true, || panic!(), || panic!()),
            Ok(Action::Stop)
        );
        assert_eq!(
            action::<()>(false, || Ok(false), || panic!()),
            Ok(Action::Stop)
        );
        assert_eq!(
            action::<()>(false, || Ok(true), || Ok(false)),
            Ok(Action::Refuse)
        );
    }

    #[test]
    fn busy_port_has_a_deadline() {
        let t = std::cell::Cell::new(0.);
        await_port::<()>(
            1.,
            || Ok(t.get()),
            || Ok(true),
            |seconds| {
                t.set(t.get() + seconds);
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(t.get(), 1.);
    }

    #[test]
    fn stop_during_start_catches_the_published_child() {
        let slot = std::cell::Cell::new(1);
        let mut stopped = None;
        let result = publish::<_, ()>(
            2,
            |p| {
                slot.set(*p);
                Ok(())
            },
            || Ok(slot.get() == 2),
            |p| {
                stopped = Some(*p);
                Ok(())
            },
            |_| panic!(),
        );
        assert_eq!(result, Ok(false));
        assert_eq!(stopped, Some(2));
    }
}
