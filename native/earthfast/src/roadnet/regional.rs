//! What the mapped surfaces of a cell's minor roads say about those without one. No Python and no NumPy in here: the
//! native server compiles this same file (world-server's terrain/roads/regional.rs).
use std::{collections::HashSet, hash::Hash};

/// roads.REGIONAL_US_TAGGED's share, by length, of the roads (id, has a surface value, length m) with a value; each id
/// once, its first copy. None without such roads.
pub fn tagged_share<'a>(rows: impl Iterator<Item = (&'a str, bool, f64)>) -> Option<f64> {
    let mut seen = HashSet::new();
    let (mut tagged, mut all) = (0.0, 0.0);
    for (id, has, len) in rows {
        if !len.is_finite() || !seen.insert(id) {
            continue;
        }
        all += len;
        if has {
            tagged += len;
        }
    }
    (all > 0.0).then(|| tagged / all)
}

/// The limits of roads.regional_unpaved (REGIONAL_SHARE, REGIONAL_MIN_M, REGIONAL_POOL_MIN_M, REGIONAL_MIN_ROADS).
pub struct Limits {
    pub share: f64,
    pub min_m: f64,
    pub pool_m: f64,
    pub min_roads: usize,
}

/// Roads by class: their length and their different names (or ids).
pub struct Votes<K> {
    classes: Vec<(f64, HashSet<K>)>,
    /// The classes in the order they came: the pool adds them up in it.
    order: Vec<usize>,
}

impl<K> Default for Votes<K> {
    fn default() -> Self {
        Votes { classes: Vec::new(), order: Vec::new() }
    }
}

impl<K: Eq + Hash> Votes<K> {
    pub fn add(&mut self, class: usize, key: K, metres: f64) {
        while self.classes.len() <= class {
            self.classes.push((0.0, HashSet::new()));
        }
        let (length, keys) = &mut self.classes[class];
        if keys.is_empty() {
            self.order.push(class);
        }
        *length += metres;
        keys.insert(key);
    }

    /// (length, different roads) of a class.
    fn of(&self, class: usize) -> (f64, usize) {
        self.classes.get(class).map_or((0.0, 0), |(length, keys)| (*length, keys.len()))
    }

    pub fn lengths(&self) -> Vec<f64> {
        self.order.iter().map(|&c| self.classes[c].0).collect()
    }
}

/// Per class of 0 .. classes: whether its roads without a surface are unpaved. rows: the roads with one, of the cell and
/// those round it (id, class, length m, unpaved, name or id); each id once, its first copy. A class with too few of its
/// own takes the vote of all together. sum: that of the server's own arithmetic.
pub fn vote<'a, K: Eq + Hash + Copy, E>(rows: impl Iterator<Item = (&'a str, usize, f64, bool, K)>, classes: usize,
                                        limits: &Limits, sum: impl Fn(&[f64]) -> Result<f64, E>)
                                        -> Result<Vec<bool>, E> {
    let (mut seen, mut pooled) = (HashSet::new(), HashSet::new());
    let (mut all, mut unpaved) = (Votes::default(), Votes::default());
    for (id, class, metres, is_unpaved, key) in rows {
        if !seen.insert(id) {
            continue;
        }
        all.add(class, key, metres);
        if is_unpaved {
            unpaved.add(class, key, metres);
            pooled.insert(key);
        }
    }
    let total = sum(&all.lengths())?;
    let pooled = total >= limits.pool_m && sum(&unpaved.lengths())? >= limits.share * total
        && pooled.len() >= limits.min_roads;
    Ok((0..classes).map(|c| {
        let ((length, roads), (unpaved_m, unpaved_roads)) = (all.of(c), unpaved.of(c));
        if roads > 0 && length >= limits.min_m && roads >= limits.min_roads {
            !(unpaved_m < limits.share * length) && (unpaved_roads >= limits.min_roads || pooled)
        } else {
            pooled
        }
    }).collect())
}

/// What tells two roads apart in the vote: the name, else the id.
pub fn vote_name(name: &str) -> Option<&str> {
    super::words::name(name).filter(|&name| name != "nan")
}
