//! What the project's switch file (cdn.json) and the environment say about the
//! map cells. As in the Python server: overturepick.py, cdn.cip_build and
//! cip.reader.
use serde_json::Value;

/// A larger switch file is a mistake and is not read.
pub const LIMIT: usize = 256 * 1024;

/// The switch file, which must be an object.
pub fn parse(data: &[u8]) -> Option<Value> {
    if data.len() > LIMIT {
        return None;
    }
    serde_json::from_slice(data).ok().filter(Value::is_object)
}

/// An Overture release: a date from 2020 and a number, `2026-12-16.0`.
pub fn overture_ok(release: &str) -> bool {
    let b = release.as_bytes();
    let form = b.iter().enumerate().all(|(i, c)| match i {
        4 | 7 => *c == b'-',
        10 => *c == b'.',
        _ => c.is_ascii_digit(),
    });
    // The digits decide, so text compares as numbers do.
    form && matches!(b.len(), 12 | 13)
        && (b"202"..=b"209").contains(&&[b[0], b[1], b[2]])
        && ("01"..="12").contains(&&release[5..7])
        && ("01"..="31").contains(&&release[8..10])
}

/// The Overture release of the session: `pin` (BNGE_OVERTURE_RELEASE) if it is
/// one, else the switch's, else this build's `own`. The Python server also asks
/// Overture's catalogue whether the release exists. Here it is only used with
/// an index that names it.
pub fn overture<'a>(pin: Option<&'a str>, switch: &'a Value, own: &'a str) -> &'a str {
    let named = switch["overture"]["release"].as_str();
    (pin.map(str::trim).filter(|r| overture_ok(r)))
        .or_else(|| named.filter(|r| overture_ok(r)))
        .unwrap_or(own)
}

/// What the player has set by hand, spaces and all.
#[derive(Clone, Copy, Debug, Default)]
pub struct Env<'a> {
    /// BNE_V2_CIP: on, or nothing for the switch's word. Anything else is off.
    pub on: &'a str,
    /// BNE_V2_CIP_BUILD.
    pub build: &'a str,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Choice {
    /// No cells, and why.
    Off(&'static str),
    /// The cells of this build.
    Build(String),
    /// The cells of the build that the release's latest.json names.
    Latest,
}

/// A folder is named after the build, so only letters and digits will do.
pub fn build_ok(build: &str) -> bool {
    (1..=64).contains(&build.len()) && build.bytes().all(|c| c.is_ascii_alphanumeric())
}

/// As Python's bool().
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// The build of the session's cells, for the Overture release it reads.
pub fn choose(env: Env<'_>, switch: &Value, overture: &str) -> Choice {
    let named = match env.on.trim().to_lowercase().as_str() {
        "on" => &Value::Null,
        "" => {
            let cip = &switch["cip"];
            if !truthy(&cip["enabled"]) {
                return Choice::Off("the switch file does not turn them on");
            } else if cip["release"] != overture {
                return Choice::Off("the switch file names another Overture release");
            }
            &cip["build"]
        }
        _ => return Choice::Off("BNE_V2_CIP turns them off"),
    };
    let build = match (env.build.trim(), named) {
        ("", Value::Null) => return Choice::Latest,
        // A word that is no build at all turns them off, whatever was set.
        (_, Value::String(build)) if !build_ok(build) => "",
        ("", Value::String(build)) => build,
        (build, Value::Null | Value::String(_)) => build,
        _ => "",
    };
    if build_ok(build) {
        Choice::Build(build.to_owned())
    } else {
        Choice::Off("the name of the build is not valid")
    }
}

/// Does this session read the second archives of its Overture release? `set` is
/// their address by hand (BNGE_BNWT_URL), or "off". Else the switch file says it
/// (cdn.bnwt_base).
pub fn second(set: &str, switch: &Value, overture: &str) -> bool {
    let bnwt = &switch["bnwt"];
    match set.trim() {
        "" => truthy(&bnwt["enabled"]) && bnwt["release"] == overture,
        set => !set.eq_ignore_ascii_case("off"),
    }
}

/// The build that a latest.json names.
pub fn latest(data: &[u8]) -> Option<String> {
    let doc: Value = serde_json::from_slice(data).ok()?;
    let build = doc["build"].as_str()?;
    build_ok(build).then(|| build.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const OWN: &str = "2026-11-18.0";
    const RELEASE: &str = "2026-12-16.0";

    #[test]
    fn a_release_is_a_date_and_a_number() {
        for good in [OWN, "2020-01-01.0", "2099-12-31.99", "2026-02-31.10"] {
            assert!(overture_ok(good), "{good}");
        }
        for bad in [
            "",
            "2026-12-16",
            "2026-12-16.",
            "2026-12-16.100",
            "2019-12-16.0",
            "2100-12-16.0",
            "2026-13-16.0",
            "2026-00-16.0",
            "2026-12-32.0",
            "2026-12-00.0",
            "2026-12-16.0\n",
            " 2026-12-16.0",
            "2026_12-16.0",
            "2026-12-16.x",
            "2026-12-1\u{661}.0",
            "2026-12-16.0/..",
        ] {
            assert!(!overture_ok(bad), "{bad:?}");
        }
    }

    #[test]
    fn a_release_by_hand_goes_before_the_switch_files() {
        let named = json!({"overture": {"release": RELEASE}});
        assert_eq!(overture(None, &named, OWN), RELEASE);
        assert_eq!(
            overture(Some(" 2026-10-21.0 "), &named, OWN),
            "2026-10-21.0"
        );
        assert_eq!(overture(Some("latest"), &named, OWN), RELEASE);
        for other in [
            json!({}),
            json!({"overture": RELEASE}),
            json!({"overture": {"release": 2026}}),
            json!({"overture": {"release": "../2026-12-16.0"}}),
        ] {
            assert_eq!(overture(None, &other, OWN), OWN, "{other}");
        }
    }

    #[test]
    fn a_switch_file_is_a_small_object() {
        assert_eq!(parse(b" {\"a\": 1}\n"), Some(json!({"a": 1})));
        for bad in [&b""[..], b"[1]", b"1", b"{\"a\": ", b"<html></html>"] {
            assert_eq!(parse(bad), None);
        }
        let sized = |n: usize| [&b"{}"[..], &vec![b' '; n - 2]].concat();
        assert!(parse(&sized(LIMIT)).is_some());
        assert!(parse(&sized(LIMIT + 1)).is_none());
    }

    #[test]
    fn the_switch_file_decides_unless_the_player_does() {
        let build = |b: &str| Choice::Build(b.to_owned());
        let choice = |on, by_hand, cip: Value| {
            let env = Env { on, build: by_hand };
            match choose(env, &json!({"cip": cip}), RELEASE) {
                Choice::Off(_) => Choice::Off(""),
                other => other,
            }
        };
        let off = Choice::Off("");
        let on = json!({"enabled": true, "release": RELEASE});
        let named = json!({"enabled": true, "release": RELEASE, "build": "a1"});
        assert_eq!(choice("", "", on.clone()), Choice::Latest);
        assert_eq!(choice("", "", named.clone()), build("a1"));
        assert_eq!(choice(" ", " b2 ", named.clone()), build("b2"));
        // By hand, the switch file is not asked, not even for the build.
        assert_eq!(choice(" ON ", "", named.clone()), Choice::Latest);
        assert_eq!(choice("on", "b2", json!({"enabled": false})), build("b2"));
        assert_eq!(choice("on", "../b2", on.clone()), off);
        for word in ["off", "0", "1", "true"] {
            assert_eq!(choice(word, "b2", on.clone()), off, "{word}");
        }
        for cip in [
            Value::Null,
            json!("on"),
            json!([true]),
            json!({"release": RELEASE}),
            json!({"enabled": 0, "release": RELEASE}),
            json!({"enabled": "", "release": RELEASE}),
            json!({"enabled": true}),
            json!({"enabled": true, "release": OWN}),
            json!({"enabled": true, "release": RELEASE, "build": ""}),
            json!({"enabled": true, "release": RELEASE, "build": 7}),
            json!({"enabled": true, "release": RELEASE, "build": "a/b"}),
            json!({"enabled": true, "release": RELEASE, "build": "a".repeat(65)}),
        ] {
            assert_eq!(choice("", "", cip.clone()), off, "{cip}");
            // Nor does a build by hand help a switch file that is wrong.
            assert_eq!(choice("", "b2", cip.clone()), off, "{cip}");
        }
        assert_eq!(
            choice("", "", json!({"enabled": 1, "release": RELEASE})),
            Choice::Latest
        );
    }

    #[test]
    fn latest_names_a_build() {
        let doc = br#"{"build": "201352aeb0de6437"}"#;
        assert_eq!(latest(doc).as_deref(), Some("201352aeb0de6437"));
        for bad in [
            &br#"{"build": "../x"}"#[..],
            br#"{"build": 7}"#,
            br#"["a"]"#,
            b"<html>",
        ] {
            assert_eq!(latest(bad), None);
        }
    }
}
