//! Decisions shared by installation and update. An up-to-date install
//! never prompts, and even a dry run must obtain consent before reporting
//! that an older copy would be replaced.
#[derive(Debug, PartialEq)]
pub enum Action {
    Current { enabled: bool },
    Kept,
    Preview { replace: bool },
    Copy { replace: bool },
}

pub fn choose<E>(
    exists: bool,
    enabled: bool,
    current: impl FnOnce() -> Result<bool, E>,
    consent: impl FnOnce() -> Result<bool, E>,
    dry_run: impl FnOnce() -> Result<bool, E>,
) -> Result<Action, E> {
    if exists {
        if current()? {
            return Ok(Action::Current { enabled });
        }
        if !consent()? {
            return Ok(Action::Kept);
        }
    }
    Ok(if dry_run()? {
        Action::Preview { replace: exists }
    } else {
        Action::Copy { replace: exists }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn short_circuit() {
        let unexpected = || -> Result<bool, ()> { panic!("unexpected installer query") };
        assert_eq!(
            choose(false, false, unexpected, unexpected, || Ok(false)),
            Ok(Action::Copy { replace: false })
        );
        assert_eq!(
            choose(true, true, || Ok(true), unexpected, unexpected),
            Ok(Action::Current { enabled: true })
        );
        assert_eq!(
            choose(true, false, || Ok(false), || Ok(false), unexpected),
            Ok(Action::Kept)
        );
        assert_eq!(
            choose::<()>(true, false, || Ok(false), || Ok(true), || Ok(true)),
            Ok(Action::Preview { replace: true })
        );
        assert_eq!(
            choose(true, false, || Err(()), unexpected, unexpected),
            Err(())
        );
    }
}
