//! One option schema for server and supervisor entry points. Parsing here
//! records only explicit values. The host supplies settings and defaults.

mod convert;
#[path = "../../earthfast/src/server_flags/core.rs"]
pub mod core;
pub mod formatting;
pub mod help;
pub mod lexical;
pub mod paths;
#[path = "../../earthfast/src/server_flags/schema.rs"]
pub mod schema;

pub use convert::{imagery, IMAGERY_RETIRED, IMAGERY_SOURCES, MAX_CAP_GB};
pub(crate) use lexical::numeric;
use lexical::{decimal_digits, quoted, suffix};
use schema::{Flag, Kind, OPTIONS};
use std::{
    collections::BTreeMap,
    ffi::{OsStr, OsString},
    path::{Path, PathBuf},
};

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Path(PathBuf),
    Integer(i64),
    Number(f64),
    Text(String),
    Boolean(bool),
    Texture(u32),
    Textures(Vec<u32>),
    Radii(f64, f64),
    Imagery(Option<Vec<String>>),
}

#[derive(Debug, Default, Clone, PartialEq)]
pub struct Parsed(BTreeMap<&'static str, Value>);
impl Parsed {
    pub(crate) fn into_values(self) -> BTreeMap<&'static str, Value> {
        self.0
    }

    /// Use the canonical long option, e.g. "--horizon" for both polarities.
    pub fn get(&self, key: &str) -> Option<&Value> {
        self.0.get(key)
    }
    pub fn iter(&self) -> impl Iterator<Item = (&'static str, &Value)> {
        self.0.iter().map(|(&name, value)| (name, value))
    }
    pub fn integer(&self, key: &str) -> Option<i64> {
        if let Value::Integer(n) = self.get(key)? {
            Some(*n)
        } else {
            None
        }
    }
    pub fn number(&self, key: &str) -> Option<f64> {
        if let Value::Number(n) = self.get(key)? {
            Some(*n)
        } else {
            None
        }
    }
    pub fn path(&self, key: &str) -> Option<&Path> {
        if let Value::Path(path) = self.get(key)? {
            Some(path)
        } else {
            None
        }
    }
    pub fn text(&self, key: &str) -> Option<&str> {
        if let Value::Text(s) = self.get(key)? {
            Some(s)
        } else {
            None
        }
    }
    pub fn boolean(&self, key: &str) -> Option<bool> {
        if let Value::Boolean(b) = self.get(key)? {
            Some(*b)
        } else {
            None
        }
    }
    fn validate(&self, square: i64) -> Result<(), Error> {
        if let Some(path) = self.path("--cache-dir") {
            let s = path.to_string_lossy();
            if paths::drive_relative(&s, char::is_alphabetic) {
                return Err(Error::Invalid(format!(
                    "--cache-dir: {}",
                    paths::drive_message(&s)
                )));
            }
        }
        let problem = core::layout(
            self.text("--near-visual") != Some("terrain"),
            || Ok::<_, std::convert::Infallible>(self.integer("--cells").is_some_and(|n| n != 32)),
            || {
                Ok(self
                    .integer("--block")
                    .filter(|&n| n != 2048 / square)
                    .map(|n| n.to_string()))
            },
            || Ok(self.boolean("--horizon") == Some(true)),
        )
        .unwrap();
        if let Some(text) = problem {
            return Err(Error::Invalid(text));
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Error {
    Help,
    Invalid(String),
}

fn resolve(name: &str, full: &str) -> Result<Option<&'static str>, Error> {
    if let Some(flag) = OPTIONS.iter().find(|f| f.0 == name) {
        return Ok(Some(flag.0));
    }
    let mut names = std::iter::once("--help")
        .chain(OPTIONS.iter().flat_map(|flag| {
            std::iter::once(flag.0).chain((flag.1 == Kind::Boolean).then_some("--no-horizon"))
        }))
        .filter(|key| key.starts_with(name));
    let Some(key) = names.next() else {
        return Ok(None);
    };
    if let Some(second) = names.next() {
        let mut candidates = vec![key, second];
        candidates.extend(names);
        return Err(Error::Invalid(format!(
            "ambiguous option: {full} could match {}",
            candidates.join(", ")
        )));
    }
    Ok(Some(key))
}

fn option_like(arg: &OsStr) -> bool {
    let bytes = arg.as_encoded_bytes();
    if bytes.len() < 2 || bytes[0] != b'-' {
        return false;
    }
    if bytes.contains(&b' ') {
        if bytes.starts_with(b"-v") || bytes.starts_with(b"-h") {
            return true;
        }
        return arg
            .to_string_lossy()
            .split_once('=')
            .is_some_and(|(key, _)| {
                key.starts_with("--") && !matches!(resolve(key, key), Ok(None))
            });
    }
    // argparse treats plain negative decimal literals as values even when
    // another numeric spelling (e.g. an exponent) would require '='.
    let Some(s) = arg.to_str() else { return true };
    let text = decimal_digits(&s[1..]);
    let digits = |v: &str| v.bytes().all(|b| b.is_ascii_digit());
    !text.split_once('.').map_or_else(
        || digits(&text),
        |(a, b)| digits(a) && !b.is_empty() && digits(b),
    )
}

fn short(arg: &str, parsed: &mut Parsed) -> Result<bool, Error> {
    let Some(tail) = arg.strip_prefix('-') else {
        return Ok(false);
    };
    if !tail.starts_with(['h', 'v']) {
        return Ok(false);
    }
    let mut rest = tail;
    while let Some(letter) = rest.chars().next() {
        rest = &rest[letter.len_utf8()..];
        let name = if letter == 'h' {
            "-h/--help"
        } else {
            "-v/--verbose"
        };
        if let Some(value) = rest
            .strip_prefix('=')
            .or_else(|| rest.starts_with('-').then_some(rest))
        {
            return Err(Error::Invalid(format!(
                "argument {name}: ignored explicit argument {}",
                quoted(value.as_ref())
            )));
        }
        if letter == 'h' {
            return Err(Error::Help);
        }
        parsed.0.insert("--verbose", Value::Boolean(true));
        if !rest.is_empty() && !rest.starts_with(['h', 'v']) {
            return Err(Error::Invalid(format!(
                "argument {name}: ignored explicit argument {}",
                quoted(rest.as_ref())
            )));
        }
    }
    Ok(true)
}

/// Supervisor view using the default one-metre square.
pub fn parse(args: &[OsString]) -> Result<Parsed, Error> {
    parse_args(args, 1, "light_parse_chain")
}

/// Parse the server argument tail including any supervisor-supplied options.
/// The caller removes argv[0] and the launcher-only --server route first.
pub fn parse_with_grid(args: &[OsString], square: u32) -> Result<Parsed, Error> {
    parse_args(args, square, "parse_chain")
}

// The direct server and the supervisor use different imagery converter
// names in their argument diagnostics, even for the same grid resolution.
fn parse_args(args: &[OsString], square: u32, imagery_name: &'static str) -> Result<Parsed, Error> {
    if !matches!(square, 1 | 2) {
        return Err(Error::Invalid("ground square must be 1 or 2 metres".into()));
    }
    let square = i64::from(square);
    let mut result = Parsed::default();
    let mut unknown = Vec::new();
    let mut args = args.iter().peekable();
    while let Some(arg) = args.next() {
        let text = arg.to_string_lossy();
        if arg == "--" {
            unknown.push(text);
            unknown.extend(args.map(|s| s.to_string_lossy()));
            break;
        }
        if short(&text, &mut result)? {
            continue;
        }
        let (key, inline) = text
            .split_once('=')
            .map_or((text.as_ref(), None), |(key, _)| (key, Some(key.len() + 1)));
        let Some(name) = (if key.starts_with("--") {
            resolve(key, &text)?
        } else {
            None
        }) else {
            unknown.push(text);
            continue;
        };
        let inline = inline.map(|offset| suffix(arg, offset));
        if name == "--help" {
            return Err(if let Some(v) = inline {
                Error::Invalid(format!(
                    "argument -h/--help: ignored explicit argument {}",
                    quoted(&v)
                ))
            } else {
                Error::Help
            });
        }
        let positive = name != "--no-horizon";
        let canonical = if positive { name } else { "--horizon" };
        let Flag(key, kind, _, _) = OPTIONS
            .iter()
            .find(|f| f.0 == canonical)
            .expect("resolved schema flag");
        let label = match kind {
            Kind::Verbose => "-v/--verbose",
            Kind::Boolean => "--horizon/--no-horizon",
            _ => key,
        };
        let value =
            if inline.is_none() && matches!(kind, Kind::Boolean | Kind::Verbose | Kind::Switch) {
                Value::Boolean(positive)
            } else {
                let raw = inline
                    .as_deref()
                    .or_else(|| args.next_if(|s| !option_like(s)).map(|s| s.as_os_str()))
                    .ok_or_else(|| {
                        Error::Invalid(format!("argument {label}: expected one argument"))
                    })?;
                convert::convert(*kind, raw, square, imagery_name)
                    .map_err(|e| Error::Invalid(format!("argument {label}: {e}")))?
            };
        result.0.insert(key, value);
    }
    if !unknown.is_empty() {
        return Err(Error::Invalid(format!(
            "unrecognized arguments: {}",
            unknown.join(" ")
        )));
    }
    result.validate(square)?;
    Ok(result)
}

#[cfg(test)]
mod tests;
