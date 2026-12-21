//! Keep only the requested ZIP names. Later case variants win, including
//! when the same source is needed for more than one output texture.
use std::collections::HashMap;

pub(super) struct Members {
    entries: HashMap<String, Option<String>>,
    shortest: usize,
    longest: usize,
    scratch: String,
}

impl Members {
    pub(super) fn requested<'a>(names: impl Iterator<Item = &'a str>) -> Self {
        let mut shortest = usize::MAX;
        let mut longest = 0;
        let entries = names
            .map(|name| {
                let key = name.to_lowercase();
                shortest = shortest.min(key.len());
                longest = longest.max(key.len());
                (key, None)
            })
            .collect();
        Self {
            entries,
            shortest,
            longest,
            scratch: String::new(),
        }
    }
    pub(super) fn observe(&mut self, name: &str) {
        let key = if name.is_ascii() {
            if !(self.shortest..=self.longest).contains(&name.len()) {
                return;
            }
            self.scratch.clear();
            self.scratch.push_str(name);
            self.scratch.make_ascii_lowercase();
            &self.scratch
        } else {
            self.scratch = name.to_lowercase();
            &self.scratch
        };
        if let Some(found) = self.entries.get_mut(key) {
            *found = Some(name.to_owned());
        }
    }
    pub(super) fn lookup(&self, name: &str) -> Option<&str> {
        self.entries.get(&name.to_lowercase())?.as_deref()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn last_match_and_missing() {
        let mut m = Members::requested(["a/b", "a/B", "missing"].into_iter());
        for n in ["extra", "a/b", "A/B", "a/C"] {
            m.observe(n);
        }
        assert_eq!(m.lookup("a/b"), Some("A/B"));
        assert_eq!(m.lookup("missing"), None);
        assert_eq!(m.entries.len(), 2);
    }
    #[test]
    fn length_can_change() {
        let mut m = Members::requested(["İ"].into_iter());
        m.observe("i\u{307}");
        assert_eq!(m.lookup("İ"), Some("i\u{307}"));
    }
}
