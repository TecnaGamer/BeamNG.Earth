//! CCL.js data declarations. Accept scalar lists, new Array(...) and bounded
//! indexed writes. No expressions, property access, or script execution.
use super::*;
use std::collections::BTreeMap;

const MAX_COVERAGE_ROWS: usize = 8192;
type Columns = BTreeMap<String, Vec<String>>;

const CALLS: &[&str] = &["CALLSIGN", "CALL", "CALLSIGNS"];
const FREQUENCIES: &[&str] = &["FREQ", "FREQUENCY", "FREQS"];
const LATITUDES: &[&str] = &["LAT", "LATITUDE", "SITELAT"];
const LONGITUDES: &[&str] = &["LON", "LONG", "LONGITUDE", "SITELON"];
const SITES: &[&str] = &["SITENAME", "SITE", "SITELOC", "NAME"];
const STATES: &[&str] = &["SITESTATE", "STATE", "ST"];
const WATTS: &[&str] = &["WATTS", "PWR"];
const POWER: &[&str] = &["POWER"];
const STATUS: &[&str] = &["STATUS"];
const ZONES: &[&str] = &["COUNTY_ZONES", "COUNTYZONE", "ZONES", "ZONE"];

#[derive(Debug, Clone, PartialEq)]
pub struct Transmitter {
    pub call: String,
    pub frequency_mhz: f64,
    pub coordinates: Coordinates,
    pub power_kw: Option<f64>,
    pub site: String,
    pub state: String,
    pub status: String,
    pub county_zones: Vec<String>,
}

struct Input<'a>(&'a str);

fn hex(chars: &mut std::str::Chars<'_>, count: usize) -> Result<u32> {
    (0..count).try_fold(0, |n, _| {
        let digit = chars
            .next()
            .and_then(|c| c.to_digit(16))
            .ok_or(ParseError::Malformed)?;
        Ok(n * 16 + digit)
    })
}

fn escape(chars: &mut std::str::Chars<'_>) -> Result<char> {
    let code = match chars.next() {
        Some(c @ ('\\' | '\'' | '"' | '/')) => return Ok(c),
        Some('n') => return Ok('\n'),
        Some('r') => return Ok('\r'),
        Some('t') => return Ok('\t'),
        Some('x') => hex(chars, 2)?,
        Some('u') => {
            let high = hex(chars, 4)?;
            if (0xd800..=0xdbff).contains(&high) {
                if chars.next() != Some('\\') || chars.next() != Some('u') {
                    return Err(ParseError::Malformed);
                }
                let low = hex(chars, 4)?;
                if !(0xdc00..=0xdfff).contains(&low) {
                    return Err(ParseError::Malformed);
                }
                0x10000 + (high - 0xd800) * 1024 + low - 0xdc00
            } else {
                high
            }
        }
        _ => return Err(ParseError::Malformed),
    };
    char::from_u32(code).ok_or(ParseError::Malformed)
}

impl<'a> Input<'a> {
    fn space(&mut self) -> Result<()> {
        loop {
            self.0 = self.0.trim_start_matches(|c: char| c.is_ascii_whitespace());
            if let Some(rest) = self.0.strip_prefix("//") {
                self.0 = rest.trim_start_matches(|c| !matches!(c, '\n' | '\r'));
            } else if let Some(rest) = self.0.strip_prefix("/*") {
                self.0 = rest.split_once("*/").ok_or(ParseError::Malformed)?.1;
            } else {
                return Ok(());
            }
        }
    }

    fn eat(&mut self, token: &str) -> bool {
        if let Some(rest) = self.0.strip_prefix(token) {
            self.0 = rest;
            true
        } else {
            false
        }
    }

    fn require(&mut self, token: &str) -> Result<()> {
        self.space()?;
        if self.eat(token) {
            Ok(())
        } else {
            Err(ParseError::Malformed)
        }
    }

    fn word(&mut self) -> Result<&'a str> {
        self.space()?;
        if !self
            .0
            .starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        {
            return Err(ParseError::Malformed);
        }
        let n = self
            .0
            .find(|c: char| !(c.is_ascii_alphanumeric() || c == '_'))
            .unwrap_or(self.0.len());
        if n > NAME_CAP {
            return Err(ParseError::Limit);
        }
        let (word, rest) = self.0.split_at(n);
        self.0 = rest;
        Ok(word)
    }

    fn scalar(&mut self) -> Result<String> {
        self.space()?;
        if let Some(quote) = self.0.chars().next().filter(|c| matches!(c, '\'' | '"')) {
            let mut chars = self.0.chars();
            chars.next();
            let mut value = String::new();
            while let Some(c) = chars.next() {
                if c == quote {
                    self.0 = chars.as_str();
                    return Ok(value);
                }
                let c = match c {
                    '\\' => escape(&mut chars)?,
                    '\n' | '\r' | '\u{2028}' | '\u{2029}' => return Err(ParseError::Malformed),
                    _ => c,
                };
                value.push(c);
                if value.len() > 2048 {
                    return Err(ParseError::Limit);
                }
            }
            return Err(ParseError::Malformed);
        }
        if self.eat("null") {
            return Ok(String::new());
        }
        let n = self
            .0
            .find(|c: char| !(c.is_ascii_digit() || matches!(c, '.' | 'e' | 'E' | '+' | '-')))
            .unwrap_or(self.0.len());
        if n > 64 {
            return Err(ParseError::Limit);
        }
        let (number, rest) = self.0.split_at(n);
        if !number.parse::<f64>().is_ok_and(f64::is_finite) {
            return Err(ParseError::Malformed);
        }
        self.0 = rest;
        Ok(number.to_owned())
    }

    fn array(&mut self) -> Result<Vec<String>> {
        self.space()?;
        let constructor = !self.eat("[");
        let close = if constructor {
            if self.word()? != "new" || self.word()? != "Array" {
                return Err(ParseError::Malformed);
            }
            self.require("(")?;
            ")"
        } else {
            "]"
        };
        self.space()?;
        let numeric_first = self
            .0
            .starts_with(|c: char| c.is_ascii_digit() || matches!(c, '.' | '+' | '-'));
        let mut values = Vec::new();
        while !self.eat(close) {
            if values.len() == MAX_COVERAGE_ROWS {
                return Err(ParseError::Limit);
            }
            if !constructor && self.eat(",") {
                values.push(String::new());
                self.space()?;
                continue;
            }
            values.push(self.scalar()?);
            self.space()?;
            if self.eat(close) {
                break;
            }
            self.require(",")?;
            self.space()?;
        }
        if constructor && numeric_first && values.len() == 1 {
            let length = values
                .pop()
                .and_then(|s| s.parse::<usize>().ok())
                .ok_or(ParseError::Malformed)?;
            if length > MAX_COVERAGE_ROWS {
                return Err(ParseError::Limit);
            }
            values.resize_with(length, String::new);
        }
        Ok(values)
    }

    fn column_key(&mut self) -> Option<String> {
        let line = self.0.split([';', '\r', '\n']).next()?;
        let mut prefix = Input(line);
        let mut name = prefix.word().ok()?;
        if matches!(name, "var" | "let" | "const") {
            name = prefix.word().ok()?;
        }
        let name = name.to_ascii_uppercase();
        let known = [
            CALLS,
            FREQUENCIES,
            LATITUDES,
            LONGITUDES,
            SITES,
            STATES,
            WATTS,
            POWER,
            STATUS,
            ZONES,
        ]
        .iter()
        .any(|aliases| aliases.contains(&name.as_str()));
        if !known {
            return None;
        }
        self.0 = self.0.get(line.len() - prefix.0.len()..)?;
        Some(name)
    }

    fn skip_statement(&mut self) {
        // Ignore semicolons inside quoted metadata in unused columns.
        let mut quote = None;
        let mut escaped = false;
        for (i, c) in self.0.char_indices() {
            if matches!(c, '\r' | '\n') || c == ';' && quote.is_none() {
                self.0 = self.0.get(i + 1..).unwrap_or_default();
                return;
            }
            if escaped {
                escaped = false;
            } else if let Some(q) = quote {
                if c == q {
                    quote = None;
                }
                escaped = c == '\\';
            } else if matches!(c, '\'' | '"' | '`') {
                quote = Some(c);
            }
        }
        self.0 = "";
    }

    fn columns(mut self) -> Result<Columns> {
        let mut columns = Columns::new();
        self.space()?;
        while !self.0.is_empty() {
            let Some(key) = self.column_key() else {
                self.skip_statement();
                self.space()?;
                continue;
            };
            let after_key = self.0;
            self.space()?;
            if !self.0.starts_with(['[', '=']) {
                // A reference or method on a known name is still an unknown
                // statement. Leave the next line available to the parser.
                let gap = after_key
                    .get(..after_key.len() - self.0.len())
                    .unwrap_or_default();
                if !gap.contains(['\r', '\n']) {
                    self.skip_statement();
                    self.space()?;
                }
                continue;
            }
            if self.eat("[") {
                self.space()?;
                let n = self
                    .0
                    .find(|c: char| !c.is_ascii_digit())
                    .unwrap_or(self.0.len());
                let (index, rest) = self.0.split_at(n);
                let index = index.parse::<usize>().map_err(|_| ParseError::Malformed)?;
                if index >= MAX_COVERAGE_ROWS {
                    return Err(ParseError::Limit);
                }
                self.0 = rest;
                self.require("]")?;
                self.require("=")?;
                let value = self.scalar()?;
                let col = columns.entry(key).or_default();
                if col.len() <= index {
                    col.resize_with(index + 1, String::new);
                }
                *col.get_mut(index).ok_or(ParseError::Malformed)? = value;
            } else {
                self.require("=")?;
                let values = self.array()?;
                if columns.insert(key, values).is_some() {
                    return Err(ParseError::Malformed);
                }
            }
            let before = self.0;
            self.space()?;
            // JS also permits a line break to terminate these data statements.
            if !self.eat(";")
                && !self.0.is_empty()
                && !before
                    .get(..before.len() - self.0.len())
                    .is_some_and(|s| s.contains(['\r', '\n']))
            {
                return Err(ParseError::Malformed);
            }
            self.space()?;
        }
        Ok(columns)
    }
}

fn field(values: Option<&[String]>, index: usize) -> &str {
    values
        .and_then(|v| v.get(index))
        .map(String::as_str)
        .unwrap_or_default()
}

pub fn parse(input: &[u8]) -> Result<Vec<Transmitter>> {
    let text = utf8(input, 4 * MIB)?;
    let cols = Input(text.trim_start_matches('\u{feff}')).columns()?;
    let col = |names: &[&str]| {
        names
            .iter()
            .find_map(|name| cols.get(*name).map(Vec::as_slice))
    };
    let calls = col(CALLS).ok_or(ParseError::Malformed)?;
    let freqs = col(FREQUENCIES).ok_or(ParseError::Malformed)?;
    let lats = col(LATITUDES).ok_or(ParseError::Malformed)?;
    let lons = col(LONGITUDES).ok_or(ParseError::Malformed)?;
    if [freqs.len(), lats.len(), lons.len()]
        .iter()
        .any(|&n| n != calls.len())
    {
        return Err(ParseError::Malformed);
    }
    let sites = col(SITES);
    let states = col(STATES);
    let watts = col(WATTS);
    let powers = watts.or_else(|| col(POWER));
    let status = col(STATUS);
    let zones = col(ZONES);
    let mut rows = Vec::new();
    for (i, (((call, freq), lat), lon)) in calls.iter().zip(freqs).zip(lats).zip(lons).enumerate() {
        let Some(call) = source_id("nwr", &call.trim().to_ascii_uppercase()) else {
            continue;
        };
        let (Ok(mut mhz), Ok(lat), Ok(mut lon)) = (
            freq.trim().parse::<f64>(),
            lat.trim().parse::<f64>(),
            lon.trim().parse::<f64>(),
        ) else {
            continue;
        };
        if mhz > 1000.0 {
            mhz /= 1000.0;
        }
        let Some(frequency_mhz) = [162.4, 162.425, 162.45, 162.475, 162.5, 162.525, 162.55]
            .into_iter()
            .find(|v| (mhz - v).abs() < 0.00001)
        else {
            continue;
        };
        // Some CCL tables express US longitudes in degrees west. Guam and
        // the Northern Mariana Islands use east longitudes.
        if lat > 0.0
            && lon > 0.0
            && !((13.0..=21.0).contains(&lat) && (144.0..=146.5).contains(&lon))
        {
            lon = -lon;
        }
        let Some(coordinates) = Coordinates::new(lat, lon) else {
            continue;
        };
        if lat == 0.0 && lon == 0.0 {
            continue;
        }
        let county_zones: Vec<_> = field(zones, i)
            .split(|c: char| c == ',' || c == ';' || c.is_ascii_whitespace())
            .filter(|s| !s.is_empty())
            .map(|s| clean(s, NAME_CAP))
            .take(MAX_FIELDS + 1)
            .collect();
        if county_zones.len() > MAX_FIELDS {
            return Err(ParseError::Limit);
        }
        let power_kw = field(powers, i)
            .trim()
            .parse::<f64>()
            .ok()
            .filter(|n| n.is_finite() && *n > 0.0)
            .map(|n| {
                if watts.is_some() || n > 20.0 {
                    n / 1000.0
                } else {
                    n
                }
            });
        rows.push(Transmitter {
            call,
            frequency_mhz,
            coordinates,
            power_kw,
            site: clean(field(sites, i), NAME_CAP),
            state: clean(field(states, i), NAME_CAP),
            status: clean(field(status, i), NAME_CAP),
            county_zones,
        });
    }
    Ok(rows)
}
