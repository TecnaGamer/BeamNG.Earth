use radio::key::{canonical, StationKey};

const KEYS: &[&str] = &[
    "fcc:25076",
    "fcc:KABC-FM",
    "fcc:W239AB-FM",
    "fcc:WJR-AM",
    "wd:Q7959306",
    "rb:9617a958-0601-11e8-ae97-52543be04c81",
    "ice:3f2a0000abcd1234",
    "nwr:KEC83",
    "rg:aB0_-9xy",
    "tunein:s12345",
    "iheart:2241",
    "stw:KQRSFMAAC",
];

#[test]
fn every_source_round_trips_byte_for_byte() {
    for &wire in KEYS {
        let key: StationKey = wire.parse().unwrap();
        assert_eq!(key.as_str(), wire);
        assert_eq!(key.to_string(), wire);
        assert_eq!(key.to_string().parse::<StationKey>().unwrap(), key);
    }
}

#[test]
fn reject_bad_ids_wrong_case_and_urls() {
    for wire in [
        "",
        "missing",
        "foo:123",
        "FCC:123",
        " fcc:123",
        "fcc:",
        "fcc:+23",
        "fcc:12.5",
        "fcc:KABC",
        "fcc:kabc-AM",
        "fcc:KABC-TV",
        "fcc:-FM",
        "fcc:W-X-FM",
        "wd:q4",
        "wd:Q",
        "wd:Q４",
        "wd:Q12b",
        "rb:9617A958-0601-11e8-ae97-52543be04c81",
        "rb:9617a958060111e8ae9752543be04c81",
        "rb:9617a958-0601-11e8-ae97-52543be04c8z",
        "ice:123456789abcdef",
        "ice:ZBCDEF0123456789",
        "ice:AbCdEf0123456789",
        "nwr:kec83",
        "nwr:83KEC",
        "rg:a/b",
        "tunein:123",
        "tunein:s1x",
        "iheart:-1",
        "stw:WTOP/FM",
        "stw:WTOP%2F",
        "http://x.com",
        "rg:https://x.com",
        "rg:a\n",
        "nwr:\u{202a}",
        "rg:",
        "stw:",
    ] {
        assert!(wire.parse::<StationKey>().is_err(), "{wire:?}");
    }
    let exact = format!("rg:{}", "a".repeat(61));
    assert!(exact.parse::<StationKey>().is_ok());
    assert!((exact + "a").parse::<StationKey>().is_err());
}

#[test]
fn numeric_ids_accept_only_canonical_decimal_spelling() {
    for prefix in ["fcc:", "wd:Q", "iheart:", "tunein:s"] {
        for id in ["0", "1", "101"] {
            assert!(format!("{prefix}{id}").parse::<StationKey>().is_ok());
        }
        for id in ["00", "01", "0101"] {
            assert!(format!("{prefix}{id}").parse::<StationKey>().is_err());
        }
    }
}

#[test]
fn canonical_precedence_and_lexical_ties_survive_reordering() {
    let order = [
        "fcc:10",
        "fcc:20",
        "fcc:KABC-FM",
        "wd:Q2",
        "rb:9617a958-0601-11e8-ae97-52543be04c81",
        "ice:0000000000000000",
        "nwr:KEC83",
        "rg:ab",
        "tunein:s10",
        "iheart:123",
        "stw:WTOPFM",
    ];
    let keys: Vec<StationKey> = order.iter().map(|s| s.parse().unwrap()).collect();
    for (i, expected) in keys.iter().enumerate() {
        assert_eq!(canonical(keys.iter().skip(i).rev()), Some(expected));
        assert_eq!(canonical(keys.iter().skip(i)), Some(expected));
    }
    assert!(canonical(std::iter::empty()).is_none());
}
