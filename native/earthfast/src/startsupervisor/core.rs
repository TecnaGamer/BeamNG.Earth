//! Source supervisor policy. The same option parser, settings readers and
//! restart budget as the application are supplied by the host.
pub fn supported(help: &str, flag: &str) -> bool {
    // Keep the help probe's negative lookahead: a longer option or word
    // containing this flag doesn't advertise it.
    let Some(first) = flag.chars().next() else {
        return true;
    };
    let mut rest = help;
    while let Some(start) = rest.find(flag) {
        let found = &rest[start..];
        if found[flag.len()..]
            .chars()
            .next()
            .is_none_or(|c| !(c == '-' || c == '_' || c.is_alphanumeric()))
        {
            return true;
        }
        // Another candidate may overlap the rejected match.
        rest = &found[first.len_utf8()..];
    }
    false
}

pub fn options(help: &str, recommended: Vec<(String, String)>) -> (Vec<String>, Vec<String>) {
    let mut options = Vec::new();
    let mut skipped = Vec::new();
    for (flag, value) in recommended {
        if supported(help, &flag) {
            options.extend([flag, value]);
        } else {
            skipped.push(flag);
        }
    }
    (options, skipped)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn options_keep_order_and_reject_longer_names() {
        let flags = ["--sea", "--trees", "--sky"].map(|k| (k.to_owned(), "on".into()));
        let (out, skipped) = options("--trees-2 --sea=on --sky_ --skyβ", flags.into());
        assert_eq!(out, ["--sea", "on"]);
        assert_eq!(skipped, ["--trees", "--sky"]);
        assert!(supported("---", "--"));
    }
}
