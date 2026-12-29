//! The addresses of the OSRM and Valhalla requests.
use std::fmt::Write;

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
