//! Companion actions independent of the launcher and network transports.
#[derive(Debug, PartialEq, Eq)]
pub enum Action {
    Start,
    Stop,
    Remove,
    Autostart(bool),
}

pub fn action(name: &str) -> Result<Action, &'static str> {
    match name {
        "start" => Ok(Action::Start),
        "stop" => Ok(Action::Stop),
        "uninstall" => Ok(Action::Remove),
        "autostart_on" => Ok(Action::Autostart(true)),
        "autostart_off" => Ok(Action::Autostart(false)),
        _ => Err("unknown action"),
    }
}

pub fn check_request(runnable: bool, consent: bool) -> Result<(), &'static str> {
    if !runnable {
        Err("this program is not installed from here yet: see its page")
    } else if !consent {
        Err("the add-on's notice was not agreed to")
    } else {
        Ok(())
    }
}

/// The caller holds the runner's start lock throughout. Invalidate pending
/// updates even if saving the revocation fails. Keep the files for a retry.
pub trait Removal {
    type Error;
    fn cancel_installs(&self) -> Result<(), Self::Error>;
    fn stop(&self) -> Result<(), Self::Error>;
    fn revoke(&self) -> Result<(), Self::Error>;
    fn remove_files(&self) -> Result<(), Self::Error>;
    fn uninstall(&self) -> Result<(), Self::Error> {
        self.cancel_installs()?;
        self.stop()?;
        self.revoke()?;
        self.remove_files()
    }
}

/// Stable order within both groups. An unanswered question must not hold
/// up companions that already have permission to run.
pub fn startup_order<T>(due: &mut [(bool, T)]) {
    due.sort_by_key(|(needs_question, _)| *needs_question)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    #[test]
    fn only_known_actions() {
        assert_eq!(action("uninstall"), Ok(Action::Remove));
        assert_eq!(action("autostart_off"), Ok(Action::Autostart(false)));
        assert_eq!(action("autostart_on"), Ok(Action::Autostart(true)));
        for invalid in ["remove", "START", "autostart", ""] {
            assert!(action(invalid).is_err());
        }
    }

    #[test]
    fn consent_cannot_make_a_download_only_release_runnable() {
        assert_eq!(check_request(false, true), check_request(false, false));
        assert!(check_request(false, true).is_err());
        assert!(check_request(true, false).is_err());
        assert!(check_request(true, true).is_ok());
    }

    #[test]
    fn permission_failure_leaves_files_and_cancels_install() {
        struct Runner(RefCell<Vec<u8>>);
        impl Removal for Runner {
            type Error = ();
            fn cancel_installs(&self) -> Result<(), ()> {
                self.0.borrow_mut().push(1);
                Ok(())
            }
            fn stop(&self) -> Result<(), ()> {
                self.0.borrow_mut().push(2);
                Ok(())
            }
            fn revoke(&self) -> Result<(), ()> {
                self.0.borrow_mut().push(3);
                Err(())
            }
            fn remove_files(&self) -> Result<(), ()> {
                panic!("must retain the files")
            }
        }
        let r = Runner(RefCell::new(vec![]));
        assert_eq!(r.uninstall(), Err(()));
        assert_eq!(r.0.into_inner(), [1, 2, 3]);
    }

    #[test]
    fn prompts_last() {
        let mut due = [(true, 0), (false, 1), (true, 2), (false, 3)];
        startup_order(&mut due);
        assert_eq!(due.map(|(_, i)| i), [1, 3, 0, 2]);
    }
}
