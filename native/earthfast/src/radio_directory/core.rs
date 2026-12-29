//! Directory request plans and FCC manifest selection. No DNS, network,
//! arbitrary URLs or file contents are accepted from the response.
use std::path::Path;

pub type Point = (f64, f64);
pub type Request = (&'static str, String, usize);

pub fn snap((lat, lon): Point, step: f64) -> Point {
    // Python round() returns an integer, including for a negative half.
    let one = |v: f64| {
        let n = (v / step).round_ties_even();
        if n == 0. {
            0.
        } else {
            n * step
        }
    };
    (one(lat), (one(lon) + 180.).rem_euclid(360.) - 180.)
}

pub fn area((lat, lon): Point, country: &str) -> &'static str {
    if country == "JP" {
        "japan"
    } else if (-170.0..=-30.).contains(&lon) && (-57.0..=83.).contains(&lat) {
        "americas"
    } else {
        "world"
    }
}

fn form(text: &str) -> String {
    let mut result = String::with_capacity(text.len() + 128);
    const HEX: &[u8] = b"0123456789ABCDEF";
    for b in text.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'-' | b'.' | b'~' => {
                result.push(b as char)
            }
            b' ' => result.push('+'),
            _ => {
                result.push('%');
                result.push(HEX[(b >> 4) as usize] as char);
                result.push(HEX[(b & 15) as usize] as char)
            }
        }
    }
    result
}

pub fn plan(
    centre: Point,
    sources: &[String],
    country: &str,
    host: &str,
    base: &str,
    query: &str,
) -> Vec<Request> {
    let (lat, lon) = centre;
    let us = country == "US" || ((24.0..=50.).contains(&lat) && (-126.0..=-66.).contains(&lon));
    let has = |s: &str| sources.iter().any(|v| v == s);
    let mut out = Vec::new();
    if !host.is_empty() {
        let (la, lo) = snap(centre, 1.);
        out.push(("rb",format!("https://{host}/json/stations/search?geo_lat={la:.0}&geo_long={lo:.0}&geo_distance=310&limit=5000&has_geo_info=true&hidebroken=true&order=votes&reverse=true"),0))
    }
    if has("fcc") && us {
        out.push(("fcc", format!("{base}/manifest.json"), 128 << 10))
    }
    if has("wikidata") {
        let (la, lo) = snap(centre, 0.5);
        let q = query.replace("%s %s", &format!("{lo:.1} {la:.1}"));
        out.push((
            "wd",
            format!(
                "https://query.wikidata.org/sparql?format=json&query={}",
                form(&q)
            ),
            0,
        ))
    }
    if has("wb") && us {
        out.push((
            "nwr",
            "https://www.weather.gov/source/nwr/JS/CCL.js".to_owned(),
            0,
        ))
    }
    if has("icecast") {
        out.push(("yp", "https://dir.xiph.org/yp.xml".to_owned(), 0))
    }
    if has("iheart") && us {
        out.push((
            "iheart",
            "https://us.api.iheart.com/api/v2/content/liveStations?limit=5000&countryCode=US"
                .to_owned(),
            0,
        ))
    }
    if has("radiogarden") {
        out.push((
            "radiogarden",
            "https://radio.garden/api/ara/content/places".to_owned(),
            0,
        ))
    }
    out
}

pub fn rb_country(host: &str, country: &str) -> Option<String> {
    if country.len() != 2 || !country.bytes().all(|b| b.is_ascii_uppercase()) {
        return None;
    }
    Some(format!("https://{host}/json/stations/bycountrycodeexact/{country}?limit=5000&hidebroken=true&order=votes&reverse=true"))
}
pub fn channels(ident: &str) -> String {
    let escaped = form(ident).replace('+', "%20");
    format!("https://radio.garden/api/ara/content/page/{escaped}/channels")
}
pub fn tunein(names: &[String]) -> Vec<String> {
    let mut out = Vec::new();
    for (i, name) in names.iter().enumerate() {
        if !name.is_empty() && !names[..i].contains(name) {
            out.push(format!(
                "https://opml.radiotime.com/Search.ashx?query={}&types=station",
                form(name)
            ))
        }
    }
    out
}
pub fn mount(call: &str, am: bool) -> Option<(String, String)> {
    let upper = call.to_uppercase();
    let base = upper.split('-').next()?;
    if !(2..=8).contains(&base.len())
        || !base
            .bytes()
            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
    {
        return None;
    }
    let station = if am { "AM" } else { "FM" };
    Some((format!("{base}{station}"), base.to_owned()))
}

pub fn build_date(s: &str) -> bool {
    s.len() == 10
        && s.bytes().enumerate().all(|(i, b)| {
            if i == 4 || i == 7 {
                b == b'-'
            } else {
                b.is_ascii_digit()
            }
        })
}
fn sha(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}
fn digits(s: &str) -> bool {
    s.bytes().all(|b| b.is_ascii_digit())
}
pub fn generation(name: &str) -> Option<(&str, u64, &str)> {
    let (built, tail) = name.strip_suffix(".raw")?.split_once('_')?;
    let (sequence, digest) = tail.split_once('_')?;
    if !build_date(built) || sequence.len() != 16 || !digits(sequence) || !sha(digest) {
        return None;
    }
    Some((built, sequence.parse().ok()?, digest))
}

pub fn newest(folder: &Path, before: Option<&str>, built: &str) -> Option<String> {
    // Retain only the best candidate, even for a long-lived cache.
    let mut found = None;
    for entry in std::fs::read_dir(folder).ok()? {
        let Ok(name) = entry.ok()?.file_name().into_string() else {
            continue;
        };
        if name.starts_with(built)
            && before.is_none_or(|limit| name.as_str() < limit)
            && found.as_ref().is_none_or(|old| &name > old)
            && generation(&name).is_some()
        {
            found = Some(name);
        }
    }
    found
}

pub fn revision(built: &str, digest: &str, latest: Option<&str>) -> String {
    let next = match latest.and_then(generation) {
        Some((_, seq, prev)) => seq + u64::from(prev != digest),
        None => 0,
    };
    format!("{built}_{next:016}_{digest}.raw")
}

// FCC has 18 latitude rows × 36 longitude columns, once per band. Check
// every entry, even a distant one or one after the first 32 selected.
pub const TILE_COUNT: usize = 2 * 18 * 36;
const MAX_SHARDS: usize = 32;
const BAD_NAME: &str = "invalid FCC tile name";
const BAD_META: &str = "invalid FCC shard metadata";

#[derive(Debug)]
struct Shard {
    distance: f64,
    name: [u8; 8],
    size: u64,
    digest: String,
}
#[derive(Default)]
pub struct Selection {
    seen: [u64; TILE_COUNT.div_ceil(64)],
    nearest: Vec<Shard>,
}
pub type Tile = (String, u64, String);

impl Selection {
    pub fn add(
        &mut self,
        name: &str,
        size: u64,
        digest: &str,
        night: bool,
        distance: impl FnOnce(bool, Point) -> Option<f64>,
    ) -> Result<(), &'static str> {
        let Ok(raw): Result<[u8; 8], _> = name.as_bytes().try_into() else {
            return Err(BAD_NAME);
        };
        let [band, b'm', b'_', a, b, b'_', c, d] = raw else {
            return Err(BAD_NAME);
        };
        if !matches!(band, b'f' | b'a') || ![a, b, c, d].iter().all(u8::is_ascii_digit) {
            return Err(BAD_NAME);
        }
        let am = band == b'a';
        let y = (a - b'0') * 10 + b - b'0';
        let x = (c - b'0') * 10 + d - b'0';
        if y >= 18 || x >= 36 || size == 0 || size > (if am { 8 } else { 4 }) << 20 || !sha(digest)
        {
            return Err(BAD_META);
        }
        let idx = (usize::from(am) * 18 + usize::from(y)) * 36 + usize::from(x);
        let mask = 1u64 << (idx % 64);
        let chunk = &mut self.seen[idx / 64];
        if *chunk & mask != 0 {
            return Err(BAD_META);
        }
        *chunk |= mask;
        // Every point in a ten-degree tile lies within 790km of its centre.
        let far = am && night;
        let point = (-85. + 10. * f64::from(y), -175. + 10. * f64::from(x));
        let d = distance(far, point).ok_or("invalid position")?;
        if d > 790. + if far { 1400. + 300. } else { 230. } {
            return Ok(());
        }
        // Preserve the previous distance, then lexical tile name ordering.
        let slot = self
            .nearest
            .partition_point(|v| v.distance < d || (v.distance == d && v.name < raw));
        if slot < MAX_SHARDS {
            if self.nearest.len() == MAX_SHARDS {
                self.nearest.pop();
            }
            self.nearest.insert(
                slot,
                Shard {
                    distance: d,
                    name: raw,
                    size,
                    digest: digest.to_owned(),
                },
            );
        }
        Ok(())
    }
    pub fn finish(self, base: &str, built: &str) -> Vec<Tile> {
        self.nearest
            .into_iter()
            .map(|v| {
                let tile = std::str::from_utf8(&v.name).expect("validated ASCII tile name");
                (format!("{base}/{built}/{tile}.txt"), v.size, v.digest)
            })
            .collect()
    }
}

pub fn game_utc(year: i32, month: u8, day: u8, t: f64, offset: f64) -> Option<f64> {
    if !(1..=9999).contains(&year)
        || !(1..=12).contains(&month)
        || !(0.0..=1.).contains(&t)
        || !(-14.0..=14.).contains(&offset)
    {
        return None;
    }
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let lengths = [
        31,
        28 + u8::from(leap),
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let i = usize::from(month - 1);
    if day == 0 || day > lengths[i] {
        return None;
    }
    let before = |y: i32| 365 * y + y / 4 - y / 100 + y / 400;
    let days = before(year - 1) - before(1969)
        + lengths[..i].iter().map(|v| i32::from(*v)).sum::<i32>()
        + i32::from(day)
        - 1;
    Some((f64::from(days) + (t + 0.5) % 1.) * 86400. - offset * 3600.)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn local_and_far_cutoffs() {
        let mut s = Selection::default();
        for (tile, distance) in [
            ("am_11_00", 2490.),
            ("am_11_01", 2490.01),
            ("fm_11_00", 1020.),
            ("fm_11_01", 1020.01),
        ] {
            s.add(tile, 1, &"a".repeat(64), true, |far, point| {
                assert_eq!(far, tile.starts_with("am"));
                assert_eq!(point.0, 25.);
                Some(distance)
            })
            .unwrap();
        }
        let rows = s.finish("base", "day");
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].0, "base/day/fm_11_00.txt");
        assert_eq!(rows[1].0, "base/day/am_11_00.txt");
    }
    #[test]
    fn sorted_bounded_selection_and_duplicates() {
        let mut s = Selection::default();
        let sha = "b".repeat(64);
        for col in (0..36).rev() {
            s.add(&format!("fm_00_{col:02}"), 4 << 20, &sha, false, |_, _| {
                Some(1.)
            })
            .unwrap();
        }
        assert_eq!(
            s.add("fm_00_35", 1, &sha, false, |_, _| None),
            Err(BAD_META)
        );
        let rows = s.finish("base", "day");
        assert_eq!(rows.len(), 32);
        assert_eq!(rows[31].0, "base/day/fm_00_31.txt");
    }
    #[test]
    fn generation_order() {
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let name = revision("2026-11-01", &a, None);
        assert_eq!(name, revision("2026-11-01", &a, Some(&name)));
        let next = revision("2026-11-01", &b, Some(&name));
        assert_eq!(generation(&next), Some(("2026-11-01", 1, b.as_str())));
        assert!(generation(&next.to_uppercase()).is_none());
    }
    #[test]
    fn escaped_paths_and_scope() {
        assert!(rb_country("x", "XX/US").is_none());
        assert!(mount("X/Y", true).is_none());
        assert!(channels("X+ Y/Z").ends_with("/X%2B%20Y%2FZ/channels"));
        assert_eq!(
            tunein(&["A B".into(), "A B".into()]),
            ["https://opml.radiotime.com/Search.ashx?query=A+B&types=station"]
        );
        assert_eq!(snap((-0.5, 179.5), 1.), (0., -180.));
    }
    #[test]
    fn game_time_boundary() {
        assert_eq!(game_utc(1970, 1, 1, 0.5, 0.), Some(0.));
        assert_eq!(game_utc(1969, 12, 31, 0.5, -1.), Some(-82800.));
        assert!(game_utc(1900, 2, 29, 1., 0.).is_none());
        assert!(game_utc(2000, 2, 29, 1., 0.).is_some());
    }
}
