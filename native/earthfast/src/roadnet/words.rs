//! The map's words for a road: its surface, its sidewalks, its name. No Python and no NumPy in here: the native server
//! compiles this same file (world-server's terrain/roads/surfaces.rs).
use std::{borrow::Cow, collections::HashMap, convert::Infallible};

/// Python's str.isspace() of one character: Unicode White_Space, and the separators U+001C-U+001F (bidirectional
/// class B / S), which Python counts and Rust's char::is_whitespace does not.
pub fn isspace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Python's str.strip() (no argument).
pub fn strip(s: &str) -> &str {
    s.trim_matches(isspace)
}

/// Whether Python's s.lower() == key, for an ASCII key: only an ASCII s can lower to it (no other character lowers to
/// an ASCII letter but the Kelvin sign's "k", which no key here holds; checked by the callers' keys).
pub fn lower_is(s: &str, key: &str) -> bool {
    debug_assert!(key.is_ascii() && !key.contains('k'));
    s.eq_ignore_ascii_case(key)
}

/// A column's text for no value.
pub fn missing(s: &str) -> bool {
    s.is_empty() || lower_is(s, "nan") || lower_is(s, "none")
}

/// What the two servers do each in their own way: str.lower() of any text (the tables of their Unicode version) and
/// the sum of several numbers (Python's sum() changed its rounding in 3.12).
pub trait Host {
    type Error;
    fn lower<'a>(&self, s: &'a str) -> Result<Cow<'a, str>, Self::Error>;
    fn sum(&self, terms: &[f64]) -> Result<f64, Self::Error>;
}

/// roads.surface_token of a value: lower-cased, the part before the first ";" or ":", stripped.
pub fn token<'a, H: Host>(host: &H, s: &'a str) -> Result<Cow<'a, str>, H::Error> {
    fn cut(s: &str) -> &str {
        strip(s.split([';', ':']).next().unwrap_or(""))
    }
    Ok(match host.lower(s)? {
        Cow::Borrowed(s) => Cow::Borrowed(cut(s)),
        Cow::Owned(s) => Cow::Owned(cut(&s).to_owned()),
    })
}

/// The kinds of surface in the order of their codes (roads._KINDS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i8)]
pub enum Kind {
    Paved,
    Cobble,
    Gravel,
    Dirt,
}

impl Kind {
    pub fn unpaved(self) -> bool {
        matches!(self, Self::Gravel | Self::Dirt)
    }
}

/// The set of roads.py that has a token: PAVED, COBBLE with COBBLE_ALIASES, GRAVEL, UNPAVED, asked in this order.
#[derive(Clone, Copy)]
pub enum List {
    Paved,
    Cobble,
    Gravel,
    Unpaved,
}

/// roads.surface_kind given its token and the token's set. Generic "unpaved" is gravel but on a track. A token in no
/// set is like none: the class decides (STYLE's paved flag).
pub fn kind<E>(token: Option<&str>, list: Option<List>, track: impl FnOnce() -> Result<bool, E>,
               paved: impl FnOnce() -> Result<bool, E>) -> Result<Kind, E> {
    Ok(match list {
        Some(List::Paved) => Kind::Paved,
        Some(List::Cobble) => Kind::Cobble,
        Some(List::Gravel) => Kind::Gravel,
        _ if token == Some("unpaved") && !track()? => Kind::Gravel,
        Some(List::Unpaved) => Kind::Dirt,
        None if paved()? => Kind::Paved,
        None => Kind::Dirt,
    })
}

/// roads.py's tables of surfaces.
pub trait Table {
    fn list(&self, token: &str) -> Option<List>;
    /// STYLE's paved flag of the class, or of "unknown".
    fn paved(&self, class: Option<&str>) -> bool;

    fn kind_of(&self, class: Option<&str>, token: Option<&str>) -> Kind {
        let list = token.and_then(|t| self.list(t));
        let got = kind::<Infallible>(token, list, || Ok(class == Some("track")), || Ok(self.paved(class)));
        got.unwrap_or_else(|never| match never {})
    }
}

/// Surfaces that are drawn as ground (roads.ROCKISH, GRASSY).
pub trait Ground {
    fn rockish(&self, token: &str) -> bool;
    fn grassy(&self, token: &str) -> bool;
}

/// Tokens in order of first appearance, and the index of each.
#[derive(Default)]
pub struct Tokens<'a> {
    pub list: Vec<Cow<'a, str>>,
    at: HashMap<Cow<'a, str>, i32>,
}

impl<'a> Tokens<'a> {
    pub fn index(&mut self, token: Cow<'a, str>) -> i32 {
        if let Some(&k) = self.at.get(&token) {
            return k;
        }
        let k = self.list.len() as i32;
        self.list.push(token.clone());
        self.at.insert(token, k);
        k
    }
}

/// The surface that the aerial photo's verdict gives a road without one: gravel but on a track, which stays as it is;
/// a paved one says something new about a track only.
pub fn photo_surface(unpaved: bool, class: &str) -> Option<&'static str> {
    match (unpaved, class == "track") {
        (true, false) => Some("gravel"),
        (false, true) => Some("asphalt"),
        _ => None,
    }
}

/// Whether a road in Sweden has an OpenStreetMap surface tag of its own (compared as it is written).
pub fn tagged(s: &str) -> bool {
    !matches!(s, "" | "None" | "nan")
}

/// The surface of a road made of several ways, whose OpenStreetMap value is that of one of them (osm; own: that way's
/// parts of the road). rules: the map's surfaces along it (value, start, end). What looks the same is added up; where
/// another look covers more than osm's, its longest value. None: osm stays. Equal shares: the first in map order.
pub fn replacement<'a, H: Host + Table + Ground>(host: &H, class: &str, osm: &str, own: &[(f64, f64)],
                                        rules: impl Iterator<Item = (&'a str, f64, f64)>)
                                        -> Result<Option<&'a str>, H::Error> {
    // (the kinds' codes, then rock and grass, which are drawn as ground)
    let look = |token: &str| {
        if host.rockish(token) { 4 }
        else if host.grassy(token) { 5 }
        else { host.kind_of(Some(class), Some(token)) as usize }
    };
    let sum = |f: &dyn Fn(f64, f64) -> f64| match own {
        [] => Ok(0.0),
        &[(a, b)] => Ok(0.0 + f(a, b)),
        _ => host.sum(&own.iter().map(|&(a, b)| f(a, b)).collect::<Vec<_>>()),
    };
    let mine = look(&token(host, osm)?);
    let mut order = vec![mine];
    let mut share = [0.0; 6];
    let mut best = [(0.0, None); 6];
    share[mine] = sum(&|a, b| b - a)?;
    for (value, s, e) in rules {
        let v = strip(value);
        if missing(v) || host.lower(v)? == "unknown" {
            continue;
        }
        let w = (e - s) - sum(&|a, b| {
            let left = if a > s { a } else { s };
            let right = if b < e { b } else { e };
            (right - left).max(0.0)
        })?;
        if w <= 0.0 {
            continue;
        }
        let token = token(host, v)?;
        let look = if mine >= Kind::Gravel as usize && token == "unpaved" { mine } else { look(&token) };
        if !order.contains(&look) {
            order.push(look);
        }
        share[look] += w;
        if w > best[look].0 {
            best[look] = (w, Some(v));
        }
    }
    let mut winner = mine;
    for &look in &order[1..] {
        if share[look] > share[winner] {
            winner = look;
        }
    }
    Ok(if winner == mine { None } else { best[winner].1 })
}

/// roads.SIDEWALK_TAG's keys by the kernels' side code (roads._SIDES_OF: both, left, right, none).
pub fn sidewalk(s: &str) -> Option<i8> {
    let s = strip(s);
    let is = |keys: &[&str]| keys.iter().any(|key| lower_is(s, key));
    if is(&["both"]) {
        Some(0)
    } else if is(&["left"]) {
        Some(1)
    } else if is(&["right"]) {
        Some(2)
    } else if is(&["no", "none", "separate"]) {
        Some(3)
    } else {
        None
    }
}

/// roads.cycle_streets: with these sides, pavements mapped on it, a cycleway is a street.
pub fn walked(sides: Option<i8>) -> bool {
    matches!(sides, Some(0..=2))
}

/// A ring by its junction tag.
pub fn ring(junction: &str) -> bool {
    matches!(junction, "roundabout" | "circular")
}

/// A smoothness that a gravel road does not have.
pub fn smooth(s: &str) -> bool {
    let s = strip(s);
    ["excellent", "good", "intermediate"].iter().any(|key| lower_is(s, key))
}

/// A road's name in a column where "None" and "" are none.
pub fn name(s: &str) -> Option<&str> {
    Some(strip(s)).filter(|s| !matches!(*s, "" | "None"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_as_python_reads_them() {
        assert_eq!(strip("\u{1c}\u{a0} a b\u{1f}\n"), "a b");
        assert!(missing("NaN") && missing("") && !missing("no") && !lower_is("nón", "non"));
        assert_eq!([" Both ", "RIGHT", "separate", "yes"].map(sidewalk), [Some(0), Some(2), Some(3), None]);
        assert!(walked(Some(0)) && walked(Some(2)) && !walked(Some(3)) && !walked(None));
        assert!(smooth("\u{1f}Good") && !smooth("bad") && ring("circular") && !ring("Circular"));
        assert_eq!([" A1 ", " None", "nan"].map(name), [Some("A1"), None, Some("nan")]);
        assert!(!tagged("nan") && tagged(" nan "));
    }

    #[test]
    fn a_photo_says_something_new_about_some_roads_only() {
        assert_eq!([(true, "track"), (true, "service"), (false, "track"), (false, "service")]
            .map(|(unpaved, class)| photo_surface(unpaved, class)), [None, Some("gravel"), Some("asphalt"), None]);
    }

    #[test]
    fn tokens_by_first_appearance() {
        let mut t = Tokens::default();
        assert_eq!(["b", "a", "b"].map(|s| t.index(s.into())), [0, 1, 0]);
        assert_eq!(t.list, ["b", "a"]);
    }
}
