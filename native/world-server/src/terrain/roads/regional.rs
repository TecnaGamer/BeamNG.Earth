//! Regional gravel vote for untagged minor roads. Count each mapped feature
//! once across the home cell and its neighbours, in input order.

use super::{
    attributes::strip,
    surfaces::{is_unpaved, REGIONAL_CLASSES},
};
use std::collections::HashSet;

const N: usize = REGIONAL_CLASSES.len();
const MIN_ROADS: usize = 3;
const MIN_M: f64 = 3000.;
const POOL_M: f64 = 1500.;
const SHARE: f64 = 0.75;

#[derive(Clone, Copy)]
pub struct Road<'a> {
    pub id: &'a str,
    /// Use an empty string for a missing class column. "unknown" votes.
    pub class: &'a str,
    pub name: Option<&'a str>,
    /// Mapped value before aerial verdicts or regional inference.
    pub surface: Option<&'a str>,
    pub length_m: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Decision {
    unpaved: [bool; N],
    /// A failed neighbour read yields a local vote. Do not cache it as final.
    pub complete: bool,
}

fn index(class: &str) -> Option<usize> {
    REGIONAL_CLASSES.iter().position(|&c| c == class)
}

impl Decision {
    pub fn is_unpaved(&self, class: &str) -> bool {
        index(class).is_some_and(|i| self.unpaved[i])
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Key<'a> {
    Name(&'a str),
    Id(&'a str),
}

impl<'a> Road<'a> {
    fn key(self) -> Key<'a> {
        match strip(self.name.unwrap_or_default()) {
            "" | "None" | "nan" => Key::Id(self.id),
            name => Key::Name(name),
        }
    }
}

// Only the threshold matters. Stop comparing names as soon as it is met.
#[derive(Default)]
struct Roads<'a> {
    keys: [Option<Key<'a>>; MIN_ROADS],
}

impl<'a> Roads<'a> {
    fn enough(&self) -> bool {
        self.keys[MIN_ROADS - 1].is_some()
    }

    fn add(&mut self, key: Key<'a>) {
        if self.enough() {
            return;
        }
        for slot in &mut self.keys {
            if *slot == Some(key) {
                return;
            }
            if slot.is_none() {
                *slot = Some(key);
                return;
            }
        }
    }
}

#[derive(Default)]
struct Votes<'a> {
    roads: [Roads<'a>; N],
    metres: [f64; N],
    order: [usize; N],
    count: usize,
}

impl<'a> Votes<'a> {
    fn add(&mut self, i: usize, key: Key<'a>, metres: f64) {
        if self.roads[i].keys[0].is_none() {
            self.order[self.count] = i;
            self.count += 1;
        }
        self.roads[i].add(key);
        self.metres[i] += metres;
    }

    // The reference sums each class normally, then uses compensated addition
    // for the pool. The two pools can see classes in different orders.
    fn pooled_metres(&self) -> f64 {
        super::surfaces::compensated_sum(self.order[..self.count].iter().map(|&i| self.metres[i]))
    }
}

/// Supply neighbours in map order, omitting missing and empty layers.
pub fn resolve<'a>(
    home: &[Road<'a>],
    neighbours: impl FnOnce() -> Result<Vec<&'a [Road<'a>]>, &'static str>,
) -> Decision {
    let others = neighbours();
    let complete = others.is_ok();
    let mut seen = HashSet::new();
    let mut all = Votes::default();
    let mut dirt = Votes::default();
    let mut pooled_roads = Roads::default();
    for &road in home
        .iter()
        .chain(others.unwrap_or_default().into_iter().flatten())
    {
        let (Some(value), Some(i)) = (road.surface, index(road.class)) else {
            continue;
        };
        // Unsurfaced and non-regional copies never suppress a later vote.
        if !seen.insert(road.id) {
            continue;
        }
        let length = if road.length_m.is_nan() {
            0.
        } else {
            road.length_m.clamp(f64::MIN, f64::MAX)
        };
        let key = road.key();
        all.add(i, key, length);
        if is_unpaved(road.class, value) {
            dirt.add(i, key, length);
            pooled_roads.add(key);
        }
    }
    let total = all.pooled_metres();
    let pooled = pooled_roads.enough() && total >= POOL_M && dirt.pooled_metres() >= SHARE * total;
    let unpaved = std::array::from_fn(|i| {
        if all.metres[i] >= MIN_M && all.roads[i].enough() {
            dirt.metres[i] >= SHARE * all.metres[i] && (dirt.roads[i].enough() || pooled)
        } else {
            pooled
        }
    });
    Decision { unpaved, complete }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn road(id: &str, length_m: f64) -> Road<'_> {
        Road {
            id,
            class: "service",
            name: None,
            surface: Some("gravel"),
            length_m,
        }
    }

    #[test]
    fn pooled_threshold_counts_different_roads_across_classes() {
        let mut roads = [
            Road {
                name: Some(" Hill "),
                ..road("A", 500.)
            },
            Road {
                name: Some("\u{1f}Hill"),
                class: "unknown",
                ..road("B", 500.)
            },
            road("Hill", 500.),
        ];
        assert!(!resolve(&roads, || Ok(vec![])).is_unpaved("service"));
        roads[1].name = Some("nan");
        let vote = resolve(&roads, || Ok(vec![]));
        assert!(vote.is_unpaved("residential"));
        assert!(!vote.is_unpaved("tertiary"));
    }

    #[test]
    fn strong_local_class_rejects_pooled_gravel() {
        let roads = [
            Road {
                surface: Some("paved"),
                ..road("a", 751.)
            },
            road("b", 1249.),
            road("c", 1000.),
            Road {
                class: "residential",
                ..road("d", 800.)
            },
        ];
        let vote = resolve(&roads, || Ok(vec![]));
        assert!(vote.is_unpaved("unclassified"));
        assert!(!vote.is_unpaved("service"));
    }

    #[test]
    fn first_surfaced_copy_wins_and_reads_can_be_incomplete() {
        let home = [
            road("a", 750.),
            Road {
                surface: None,
                ..road("b", 9999.)
            },
        ];
        let other = [
            Road {
                surface: Some("paved"),
                ..road("a", 5000.)
            },
            road("b", 750.),
            road("c", f64::NAN),
        ];
        let vote = resolve(&home, || Ok(vec![&other]));
        assert!(vote.complete && vote.is_unpaved("service"));
        let partial = resolve(&home, || Err("offline"));
        assert!(!partial.complete && !partial.is_unpaved("service"));
    }

    #[test]
    fn pool_retains_sub_ulp_lengths() {
        let mut votes = Votes::default();
        for (i, metres) in [1499.9999999999998, 7e-14, 7e-14].into_iter().enumerate() {
            votes.add(i, Key::Id("a"), metres);
        }
        assert_eq!(votes.pooled_metres(), POOL_M);
    }
}
