//! FCC fmq/amq list=4 pipe records, with leading pipe and DMS coordinates.
//! Keep licence status and AM hours so the builder can select operating facilities.
use super::*;

#[derive(Debug, Clone, PartialEq)]
pub struct Licence {
    pub call: String,
    pub facility_id: Option<u32>,
    pub frequency: Frequency,
    pub service: String,
    pub class: String,
    pub status: String,
    pub city: String,
    pub state: String,
    pub country: String,
    pub coordinates: Coordinates,
    /// Maximum reported horizontal/vertical ERP for FM, operating power for AM.
    pub power_kw: Option<f64>,
    pub haat_m: Option<f64>,
    pub hours: String,
}

fn quantity(raw: &str, units: &[(&str, f64)]) -> Option<f64> {
    let split = raw
        .find(|c: char| !(c.is_ascii_digit() || matches!(c, '-' | '+' | '.')))
        .unwrap_or(raw.len());
    let (number, unit) = raw.split_at(split);
    let n = number.parse::<f64>().ok()?;
    let factor = if unit.is_empty() {
        1.0
    } else {
        units
            .iter()
            .find(|(label, _)| unit.trim().eq_ignore_ascii_case(label))?
            .1
    };
    let value = n * factor;
    value.is_finite().then_some(value)
}

fn axis(fields: &[&str], negative: &str, positive: &str) -> Option<f64> {
    let [dir, d, m, s] = fields else {
        return None;
    };
    let deg = d.parse::<u16>().ok()?;
    let min = m.parse::<u8>().ok()?;
    let sec = s.parse::<f64>().ok()?;
    if min >= 60 || !(0.0..60.0).contains(&sec) {
        return None;
    }
    let value = f64::from(deg) + f64::from(min) / 60.0 + sec / 3600.0;
    if dir.eq_ignore_ascii_case(positive) {
        Some(value)
    } else if dir.eq_ignore_ascii_case(negative) {
        Some(-value)
    } else {
        None
    }
}

fn record(f: &[&str], band: Band) -> Option<Licence> {
    let get = |i: usize| f.get(i).copied().unwrap_or_default();
    let call = clean(get(1), NAME_CAP);
    if call.is_empty() || call == "-" {
        return None;
    }
    let (unit, service) = match band {
        Band::Fm => ("MHz", "FM"),
        Band::Am => ("kHz", "AM"),
    };
    let service_field = clean(get(3), NAME_CAP);
    if !(service_field == service
        || band == Band::Fm && matches!(service_field.as_str(), "FL" | "FS" | "FX" | "FB"))
    {
        return None;
    }
    let power = |i| quantity(get(i), &[("kW", 1.0), ("W", 0.001)]).filter(|&v| v >= 0.0);
    let height = |i| quantity(get(i), &[("m", 1.0)]);
    // In the FM layout the class follows the channel. In AM the
    // corresponding field carries the hours, followed by the class.
    let class = match band {
        Band::Fm
            if matches!(
                get(6),
                "A" | "B" | "B1" | "C" | "C0" | "C1" | "C2" | "C3" | "D" | "L1" | "L2"
            ) =>
        {
            get(6)
        }
        _ => get(7),
    };
    let facility_id = get(13)
        .parse::<u32>()
        .ok()
        .or_else(|| get(8).parse().ok())
        .filter(|&n| n > 0);
    Some(Licence {
        call,
        facility_id,
        frequency: Frequency::new(band, quantity(get(2), &[(unit, 1.0)])?)?,
        service: service_field,
        class: clean(class, NAME_CAP),
        status: clean(get(9), NAME_CAP),
        city: clean(get(10), NAME_CAP),
        state: clean(get(11), NAME_CAP),
        country: clean(get(12), NAME_CAP),
        coordinates: Coordinates::new(
            axis(f.get(19..23)?, "S", "N")?,
            axis(f.get(23..27)?, "W", "E")?,
        )?,
        power_kw: if band == Band::Fm {
            power(14).into_iter().chain(power(15)).reduce(f64::max)
        } else {
            power(14)
        },
        haat_m: if band == Band::Fm {
            height(16).into_iter().chain(height(17)).reduce(f64::max)
        } else {
            None
        },
        hours: if band == Band::Am {
            clean(get(6), NAME_CAP)
        } else {
            String::new()
        },
    })
}

pub fn parse(input: &[u8], band: Band) -> Result<Vec<Licence>> {
    let cap = match band {
        Band::Fm => 4 * MIB,
        Band::Am => 8 * MIB,
    };
    let mut rows = Vec::new();
    let mut records = 0;
    for line in bounded(input, cap)?.split(|&b| b == b'\n') {
        let line = bounded(line, MAX_FIELD_BYTES)?.trim_ascii();
        if line.is_empty() {
            continue;
        }
        // FCC also emits headings.
        if !line.starts_with(b"|") {
            continue;
        }
        records += 1;
        if records > MAX_ROWS {
            return Err(ParseError::Limit);
        }
        // Older FCC answers are Latin-1. Also accept UTF-8 repacks.
        let decoded;
        let line = match std::str::from_utf8(line) {
            Ok(s) => s,
            Err(_) => {
                decoded = line.iter().copied().map(char::from).collect::<String>();
                &decoded
            }
        };
        let fields: Vec<_> = line
            .split('|')
            .take(MAX_FIELDS + 1)
            .map(str::trim)
            .collect();
        if fields.len() > MAX_FIELDS || fields.iter().any(|s| s.len() > 2048) {
            return Err(ParseError::Limit);
        }
        if let Some(row) = record(&fields, band) {
            rows.push(row);
        }
    }
    if records == 0 && !input.trim_ascii().is_empty() {
        return Err(ParseError::Malformed);
    }
    Ok(rows)
}
