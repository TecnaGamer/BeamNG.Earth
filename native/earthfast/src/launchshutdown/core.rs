//! The process lock, signal delivery and OS calls stay in the launcher.
//! No poll holds the lock while sleeping or checking the timeout.
pub fn poll_until<T, E>(
    mut poll: impl FnMut() -> Result<Option<T>, E>,
    mut check_deadline: impl FnMut() -> Result<(), E>,
    mut sleep: impl FnMut() -> Result<(), E>,
) -> Result<T, E> {
    loop {
        if let Some(code) = poll()? {
            return Ok(code);
        }
        check_deadline()?;
        sleep()?;
    }
}

const DRAIN_SECONDS: u8 = 15;
const TREE_SECONDS: u8 = 10;
const FINAL_SECONDS: u8 = 5;

pub fn stop<E>(
    windows: bool,
    request: impl FnOnce() -> Result<bool, E>,
    tree: impl FnOnce(u8) -> Result<bool, E>,
    terminate: impl FnOnce() -> Result<(), E>,
    mut wait: impl FnMut(u8) -> Result<(), E>,
    force: impl FnOnce() -> Result<(), E>,
    final_wait: impl FnOnce(u8) -> Result<(), E>,
    recoverable: impl Fn(&E) -> bool,
) -> Result<(), E> {
    let graceful = (|| {
        if windows {
            if request()? {
                match wait(DRAIN_SECONDS) {
                    Ok(()) => return Ok(true),
                    Err(e) if recoverable(&e) => (),
                    Err(e) => return Err(e),
                }
            }
            // An unavailable or timed-out tree helper goes straight to
            // bounded final cleanup. It must not cause another drain wait.
            if !tree(TREE_SECONDS)? {
                return Ok(false);
            }
        } else {
            terminate()?;
        }
        wait(DRAIN_SECONDS)?;
        Ok(true)
    })();
    match graceful {
        Ok(true) => return Ok(()),
        Err(e) if !recoverable(&e) => return Err(e),
        _ => (),
    }
    match force().and_then(|_| final_wait(FINAL_SECONDS)) {
        Err(e) if recoverable(&e) => Ok(()),
        result => result,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn poll_precedes_deadline() {
        assert_eq!(
            poll_until::<_, ()>(|| Ok(Some(0)), || panic!(), || panic!()),
            Ok(0)
        );
        assert_eq!(
            poll_until::<u8, _>(|| Ok(None), || Err("timeout"), || panic!()),
            Err("timeout")
        );
    }

    #[test]
    fn accepted_request_can_finish_without_tree_or_force() {
        let result = stop::<()>(
            true,
            || Ok(true),
            |_| panic!(),
            || panic!(),
            |s| {
                assert_eq!(s, 15);
                Ok(())
            },
            || panic!(),
            |_| panic!(),
            |_| true,
        );
        assert_eq!(result, Ok(()));
    }

    #[test]
    fn tree_timeout_goes_straight_to_final_wait() {
        let calls = std::cell::RefCell::new(Vec::new());
        let result = stop(
            true,
            || Ok(true),
            |s| {
                calls.borrow_mut().push(s);
                Ok(false)
            },
            || panic!(),
            |s| {
                calls.borrow_mut().push(s);
                Err("timeout")
            },
            || Ok(()),
            |s| {
                calls.borrow_mut().push(s);
                Err("timeout")
            },
            |e| *e == "timeout",
        );
        assert_eq!(result, Ok(()));
        assert_eq!(*calls.borrow(), [15, 10, 5]);
    }

    #[test]
    fn interrupt_does_not_trigger_escalation() {
        let result = stop(
            false,
            || panic!(),
            |_| panic!(),
            || Ok(()),
            |_| Err("interrupt"),
            || panic!(),
            |_| panic!(),
            |e| *e == "timeout",
        );
        assert_eq!(result, Err("interrupt"));
    }
}
