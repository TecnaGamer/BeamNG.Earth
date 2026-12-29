//! Daily request budgets and the per-host part of the minute log.
//! Only integer counters and the stream of host events enter this layer.
use std::fmt::Write;

pub const DETAIL: [&str; 9] = [
    "s404",
    "s429",
    "s3xx",
    "s5xx",
    "errors",
    "retries",
    "deferred",
    "unavailable",
    "trips",
];

/// A corrupt negative reading must not overflow the subtraction.
pub fn remaining(limit: i64, used: i64) -> u64 {
    if used < limit {
        limit.abs_diff(used)
    } else {
        0
    }
}

pub fn minute(
    requests: &str,
    bytes: f64,
    today: &str,
    details: impl IntoIterator<Item = (&'static str, String)>,
) -> String {
    let mut line = format!(" {requests} req {:.1} MB", bytes / 1e6);
    let mut first = true;
    for (key, count) in details {
        line.push_str(if first { " (" } else { ", " });
        first = false;
        write!(line, "{key} {count}").unwrap();
    }
    if !first {
        line.push(')');
    }
    write!(line, ", today {today}").unwrap();
    line
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn budgets_clamp_at_zero() {
        assert_eq!(remaining(80_000, 79_999), 1);
        assert_eq!(remaining(80_000, 80_000), 0);
        assert_eq!(remaining(80_000, 90_000), 0);
        assert_eq!(remaining(i64::MAX, i64::MIN), u64::MAX);
    }

    #[test]
    fn megabytes_are_decimal_and_rounded_to_even() {
        assert_eq!(minute("0", 250_000., "5", []), " 0 req 0.2 MB, today 5");
        assert_eq!(
            minute(
                "2",
                750_000.,
                "7",
                [("s404", "1".into()), ("retries", "3".into())]
            ),
            " 2 req 0.8 MB (s404 1, retries 3), today 7"
        );
    }
}
