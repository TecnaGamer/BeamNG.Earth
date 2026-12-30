//! Regional gravel vote for untagged minor roads. Count each mapped feature
//! once across the home cell and its neighbours, in input order.

use super::{
    attributes::strip,
    surfaces::{is_unpaved, REGIONAL_CLASSES},
};
use std::collections::HashSet;

// The Python server's own formula.
#[rustfmt::skip]
#[path = "../../../../earthfast/src/roadnet/regional.rs"]
mod formula;

const N: usize = REGIONAL_CLASSES.len();
const MIN_ROADS: usize = 3;
const MIN_M: f64 = 3000.;
const POOL_M: f64 = 1500.;
const SHARE: f64 = 0.75;
const US_TAGGED: f64 = 0.35;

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

    /// Mappers in the US tag the gravel roads and leave the paved ones
    /// without a surface. Where most have none, the vote says little.
    /// Service roads do not count: driveways are seldom tagged anywhere.
    /// roads: all that voted, the neighbours' too.
    pub fn in_us(self, roads: &[Road<'_>]) -> Self {
        let sample = roads
            .iter()
            .filter(|r| r.class != "service" && index(r.class).is_some())
            .map(|r| (r.id, r.surface.is_some(), r.length_m));
        if formula::tagged_share(sample).is_some_and(|share| share < US_TAGGED) {
            return Self {
                unpaved: [false; N],
                ..self
            };
        }
        self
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
    fn us_vote_needs_enough_roads_with_a_surface() {
        let with = |untagged| {
            let mut roads = vec![road("a", 1400.), road("b", 1400.), road("c", 1400.)];
            roads.iter_mut().for_each(|r| r.class = "residential");
            // An untagged driveway does not count.
            for (id, class, length_m) in [("d", "residential", untagged), ("e", "service", 90000.)]
            {
                roads.push(Road {
                    class,
                    surface: None,
                    ..road(id, length_m)
                });
            }
            roads
        };
        for (untagged, gravel) in [(7800., true), (7801., false)] {
            let roads = with(untagged);
            let vote = resolve(&roads, || Ok(vec![]));
            assert!(vote.is_unpaved("residential") && vote.is_unpaved("service"));
            assert_eq!(vote.in_us(&roads).is_unpaved("residential"), gravel);
            assert_eq!(vote.in_us(&roads).is_unpaved("service"), gravel);
        }
        assert!(resolve(&with(7800.)[..3], || Ok(vec![]))
            .in_us(&[])
            .is_unpaved("residential"));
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
