//! European road details use a feature's middle coordinate to select a
//! supported territory. Border data can become available during a layer read.
use super::{
    levels::{Point, Ring},
    locations::places,
};

/// Sorted territory codes from europeinfra.KITS.
pub const COUNTRIES: &[&str] = &[
    "AD", "AL", "AM", "AT", "AX", "AZ", "BA", "BE", "BG", "BY", "CH", "CY", "CZ", "DE", "DK", "EE",
    "ES", "FI", "FO", "FR", "GB", "GE", "GG", "GI", "GR", "HR", "HU", "IE", "IM", "IS", "IT", "JE",
    "LI", "LT", "LU", "LV", "MC", "MD", "ME", "MK", "MT", "NL", "NO", "PL", "PT", "RO", "RS", "RU",
    "SE", "SI", "SK", "SM", "TR", "UA", "VA", "XK",
];

/// BNE_EU_ROAD_DETAILS defaults to off. The setting is case insensitive
/// and preserves surrounding whitespace.
pub fn enabled(setting: Option<&str>) -> bool {
    setting
        .is_some_and(|v| v == "1" || v.eq_ignore_ascii_case("on") || v.eq_ignore_ascii_case("true"))
}

/// The coarse test applies to raw longitudes, retaining both sides of the
/// dateline for eastern Russia. Call the provider afresh on every hit.
/// Missing data and unknown or overlapping territories yield Ok(None).
/// Errors opening the index or retrieving a code propagate to the caller.
pub fn country_for<'a>(
    [lon, lat]: Point,
    mut lookup: impl FnMut(Point) -> Result<Option<&'a str>, &'static str>,
) -> Result<Option<&'a str>, &'static str> {
    if !places::maybe_europe([lon, lat]) {
        return Ok(None);
    }
    Ok(lookup([lon, lat])?.filter(|code| COUNTRIES.binary_search(code).is_ok()))
}

/// Pass the entire contiguous span across all parts and rings. For an
/// even point count the second of the two central coordinates is used.
pub fn road_country<'a>(
    enabled: bool,
    masked: bool,
    points: Ring<'_>,
    lookup: impl FnMut(Point) -> Result<Option<&'a str>, &'static str>,
) -> Result<Option<&'a str>, &'static str> {
    if !enabled || !masked || points.is_empty() {
        return Ok(None);
    }
    country_for(points[points.len() / 2], lookup)
}

/// The provisional road spec asks for territory only on tertiary roads.
pub fn tertiary<'a>(
    enabled: bool,
    class: &str,
    points: Ring<'_>,
    lookup: impl FnMut(Point) -> Result<Option<&'a str>, &'static str>,
) -> Result<bool, &'static str> {
    Ok(road_country(enabled, class == "tertiary", points, lookup)?.is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flag_and_mask_avoid_border_reads() {
        assert!(!enabled(None) && !enabled(Some(" yes ")) && !enabled(Some("on ")));
        assert!(enabled(Some("TrUe")) && enabled(Some("ON")) && enabled(Some("1")));
        let point = [[10., 50.]];
        let unexpected = |_| panic!("unexpected border read");
        assert!(!tertiary(false, "tertiary", &point, unexpected).unwrap());
        assert!(!tertiary(true, "primary", &point, unexpected).unwrap());
        assert!(!tertiary(true, "tertiary", &[], unexpected).unwrap());
        for p in [[-50., 45.], [0., 24.99]] {
            assert_eq!(country_for(p, unexpected), Ok(None));
        }
    }

    #[test]
    fn raw_longitudes_and_upper_middle_coordinate() {
        let points = [[0., 0.], [-65., 50.], [-179., 65.], [2., 45.]];
        assert_eq!(
            road_country(true, true, &points, |p| {
                assert_eq!(p, [-179., 65.]);
                Ok(Some("RU"))
            }),
            Ok(Some("RU"))
        );
        for lon in [-168., -33., 179., 181.] {
            assert_eq!(country_for([lon, 25.], |_| Ok(Some("RU"))), Ok(Some("RU")));
        }
    }

    #[test]
    fn absent_provider_retried_and_index_errors_propagate() {
        assert!(COUNTRIES.windows(2).all(|w| w[0] < w[1]));
        let mut results = [Ok(None), Ok(Some("US")), Ok(Some("FR")), Err("index")].into_iter();
        let mut read = |_| results.next().unwrap();
        let p = [2., 48.];
        assert_eq!(country_for(p, &mut read), Ok(None));
        assert_eq!(country_for(p, &mut read), Ok(None));
        assert_eq!(country_for(p, &mut read), Ok(Some("FR")));
        assert_eq!(country_for(p, &mut read), Err("index"));
    }
}
