//! Provider ordering is independent of the HTTP transport and JSON parser.
use std::fmt::Write;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Provider {
    Valhalla,
    Osrm,
}
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Failure {
    NoRoute,
    Unavailable,
    Fatal,
}

// No annotation for ordinary routes. An unavailable service must not be
// reported to the game as evidence that motorway avoidance was impossible.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Avoided {
    Omit,
    Unknown,
    Answer(bool),
}

pub fn plan<T, E>(
    avoid: bool,
    has_heading: bool,
    mut request: impl FnMut(Provider, bool) -> Result<T, (Failure, E)>,
) -> Result<(T, Avoided), E> {
    let mut note = Avoided::Omit;
    if avoid {
        for heading in [true, false].into_iter().filter(|h| !h || has_heading) {
            match request(Provider::Valhalla, heading) {
                Ok(route) => return Ok((route, Avoided::Answer(true))),
                Err((Failure::Fatal, e)) => return Err(e),
                Err((Failure::NoRoute, _)) => note = Avoided::Answer(false),
                Err((Failure::Unavailable, _)) => {
                    note = Avoided::Unknown;
                    break;
                }
            }
        }
    }
    if has_heading {
        match request(Provider::Osrm, true) {
            Ok(route) => return Ok((route, note)),
            Err((Failure::NoRoute, _)) => (),
            Err((_, e)) => return Err(e),
        }
    }
    request(Provider::Osrm, false)
        .map(|route| (route, note))
        .map_err(|(_, e)| e)
}

pub fn osrm(template: &str, points: &[(f64, f64)], bearing: Option<u16>, range: u16) -> String {
    let mut coords = String::with_capacity(points.len() * 24);
    for (i, &(lat, lon)) in points.iter().enumerate() {
        if i != 0 {
            coords.push(';');
        }
        write!(coords, "{lon:.6},{lat:.6}").unwrap();
    }
    let mut url = template.replace("{coords}", &coords);
    if let Some(b) = bearing {
        write!(url, "&bearings={b},{range}").unwrap();
        for _ in 1..points.len() {
            url.push(';');
        }
    }
    url
}

// Numbers are the caller's exact JSON spellings. Encode a compact query
// with the same safe characters as urllib.parse.quote.
pub fn valhalla(base: &str, [a, b, c, d]: [&str; 4], heading: Option<u16>) -> String {
    let heading = heading
        .map(|x| format!(",\"heading\":{x}"))
        .unwrap_or_default();
    let query = format!(
        r#"{{"locations":[{{"lat":{a},"lon":{b}{heading}}},{{"lat":{c},"lon":{d}}}],"costing":"auto","costing_options":{{"auto":{{"use_highways":0}}}}}}"#
    );
    let mut url = String::with_capacity(base.len() + query.len() * 2);
    url.push_str(base);
    for byte in query.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' | b'/' => {
                url.push(byte as char)
            }
            _ => write!(url, "%{byte:02X}").unwrap(),
        }
    }
    url
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn outage_after_no_route_removes_note() {
        let mut calls = vec![];
        let result = plan(true, true, |p, h| {
            calls.push((p, h));
            match calls.len() {
                1 => Err((Failure::NoRoute, ())),
                2 => Err((Failure::Unavailable, ())),
                _ => Ok(42),
            }
        });
        assert_eq!(
            calls,
            [
                (Provider::Valhalla, true),
                (Provider::Valhalla, false),
                (Provider::Osrm, true)
            ]
        );
        assert_eq!(result, Ok((42, Avoided::Unknown)));
    }
    #[test]
    fn never_repeat_a_terminal_failure() {
        let mut n = 0;
        let r: Result<((), _), _> = plan(false, true, |_, _| {
            n += 1;
            Err((Failure::Fatal, 5))
        });
        assert_eq!(r, Err(5));
        assert_eq!(n, 1);
    }
    #[test]
    fn preserve_coordinate_order_and_bearing_slots() {
        assert_eq!(
            osrm("{coords}", &[(0., -0.), (1., 2.), (3., 4.)], Some(345), 60),
            "-0.000000,0.000000;2.000000,1.000000;4.000000,3.000000&bearings=345,60;;"
        );
        let url = valhalla("?", ["0", "2", "3", "4"], None);
        assert!(!url.contains("heading"));
        assert!(url.ends_with("%7D%7D%7D"));
    }
}
