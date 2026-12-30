//! Decisions over release metadata only. The caller owns all I/O.
pub fn approved(offer: &str, digest: &str) -> bool {
    offer == digest
}

pub fn secure(url: &str) -> bool {
    url.starts_with("https://")
}

pub fn fits(done: u64, chunk: u64, limit: u64) -> bool {
    done.checked_add(chunk).is_some_and(|end| end <= limit)
}

pub fn size_matches(expected: i128, actual: i128) -> bool {
    expected == 0 || expected == actual
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn offer_is_literal() {
        assert!(approved("abc", "abc"));
        assert!(!approved("", "abc"));
        assert!(!approved("ABC", "abc"));
    }

    #[test]
    fn require_https_after_redirect() {
        assert!(secure("https://assets/file"));
        for url in [
            "http://assets/file",
            "HTTPS://assets/file",
            "file:///tmp/x",
            "https:",
        ] {
            assert!(!secure(url));
        }
    }

    #[test]
    fn refuse_before_write() {
        assert!(fits(3, 2, 5));
        assert!(!fits(3, 3, 5));
        assert!(!fits(u64::MAX, 1, u64::MAX));
        assert!(size_matches(0, 5));
        assert!(size_matches(5, 5));
        assert!(!size_matches(4, 5));
    }
}
