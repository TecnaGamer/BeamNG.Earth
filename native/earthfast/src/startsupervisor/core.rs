//! Source supervisor policy. The same option parser, settings readers and
//! restart budget as the application are supplied by the host.
pub fn supported(help: &str, flag: &str) -> bool {
    // Keep the help probe's negative lookahead: a longer option or word
    // containing this flag doesn't advertise it.
    let Some(first) = flag.chars().next() else {
        return true;
    };
    let mut rest = help;
    while let Some(start) = rest.find(flag) {
        let found = &rest[start..];
        if found[flag.len()..]
            .chars()
            .next()
            .is_none_or(|c| !(c == '-' || c == '_' || c.is_alphanumeric()))
        {
            return true;
        }
        // Another candidate may overlap the rejected match.
        rest = &found[first.len_utf8()..];
    }
    false
}

pub fn options(help: &str, recommended: Vec<(String, String)>) -> (Vec<String>, Vec<String>) {
    let mut options = Vec::new();
    let mut skipped = Vec::new();
    for (flag, value) in recommended {
        if supported(help, &flag) {
            options.extend([flag, value]);
        } else {
            skipped.push(flag);
        }
    }
    (options, skipped)
}

pub fn cliffs(value: &str) -> bool {
    let value = value.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'));
    value == "1" || value.eq_ignore_ascii_case("on") || value.eq_ignore_ascii_case("true")
}

pub trait Session {
    type Exit;
    type Error;
    fn attempt(&self, first: bool) -> Result<Self::Exit, Self::Error>;
    fn requested(&self, exit: &Self::Exit) -> Result<bool, Self::Error>;
    fn allow(&self) -> Result<bool, Self::Error>;
    fn limit_reached(&self) -> Result<(), Self::Error>;
    fn restarting(&self) -> Result<(), Self::Error>;
}

pub fn run<S: Session>(session: &S) -> Result<S::Exit, S::Error> {
    let mut first = true;
    loop {
        let exit = session.attempt(first)?;
        if !session.requested(&exit)? {
            return Ok(exit);
        }
        if !session.allow()? {
            session.limit_reached()?;
            return Ok(exit);
        }
        session.restarting()?;
        first = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::{Cell, RefCell};
    #[test]
    fn options_keep_order_and_reject_longer_names() {
        let flags = ["--sea", "--trees", "--sky"].map(|k| (k.to_owned(), "on".into()));
        let (out, skipped) = options("--trees-2 --sea=on --sky_ --skyβ", flags.into());
        assert_eq!(out, ["--sea", "on"]);
        assert_eq!(skipped, ["--trees", "--sky"]);
        assert!(supported("---", "--"));
        assert!(cliffs("  TrUE "));
        assert!(!cliffs("enabled"));
    }

    struct Demo {
        exits: RefCell<Vec<i32>>,
        attempts: RefCell<Vec<bool>>,
        allowed: Cell<usize>,
        notices: Cell<usize>,
        stopped: Cell<bool>,
    }
    impl Session for Demo {
        type Exit = i32;
        type Error = ();
        fn attempt(&self, first: bool) -> Result<i32, ()> {
            self.attempts.borrow_mut().push(first);
            self.exits.borrow_mut().pop().ok_or(())
        }
        fn requested(&self, code: &i32) -> Result<bool, ()> {
            Ok(*code == 85)
        }
        fn allow(&self) -> Result<bool, ()> {
            let n = self.allowed.get();
            self.allowed.set(n.saturating_sub(1));
            Ok(n > 0)
        }
        fn restarting(&self) -> Result<(), ()> {
            self.notices.set(self.notices.get() + 1);
            Ok(())
        }
        fn limit_reached(&self) -> Result<(), ()> {
            self.stopped.set(true);
            Ok(())
        }
    }

    #[test]
    fn restart_only_on_request_and_with_budget() {
        for (exits, result, stopped) in [
            (vec![85, 85], Ok(85), true),
            (vec![1, 85], Ok(1), false),
            (vec![85], Err(()), false),
        ] {
            let s = Demo {
                exits: exits.into(),
                attempts: RefCell::default(),
                allowed: Cell::new(1),
                notices: Cell::new(0),
                stopped: Cell::new(false),
            };
            assert_eq!(run(&s), result);
            assert_eq!(*s.attempts.borrow(), [true, false]);
            assert_eq!(s.notices.get(), 1);
            assert_eq!(s.stopped.get(), stopped);
        }
    }
}
