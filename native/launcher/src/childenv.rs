//! Child process name rules. Fold only ASCII. Unicode case conversion
//! would let a different name (e.g. a ligature) become a launcher setting.
pub const WORKER_ONLY: &[&str] = &["BNGE_DEM_LEDGER_KEY"];

pub fn worker_only(key: &[u8]) -> bool {
    WORKER_ONLY
        .iter()
        .any(|n| key.eq_ignore_ascii_case(n.as_bytes()))
}

/// Preserve the position of the last occurrence of a name. Scan the
/// source backwards so building a Windows environment needs one pass
/// over the names instead of rescanning all earlier names on each put.
pub fn canonical<V>(items: Vec<(Vec<u8>, V)>) -> Vec<(Vec<u8>, V)> {
    let mut seen = std::collections::HashSet::with_capacity(items.len());
    let mut out = Vec::with_capacity(items.len());
    for (mut name, value) in items.into_iter().rev() {
        name.make_ascii_uppercase();
        if seen.insert(name.clone()) {
            out.push((name, value));
        }
    }
    out.reverse();
    out
}

/// Split each whitespace-delimited assignment only at its first '='.
/// Names are bytes so Unix surrogate-escaped names survive unchanged.
pub fn assignment(item: &[u8]) -> Option<(&[u8], &[u8])> {
    let sep = item.iter().position(|&b| b == b'=')?;
    (sep != 0).then(|| (&item[..sep], &item[sep + 1..]))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn last_insertion_wins_and_ligature_stays_distinct() {
        let got = canonical(vec![
            (b"Ab".to_vec(), 1),
            ("ﬀ".as_bytes().to_vec(), 2),
            (b"AB".to_vec(), 3),
            (b"ff".to_vec(), 4),
        ]);
        assert_eq!(
            got,
            vec![
                ("ﬀ".as_bytes().to_vec(), 2),
                (b"AB".to_vec(), 3),
                (b"FF".to_vec(), 4)
            ]
        );
    }
    #[test]
    fn values_can_include_equals_or_be_empty() {
        assert_eq!(assignment(b"key=a=b"), Some((&b"key"[..], &b"a=b"[..])));
        assert_eq!(assignment(b"key="), Some((&b"key"[..], &b""[..])));
        for bad in [b"=ignored".as_slice(), b"not-a-pair", b""] {
            assert_eq!(assignment(bad), None);
        }
    }
    #[test]
    fn never_inherit_worker_variables_as_aliases() {
        assert!(worker_only(b"BnGe_deM_ledger_key"));
        assert!(!worker_only(format!("{}_EXTRA", WORKER_ONLY[0]).as_bytes()));
    }
}
