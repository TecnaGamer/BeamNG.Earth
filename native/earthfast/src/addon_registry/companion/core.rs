//! Companion lifecycle. The host owns the process handles and the two locks.
pub(super) const WINDOWS_FLAGS: u32 = 0x08000000 | 0x00000200; // no window, new process group
const STOP_WAIT_SECONDS: f64 = 3.0;

/// Under the start lock, recheck permission even if a process may already exist.
/// Polling can reap an exited child, so it must come after authorization.
pub(super) fn start<T, E>(
    installed: impl FnOnce() -> Result<T, E>,
    authorize: impl FnOnce() -> Result<(), E>,
    running: impl FnOnce() -> Result<bool, E>,
    spawn: impl FnOnce(T) -> Result<(), E>,
) -> Result<(), E> {
    let entry = installed()?;
    authorize()?;
    if !running()? {
        spawn(entry)?;
    }
    Ok(())
}

pub(super) trait Child {
    type Error;
    fn running(&self) -> Result<bool, Self::Error>;
    fn terminate(&self) -> Result<(), Self::Error>;
    /// False only for an expired timeout.
    fn wait(&self, seconds: f64) -> Result<bool, Self::Error>;
    fn kill(&self) -> Result<(), Self::Error>;
}

/// Called after removing the handle and releasing the process lock.
pub(super) fn stop<C: Child>(child: &C) -> Result<(), C::Error> {
    if child.running()? {
        child.terminate()?;
        if !child.wait(STOP_WAIT_SECONDS)? {
            child.kill()?;
            // A second timeout ends the attempt. Other errors still propagate.
            child.wait(STOP_WAIT_SECONDS)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    #[test]
    fn denied_even_before_poll() {
        assert_eq!(
            start(|| Ok(()), || Err("denied"), || panic!(), |_| panic!()),
            Err("denied")
        );
        assert_eq!(
            start(
                || Err::<(), _>("absent"),
                || panic!(),
                || panic!(),
                |_| panic!()
            ),
            Err("absent")
        );
    }

    #[test]
    fn duplicate_and_new_start() {
        assert_eq!(
            start(|| Ok(5), || Ok(()), || Ok(true), |_| panic!()),
            Ok::<(), ()>(())
        );
        assert_eq!(start(|| Ok(5), || Ok(()), || Ok(false), |n| Err(n)), Err(5));
    }

    struct Mock {
        live: bool,
        wait_result: Result<bool, ()>,
        calls: RefCell<Vec<&'static str>>,
    }
    impl Child for Mock {
        type Error = ();
        fn running(&self) -> Result<bool, ()> {
            Ok(self.live)
        }
        fn terminate(&self) -> Result<(), ()> {
            self.calls.borrow_mut().push("terminate");
            Ok(())
        }
        fn wait(&self, seconds: f64) -> Result<bool, ()> {
            assert_eq!(seconds, 3.0);
            self.calls.borrow_mut().push("wait");
            self.wait_result
        }
        fn kill(&self) -> Result<(), ()> {
            self.calls.borrow_mut().push("kill");
            Ok(())
        }
    }

    #[test]
    fn only_timeout_escalates_and_only_once() {
        for (live, wait_result, expected) in [
            (false, Ok(false), vec![]),
            (true, Ok(true), vec!["terminate", "wait"]),
            (true, Err(()), vec!["terminate", "wait"]),
            (true, Ok(false), vec!["terminate", "wait", "kill", "wait"]),
        ] {
            let child = Mock {
                live,
                wait_result,
                calls: RefCell::default(),
            };
            assert_eq!(stop(&child).is_err(), wait_result.is_err());
            assert_eq!(child.calls.into_inner(), expected);
        }
    }
}
