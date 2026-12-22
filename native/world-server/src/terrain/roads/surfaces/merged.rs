//! Correct OSM surfaces when the joined source way covers only part of
//! a feature. Preserve source order for equal spans and equal total shares.
use super::{compensated_sum, kind, present, strip, token, Kind, Road, Rule};

fn look(class: &str, t: &str) -> usize {
    match t {
        "rock" | "rocky" | "bedrock" => 4,
        "grass" | "grass_paver" => 5,
        _ => kind(class, Some(t)) as usize,
    }
}

fn replacement<'a>(
    class: &str,
    osm: &str,
    own: &[(f64, f64)],
    rules: impl Iterator<Item = Rule<&'a str>>,
) -> Option<&'a str> {
    let mine = look(class, &token(osm));
    let mut share = [0.; 6];
    let mut order = [usize::MAX; 6];
    let mut best = [(0., None); 6];
    share[mine] = compensated_sum(own.iter().map(|(a, b)| b - a));
    order[mine] = 0;
    for (i, r) in rules.enumerate() {
        let value = strip(r.value);
        if !present(value) || value.eq_ignore_ascii_case("unknown") {
            continue;
        }
        let (start, end) = (f64::from(r.start), f64::from(r.end));
        let w = (end - start)
            - compensated_sum(own.iter().map(|&(a, b)| {
                let left = if a > start { a } else { start };
                let right = if b < end { b } else { end };
                (right - left).max(0.)
            }));
        if w <= 0. {
            continue;
        }
        let t = token(value);
        let k = if mine >= Kind::Gravel as usize && t == "unpaved" {
            mine
        } else {
            look(class, &t)
        };
        order[k] = order[k].min(i + 1);
        share[k] += w;
        if w > best[k].0 {
            best[k] = (w, Some(value));
        }
    }
    let mut winner = mine;
    for k in 0..6 {
        if share[k] > share[winner] || (share[k] == share[winner] && order[k] < order[winner]) {
            winner = k;
        }
    }
    if winner == mine {
        None
    } else {
        best[winner].1
    }
}

// Build reverse links in a single pass so each list reads in table order
// even when rows for different features are interleaved.
struct Index {
    head: Vec<usize>,
    next: Vec<usize>,
}
impl Index {
    fn new(n: usize, rules: &[Rule<&str>]) -> Result<Self, &'static str> {
        let mut head = vec![usize::MAX; n];
        let mut next = vec![usize::MAX; rules.len()];
        for (j, r) in rules.iter().enumerate().rev() {
            let slot = head
                .get_mut(r.feature)
                .ok_or("merged way feature outside layer")?;
            next[j] = std::mem::replace(slot, j);
        }
        Ok(Self { head, next })
    }
    fn indices(&self, feature: usize) -> impl Iterator<Item = usize> + '_ {
        let mut i = self.head[feature];
        std::iter::from_fn(move || {
            if i == usize::MAX {
                return None;
            }
            let j = i;
            i = self.next[j];
            Some(j)
        })
    }
}

/// Apply once to a newly decoded road layer, before surface resolution.
/// Return whether a joined value changed. Missing columns leave it intact.
pub fn correct_merged<'a>(
    roads: &mut [Road<'a>],
    records: Option<&[&str]>,
    ways: &[Rule<&str>],
    surfaces: &[Rule<&'a str>],
) -> Result<bool, &'static str> {
    let Some(records) = records else {
        return Ok(false);
    };
    if ways.is_empty() || surfaces.is_empty() || roads.iter().all(|r| r.osm.is_none()) {
        return Ok(false);
    }
    let n = roads.len();
    if records.len() != n {
        return Err("source records do not match road count");
    }
    let source = Index::new(n, ways)?;
    let table = Index::new(n, surfaces)?;
    let mut own = Vec::new();
    let mut changed = false;
    for (i, r) in roads.iter_mut().enumerate() {
        if source.head[i] == usize::MAX || table.head[i] == usize::MAX {
            continue;
        }
        let Some(osm) = r.osm.map(strip).filter(|s| present(s)) else {
            continue;
        };
        own.clear();
        own.extend(
            source
                .indices(i)
                .map(|j| ways[j])
                .filter(|w| w.value == records[i])
                .map(|w| (f64::from(w.start), f64::from(w.end))),
        );
        if own.is_empty() {
            continue;
        }
        if let Some(v) = replacement(r.class, osm, &own, table.indices(i).map(|j| surfaces[j])) {
            r.osm = Some(v);
            changed = true;
        }
    }
    // The reference rebuilds the whole string column after the first edit.
    if changed {
        for r in roads {
            r.osm.get_or_insert("None");
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_the_uncovered_share_votes_and_map_order_breaks_ties() {
        let rule = |value, start, end| Rule {
            feature: 0,
            value,
            start,
            end,
        };
        let rules = [rule("gravel", 0., 0.625), rule("sett", 0.625, 1.)];
        assert_eq!(
            replacement("service", "wood", &[(0., 0.25)], rules.into_iter()),
            Some("gravel")
        );
        assert_eq!(
            replacement("service", "wood", &[(0., 0.5)], rules.into_iter()),
            None
        );
    }
    #[test]
    fn generic_unpaved_preserves_specific_rough_surfaces() {
        let rules = [Rule {
            feature: 0,
            value: "UNPAVED",
            start: 0.,
            end: 1.,
        }];
        assert_eq!(
            replacement("track", "grass", &[(0., 0.1)], rules.into_iter()),
            None
        );
    }
}
