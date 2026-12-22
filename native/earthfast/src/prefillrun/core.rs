//! Release the wet layer gate once. A failed key finishes its work but
//! does not verify any layer, even when shared by multiple layers.
use std::collections::{BTreeMap, HashSet};

#[derive(Default)]
pub(super) struct Gate {
    layers: BTreeMap<String, HashSet<String>>,
    pending: HashSet<String>,
    verified: HashSet<String>,
    told: bool,
}
impl Gate {
    pub(super) fn plan(&mut self, layers: BTreeMap<String, HashSet<String>>) {
        self.pending = layers.values().flatten().cloned().collect();
        self.layers = layers;
    }
    pub(super) fn waiting(&self, key: &str) -> bool {
        self.pending.contains(key)
    }
    pub(super) fn complete(&mut self, key: &str, ok: bool) {
        if self.pending.remove(key) && ok {
            self.verified.insert(key.to_owned());
        }
    }
    pub(super) fn ready(&mut self, aborted: bool) -> Option<Vec<&str>> {
        if self.told || (!aborted && !self.pending.is_empty()) {
            return None;
        }
        self.told = true;
        Some(
            self.layers
                .iter()
                .filter(|(_, keys)| keys.is_subset(&self.verified))
                .map(|(layer, _)| layer.as_str())
                .collect(),
        )
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn gate() -> Gate {
        let mut g = Gate::default();
        g.plan(
            [
                ("b".into(), HashSet::from(["a".into(), "b".into()])),
                ("c".into(), HashSet::from(["a".into()])),
                ("a".into(), HashSet::new()),
            ]
            .into(),
        );
        g
    }
    #[test]
    fn failed_shared_key() {
        let mut g = gate();
        g.complete("a", false);
        assert_eq!(g.ready(false), None);
        g.complete("b", true);
        assert_eq!(g.ready(false), Some(vec!["a"]));
        assert_eq!(g.ready(true), None);
    }
    #[test]
    fn abort_only_verified() {
        let mut g = gate();
        assert!(g.waiting("a"));
        g.complete("a", true);
        assert_eq!(g.ready(true), Some(vec!["a", "c"]));
        g.complete("b", true);
        assert_eq!(g.ready(false), None);
    }
}
