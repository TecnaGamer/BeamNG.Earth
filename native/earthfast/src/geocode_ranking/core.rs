//! Geocoder ranking policy. Strings reaching the comparison kernel have
//! already been normalized with the host's Unicode tables.
use crate::{dm::Dm, py_hypot};
use std::collections::HashMap;

pub const WEAK: f64 = 0.8;
pub const KEEP: f64 = 0.45;
pub const FLOOR: f64 = 0.3;
const STREET: &[&str] = &[
    "strasse", "gasse", "weg", "pfad", "allee", "platz", "steig", "chaussee", "street", "road",
    "avenue", "lane", "drive", "rue", "via",
];

fn replace_after_letter(s: &str, needle: &str, replacement: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut start = 0;
    for (i, _) in s.match_indices(needle) {
        if i > 0 && s.as_bytes()[i - 1].is_ascii_lowercase() {
            out.push_str(&s[start..i]);
            out.push_str(replacement);
            start = i + needle.len();
        }
    }
    out.push_str(&s[start..]);
    out
}

/// The comparison spelling is order sensitive. Removing punctuation
/// before expanding "str." would lose the terminal period.
pub fn fold(mut s: String) -> String {
    for (from, to) in [("ue", "u"), ("oe", "o"), ("ae", "a"), ("str.", "strasse")] {
        if s.contains(from) {
            s = replace_after_letter(&s, from, to);
        }
    }
    let mut space = false;
    let mut result = String::with_capacity(s.len());
    for c in s.chars() {
        if !c.is_ascii() || c.is_ascii_alphanumeric() || c == '_' {
            if space {
                result.push(' ');
            }
            result.push(c);
            space = false;
        } else {
            space = !result.is_empty();
        }
    }
    result
}

#[derive(Debug)]
pub struct Text {
    pub folded: String,
    pub compact: String,
    pub digits: bool,
}
impl Text {
    pub fn new(folded: String, digits: bool) -> Self {
        let compact = folded.replace(' ', "");
        Self {
            folded,
            compact,
            digits,
        }
    }
    pub fn street(&self) -> bool {
        self.folded
            .split_whitespace()
            .any(|w| STREET.iter().any(|end| w.ends_with(end)))
    }
}

// Compatibility with SequenceMatcher(None, a, b).ratio(). Partition
// around the longest shared contiguous block, breaking ties by earliest
// start in a and then b. Very frequent letters in a long second argument
// can extend a block, but do not seed one.
fn ratio(a: &str, b: &str) -> f64 {
    if a == b {
        return 1.;
    }
    if a.is_empty() || b.is_empty() {
        return 0.;
    }
    let (a, b) = (a.chars().collect::<Vec<_>>(), b.chars().collect::<Vec<_>>());
    let mut positions = HashMap::<char, Vec<usize>>::new();
    for (j, &c) in b.iter().enumerate() {
        positions.entry(c).or_default().push(j);
    }
    if b.len() >= 200 {
        positions.retain(|_, v| v.len() <= 1 + b.len() / 100);
    }
    let mut ranges = vec![(0, a.len(), 0, b.len())];
    let mut matched = 0;
    while let Some((a0, a1, b0, b1)) = ranges.pop() {
        let mut prev = vec![(0usize, 0usize); b1 - b0];
        let (mut x, mut y, mut n) = (a0, b0, 0);
        for (i, c) in a.iter().enumerate().take(a1).skip(a0) {
            let Some(js) = positions.get(c) else {
                continue;
            };
            // Backwards, so the previous diagonal remains available.
            for &j in js.iter().rev() {
                if j >= b1 {
                    continue;
                }
                if j < b0 {
                    break;
                }
                let k = j - b0;
                let size = if k > 0 && prev[k - 1].0 == i {
                    1 + prev[k - 1].1
                } else {
                    1
                };
                prev[k] = (i + 1, size);
                if size > n || (size == n && i + 1 - size == x && j + 1 - size < y) {
                    (x, y, n) = (i + 1 - size, j + 1 - size, size);
                }
            }
        }
        while x > a0 && y > b0 && a[x - 1] == b[y - 1] {
            x -= 1;
            y -= 1;
            n += 1;
        }
        while x + n < a1 && y + n < b1 && a[x + n] == b[y + n] {
            n += 1;
        }
        if n > 0 {
            matched += n;
            if x > a0 && y > b0 {
                ranges.push((a0, x, b0, y));
            }
            if x + n < a1 && y + n < b1 {
                ranges.push((x + n, a1, y + n, b1));
            }
        }
    }
    2. * matched as f64 / (a.len() + b.len()) as f64
}

pub fn fit(q: &Text, name: &Text, detail: &str) -> f64 {
    let (a, b) = (&q.compact, &name.compact);
    if a.is_empty() || b.is_empty() {
        return 0.;
    }
    if a == b {
        return 1.;
    }
    if b.starts_with(a) {
        return 0.9;
    }
    let mut words = q.folded.split_whitespace();
    let have = name.folded.split_whitespace();
    if words.clone().all(|w| have.clone().any(|h| w == h)) {
        return 0.88;
    }
    let hay = have.chain(detail.split_whitespace());
    if words.clone().all(|w| hay.clone().any(|h| h.starts_with(w))) {
        return 0.85;
    }
    if b.contains(a) {
        return 0.8;
    }
    let (mut got, mut total) = (0, 0);
    for w in words.by_ref() {
        let n = w.chars().count();
        total += n;
        if hay
            .clone()
            .any(|h| h.starts_with(w) || (h.chars().count() > 3 && w.starts_with(h)))
        {
            got += n;
        }
    }
    let part = 0.75 * got as f64 / total.max(1) as f64;
    part.max(0.85 * ratio(a, b).sq())
}

pub fn same(a: &Text, b: &Text, d: f64, wiki: bool) -> bool {
    if a.compact == b.compact && d < if wiki { 30. } else { 3. } {
        return true;
    }
    if d >= 0.5 {
        return false;
    }
    let shared = a
        .folded
        .split_whitespace()
        .any(|w| w.chars().count() >= 4 && b.folded.split_whitespace().any(|v| v == w));
    shared
        || a.compact.contains(&b.compact)
        || b.compact.contains(&a.compact)
        || ratio(&a.compact, &b.compact) >= 0.6
}

pub fn wiki(kind: &str) -> bool {
    matches!(kind, "wikipedia" | "wikidata")
}
pub fn result_type(kind: &str) -> &'static str {
    if matches!(
        kind,
        "house"
            | "road"
            | "street"
            | "residential"
            | "pedestrian"
            | "service"
            | "living_street"
            | "tertiary"
            | "secondary"
            | "primary"
            | "unclassified"
    ) {
        "address"
    } else {
        "name"
    }
}

#[derive(Clone, Copy)]
pub struct Location(pub f64, pub f64);
impl Location {
    pub fn km(self, to: Self) -> f64 {
        let x = (to.1 - self.1) * ((self.0 + to.0) / 2.).to_radians().dcos();
        111.2 * py_hypot(x, to.0 - self.0)
    }
    pub fn globe(self, to: Self) -> f64 {
        let (a, b) = (self.0.to_radians(), to.0.to_radians());
        let x = ((b - a) / 2.).dsin();
        let y = ((to.1 - self.1).to_radians() / 2.).dsin();
        let h = (x * x + a.dcos() * b.dcos() * y * y).max(0.).min(1.);
        12742. * h.sqrt().datan2((1. - h).sqrt())
    }
}

pub struct Factors {
    pub wiki: bool,
    pub rank: f64,
    pub importance: f64,
    pub distance: Option<f64>,
    pub number: bool,
}
pub fn score(q: &Text, name: &Text, fit: f64, f: Factors) -> f64 {
    let mut s = fit;
    let address = q.digits && !f.wiki;
    let (mut found, mut total) = (0, 0);
    for word in q.folded.split_whitespace() {
        total += 1;
        if name.folded.split_whitespace().any(|v| v == word) {
            found += 1;
        }
    }
    s += (if address { 0.3 } else { 0.1 }) * found as f64 / total.max(1) as f64;
    s += (if address { 0.2 } else { 0.06 }) / f.rank.max(1.);
    s += 1.5 * (f.importance - 0.4).max(0.);
    if let Some(d) = f.distance {
        let (weight, scale) = if f.wiki { (0.06, 300.) } else { (0.15, 100.) };
        s += weight * (-d / scale).dexp();
    }
    if q.digits && (name.digits || f.number) {
        s += 0.1;
    }
    s
}

pub fn route_rank(net: &str) -> u8 {
    match net {
        "us:i" => 0,
        "us:us" => 1,
        s if s.starts_with("us:") => 2,
        _ => 3,
    }
}
pub fn road_route(routes: &str) -> Option<(&str, &str)> {
    routes
        .split(';')
        .filter_map(|part| {
            let mut fields = part.split('|');
            let (net, num) = (fields.next()?, fields.next()?);
            (!num.is_empty()).then_some((net, num))
        })
        .min_by_key(|(net, _)| route_rank(&net.to_ascii_lowercase()))
}

pub struct RoadView {
    center: Location,
    mx: f64,
}
impl RoadView {
    pub fn new(center: Location) -> Self {
        Self {
            center,
            mx: 111320. * center.0.to_radians().dcos(),
        }
    }
    pub fn distance(&self, coords: impl Iterator<Item = (f64, f64)>) -> f64 {
        let mut points =
            coords.map(|(x, y)| ((x - self.center.1) * self.mx, (y - self.center.0) * 110540.));
        let Some(mut a) = points.next() else {
            return f64::INFINITY;
        };
        let mut nearest = f64::INFINITY;
        for b in points {
            let (dx, dy) = (b.0 - a.0, b.1 - a.1);
            let l2 = (dx * dx + dy * dy).max(1e-9);
            let t = (-(a.0 * dx + a.1 * dy) / l2).clamp(0., 1.);
            let distance = (a.0 + dx * t).dhypot(a.1 + dy * t);
            if distance.is_nan() {
                return distance;
            }
            nearest = nearest.min(distance);
            a = b;
        }
        nearest
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn comparison_spelling() {
        assert_eq!(fold(" hauptstr.  muenchen".into()), "hauptstrasse munchen");
        assert_eq!(fold("aero-weg".into()), "aero weg");
        assert!(Text::new("main street".into(), false).street());
    }
    #[test]
    fn blocks_and_ties() {
        assert_eq!(ratio("tide", "diet"), 0.25);
        assert_eq!(ratio("diet", "tide"), 0.5);
        assert_eq!(ratio("東京港", "東京店"), 2. / 3.);
        assert_eq!(
            ratio(&"a".repeat(201), &("b".to_owned() + &"a".repeat(200))),
            0.
        );
    }
    #[test]
    fn routes() {
        assert_eq!(road_route("us:us|44;us:i|20;us:i|40"), Some(("us:i", "20")));
        assert_eq!(road_route("us:i|;us:mt|4"), Some(("us:mt", "4")));
        let view = RoadView::new(Location(0., 0.));
        assert_eq!(view.distance([(-1., 0.), (1., 0.)].into_iter()), 0.);
    }
    #[test]
    fn world_distances() {
        let a = Location(0., 179.99);
        let b = Location(0., -179.99);
        assert!(a.globe(b) < 3.);
        assert!(a.km(b) > 39000.);
    }
}
