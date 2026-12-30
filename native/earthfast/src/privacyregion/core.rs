//! Defaults for the consent prompt. All inputs are local. Nothing here
//! records consent, creates an identifier or contacts a remote service.
//! A zone and a country can disagree, especially on Windows. Use the more
//! restrictive group and keep no install ID when either identifies Russia.

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd)]
enum Group {
    All,
    PerfOff,
    Neutral,
}

use Group::*;

impl Group {
    fn name(self) -> &'static str {
        match self {
            All => "all",
            PerfOff => "perf_off",
            Neutral => "neutral",
        }
    }
}

fn russian_asia(city: &str) -> bool {
    matches!(
        city,
        "Anadyr"
            | "Barnaul"
            | "Chita"
            | "Irkutsk"
            | "Kamchatka"
            | "Khandyga"
            | "Krasnoyarsk"
            | "Magadan"
            | "Novokuznetsk"
            | "Novosibirsk"
            | "Omsk"
            | "Sakhalin"
            | "Srednekolymsk"
            | "Tomsk"
            | "Ust-Nera"
            | "Vladivostok"
            | "Yakutsk"
            | "Yekaterinburg"
    )
}

fn is_russia(name: &str, area: &str, city: &str) -> bool {
    (area == "Europe"
        && matches!(
            city,
            "Astrakhan" | "Kaliningrad" | "Kirov" | "Moscow" | "Samara" | "Saratov" | "Ulyanovsk" | "Volgograd"
        ))
        || (area == "Asia" && russian_asia(city))
        || name.starts_with("W-SU")
        || matches!(
            name,
            "Russian Standard Time"
                | "Kaliningrad Standard Time"
                | "Ekaterinburg Standard Time"
                | "Russia Time Zone 3"
                | "Russia Time Zone 10"
                | "Russia Time Zone 11"
        )
}

fn zone(name: &str, area: &str, city: &str) -> Group {
    // The English registry keys are independent of the Windows display language.
    if name.contains(' ') {
        return match name {
            "Altai Standard Time"
            | "Astrakhan Standard Time"
            | "Azores Standard Time"
            | "Belarus Standard Time"
            | "Central Europe Standard Time"
            | "Central European Standard Time"
            | "China Standard Time"
            | "E. Europe Standard Time"
            | "Ekaterinburg Standard Time"
            | "FLE Standard Time"
            | "GMT Standard Time"
            | "GTB Standard Time"
            | "Greenwich Standard Time"
            | "India Standard Time"
            | "Kaliningrad Standard Time"
            | "Magadan Standard Time"
            | "N. Central Asia Standard Time"
            | "North Asia East Standard Time"
            | "North Asia Standard Time"
            | "Omsk Standard Time"
            | "Romance Standard Time"
            | "Russia Time Zone 10"
            | "Russia Time Zone 11"
            | "Russia Time Zone 3"
            | "Russian Standard Time"
            | "Sakhalin Standard Time"
            | "Saratov Standard Time"
            | "Tomsk Standard Time"
            | "Transbaikal Standard Time"
            | "Vladivostok Standard Time"
            | "Volgograd Standard Time"
            | "W. Europe Standard Time"
            | "Yakutsk Standard Time" => Neutral,
            "Atlantic Standard Time"
            | "Bahia Standard Time"
            | "Canada Central Standard Time"
            | "Central Brazilian Standard Time"
            | "E. South America Standard Time"
            | "Korea Standard Time"
            | "Newfoundland Standard Time"
            | "SA Eastern Standard Time"
            | "Tocantins Standard Time"
            | "Turkey Standard Time" => PerfOff,
            _ => All,
        };
    }
    match name {
        "Europe/Belfast" | "Europe/Guernsey" | "Europe/Isle_of_Man" | "Europe/Istanbul" | "Europe/Jersey"
        | "Europe/London" | "Asia/Seoul" | "ROK" | "Asia/Istanbul" | "Turkey" | "GB" | "GB-Eire" => PerfOff,
        "Europe/Zurich" => All,
        "PRC" | "Asia/Hong_Kong" | "Asia/Macau" => Neutral,
        _ if name.starts_with("Canada/") || name.starts_with("Brazil/") => PerfOff,
        _ => match area {
            "Atlantic" if matches!(city, "Azores" | "Canary" | "Madeira" | "Reykjavik" | "Faroe" | "Faeroe") => {
                Neutral
            }
            "Asia"
                if russian_asia(city)
                    || matches!(
                        city,
                        "Chongqing"
                            | "Chungking"
                            | "Harbin"
                            | "Kashgar"
                            | "Shanghai"
                            | "Urumqi"
                            | "Kolkata"
                            | "Calcutta"
                            | "Nicosia"
                            | "Famagusta"
                    ) =>
            {
                Neutral
            }
            "America"
                if matches!(
                    city,
                    "Araguaina"
                        | "Bahia"
                        | "Belem"
                        | "Boa_Vista"
                        | "Campo_Grande"
                        | "Cuiaba"
                        | "Eirunepe"
                        | "Fortaleza"
                        | "Maceio"
                        | "Manaus"
                        | "Noronha"
                        | "Porto_Velho"
                        | "Recife"
                        | "Rio_Branco"
                        | "Santarem"
                        | "Sao_Paulo"
                        | "Atikokan"
                        | "Blanc-Sablon"
                        | "Cambridge_Bay"
                        | "Creston"
                        | "Dawson"
                        | "Dawson_Creek"
                        | "Edmonton"
                        | "Fort_Nelson"
                        | "Glace_Bay"
                        | "Goose_Bay"
                        | "Halifax"
                        | "Inuvik"
                        | "Iqaluit"
                        | "Moncton"
                        | "Montreal"
                        | "Nipigon"
                        | "Pangnirtung"
                        | "Rainy_River"
                        | "Rankin_Inlet"
                        | "Regina"
                        | "Resolute"
                        | "St_Johns"
                        | "Swift_Current"
                        | "Thunder_Bay"
                        | "Toronto"
                        | "Vancouver"
                        | "Whitehorse"
                        | "Winnipeg"
                        | "Yellowknife"
                ) =>
            {
                PerfOff
            }
            "America" | "US" | "Asia" | "Australia" | "Pacific" | "Africa" | "Indian" | "Atlantic"
            | "Antarctica" => All,
            // Includes Europe, UTC and every unrecognised zone.
            _ => Neutral,
        },
    }
}

// Keep the extra ASCII separators accepted by the previous str.strip().
fn strip(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

fn country(code: &str) -> (Group, bool) {
    let code = strip(code);
    if code.len() == 2 && code.is_ascii() {
        let b = code.as_bytes();
        let upper = [b[0].to_ascii_uppercase(), b[1].to_ascii_uppercase()];
        return country_upper(std::str::from_utf8(&upper).unwrap());
    }
    // Non-ASCII input is uncommon. Preserve case conversions such as dotless i.
    if code.chars().count() == 2 && code.chars().all(char::is_alphabetic) {
        return country_upper(&code.to_uppercase());
    }
    (All, false)
}

fn country_upper(code: &str) -> (Group, bool) {
    let group = match code {
        "AD" | "AL" | "AT" | "AX" | "BA" | "BE" | "BG" | "BY" | "CN" | "CY" | "CZ" | "DE" | "DK" | "EE" | "ES"
        | "FI" | "FO" | "FR" | "GI" | "GL" | "GR" | "HK" | "HR" | "HU" | "IE" | "IN" | "IS" | "IT" | "LI"
        | "LT" | "LU" | "LV" | "MC" | "MD" | "ME" | "MK" | "MO" | "MT" | "NL" | "NO" | "PL" | "PT" | "RO"
        | "RS" | "RU" | "SE" | "SI" | "SK" | "SM" | "UA" | "VA" | "XK" => Neutral,
        "BR" | "CA" | "GB" | "GG" | "IM" | "JE" | "KR" | "TR" => PerfOff,
        _ => All,
    };
    (group, code == "RU")
}

pub fn decide(name: &str, code: &str) -> (&'static str, bool) {
    let (area, city) = name.split_once('/').unwrap_or((name, ""));
    let (region, ru) = country(code);
    (
        zone(name, area, city).max(region).name(),
        ru || is_russia(name, area, city),
    )
}

fn override_zone(tz: &str) -> Option<&str> {
    let tz = tz.trim_start_matches(':');
    (tz.contains('/') && !tz.starts_with('/')).then_some(tz)
}

pub fn region() -> (&'static str, bool) {
    let tz = std::env::var("TZ").unwrap_or_default();
    let country = platform::country();
    match override_zone(&tz) {
        Some(name) => decide(name, &country),
        None => decide(&platform::zone(), &country),
    }
}

#[cfg(not(windows))]
mod platform {
    use std::{fs, path::Path};

    pub fn country() -> String {
        String::new()
    }

    pub fn zone() -> String {
        from_files(Path::new("/etc/localtime"), Path::new("/etc/timezone"))
    }

    pub(super) fn from_files(localtime: &Path, timezone: &Path) -> String {
        if let Ok(path) = fs::canonicalize(localtime).or_else(|_| fs::read_link(localtime)) {
            if let Some((_, name)) = path.to_string_lossy().split_once("zoneinfo/") {
                return name.to_owned();
            }
        }
        fs::read_to_string(timezone)
            .map(|s| super::strip(&s).to_owned())
            .unwrap_or_default()
    }
}

/// A Windows string up to its first NUL: a registry value can keep an older, longer one's rest behind it, and the
/// zone would then match no region ("W. Europe Standard Time\0me").
#[cfg(any(windows, test))]
fn until_nul(text: &[u16]) -> String {
    let end = text.iter().position(|&c| c == 0).unwrap_or(text.len());
    String::from_utf16_lossy(&text[..end])
}

#[cfg(windows)]
mod platform {
    use windows_sys::Win32::Globalization::{GetGeoInfoW, GetUserGeoID, GEOCLASS_NATION, GEO_ISO2};
    use windows_sys::Win32::System::Registry::{
        RegGetValueW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ,
    };

    fn registry(root: HKEY, key: &str, name: &str) -> String {
        let wide = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<_>>();
        let mut buf = [0u16; 256];
        let mut bytes = std::mem::size_of_val(&buf) as u32;
        // SAFETY: the keys are NUL-terminated UTF-16, the root is a predefined
        // handle, and bytes is the writable length of buf in bytes.
        let result = unsafe {
            RegGetValueW(
                root,
                wide(key).as_ptr(),
                wide(name).as_ptr(),
                RRF_RT_REG_SZ,
                std::ptr::null_mut(),
                buf.as_mut_ptr().cast(),
                &mut bytes,
            )
        };
        if result != 0 {
            return String::new();
        }
        super::until_nul(&buf[..bytes as usize / 2])
            .trim_matches(' ')
            .to_owned()
    }

    pub fn zone() -> String {
        registry(
            HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation",
            "TimeZoneKeyName",
        )
    }

    pub fn country() -> String {
        let name = registry(HKEY_CURRENT_USER, r"Control Panel\International\Geo", "Name");
        if !name.is_empty() {
            return name;
        }
        // Older installations store only the numeric Nation.
        let mut buf = [0u16; 8];
        // SAFETY: the API takes a character count, and both calls use documented
        // geographic constants. No borrowed buffer escapes the call.
        unsafe {
            let id = GetUserGeoID(GEOCLASS_NATION);
            if id > 0 && GetGeoInfoW(id, GEO_ISO2, buf.as_mut_ptr(), buf.len() as i32, 0) > 0 {
                return super::until_nul(&buf);
            }
        }
        String::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn country_can_only_tighten_defaults() {
        for z in ["America/New_York", "Asia/Seoul", "Europe/Berlin", "UTC", ""] {
            let group = decide(z, "").0;
            assert_eq!(decide(z, "US").0, group);
            assert_eq!(decide(z, " ca ").0, if group == "neutral" { group } else { "perf_off" });
            assert_eq!(decide(z, "DE"), ("neutral", false));
            assert_eq!(decide(z, " ru\n"), ("neutral", true));
        }
    }

    #[test]
    fn retention_is_independent_of_the_consent_prompt() {
        for z in [
            "W-SU",
            "Asia/Omsk",
            "Europe/Kirov",
            "Russian Standard Time",
            "Asia/Vladivostok",
        ] {
            assert_eq!(decide(z, "US"), ("neutral", true));
        }
        for z in [
            "W. Europe Standard Time",
            "Asia/Kolkata",
            "Europe/Berlin",
            "Etc/UTC",
            "unknown",
        ] {
            assert_eq!(decide(z, "US"), ("neutral", false));
        }
        assert_eq!(decide("Eastern Standard Time", "CA"), ("perf_off", false));
    }

    #[test]
    fn a_windows_string_ends_at_its_first_nul() {
        let wide = |s: &str| s.encode_utf16().collect::<Vec<_>>();
        let zone = until_nul(&wide("W. Europe Standard Time\0ard Time\0\0"));
        assert_eq!(zone, "W. Europe Standard Time");
        assert_eq!(decide(&zone, ""), ("neutral", false));
        assert_eq!(until_nul(&wide("DE")), "DE");
        assert_eq!(until_nul(&[0; 8]), "");
    }
    #[test]
    fn tz_override_uses_named_zones_only() {
        assert_eq!(override_zone("::Asia/Seoul"), Some("Asia/Seoul"));
        for key in ["", ":", "UTC", ":/etc/localtime", "GMT+8"] {
            assert_eq!(override_zone(key), None);
        }
    }

    #[cfg(unix)]
    #[test]
    fn zoneinfo_link_then_timezone_file_then_unknown() {
        let dir = std::env::temp_dir().join(format!("earth-region-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let local = dir.join("localtime");
        let timezone = dir.join("timezone");
        assert_eq!(platform::from_files(&local, &timezone), "");
        std::fs::write(&timezone, " Europe/London\n").unwrap();
        assert_eq!(platform::from_files(&local, &timezone), "Europe/London");
        std::os::unix::fs::symlink("zoneinfo/Asia/Omsk", &local).unwrap();
        assert_eq!(platform::from_files(&local, &timezone), "Asia/Omsk");
        std::fs::remove_file(local).unwrap();
        std::fs::remove_file(timezone).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }
}
