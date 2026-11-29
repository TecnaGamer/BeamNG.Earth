use radio::text::{clean, NAME_CAP, TITLE_CAP};

#[test]
fn strips_controls_bidi_and_other_format_characters() {
    for c in ('\u{0}'..='\u{1f}')
        .chain('\u{7f}'..='\u{9f}')
        .chain('\u{202a}'..='\u{202e}')
        .chain('\u{2066}'..='\u{2069}')
        .chain([
            '\u{ad}',
            '\u{61c}',
            '\u{200b}',
            '\u{200e}',
            '\u{2060}',
            '\u{feff}',
            '\u{e0001}',
            '\u{e007f}',
        ])
    {
        let want = if matches!(c, '\t' | '\r' | '\n' | '\u{85}') {
            "a b"
        } else {
            "ab"
        };
        assert_eq!(
            clean(format!("a{c}b"), NAME_CAP),
            want,
            "U+{:04X}",
            u32::from(c)
        );
    }
}

#[test]
fn trims_and_folds_line_breaks() {
    assert_eq!(
        clean(
            "\t  News\r\nFM\nLive\rWest\u{2028}One\u{2029}Two \u{3000}",
            NAME_CAP
        ),
        "News FM Live West One Two"
    );
    assert_eq!(clean("\u{3000} \u{202e}\n", TITLE_CAP), "");
    assert_eq!(clean("a b ", 2), "a");
}

#[test]
fn invalid_utf8_is_replaced_and_byte_limits_keep_scalars_whole() {
    assert_eq!(clean(b"a\xffb\xe2\x82", NAME_CAP), "a\u{fffd}b\u{fffd}");
    assert_eq!(clean("xé📻y", 6), "xé");
    assert_eq!(clean("xé📻y", 7), "xé📻");
    assert_eq!(clean("é", 1), "");
    assert_eq!(clean(b"a\xff", 2), "a");
    assert_eq!(clean("x", 0), "");
    assert_eq!(clean("é".repeat(40), NAME_CAP), "é".repeat(32));
    assert_eq!(clean("x".repeat(200), TITLE_CAP), "x".repeat(128));
    assert_eq!(clean("x".repeat(200), usize::MAX).len(), TITLE_CAP);
}

#[test]
fn nfc_composes_orders_and_honors_blocking_and_exclusions() {
    for (input, expected) in [
        ("Cafe\u{301}", "Café"),
        ("A\u{30a}\u{301}", "Ǻ"),
        ("\u{1e0a}\u{323}", "Ḍ\u{307}"),
        ("A\u{30b}\u{30a}", "A\u{30b}\u{30a}"),
        ("\u{1100}\u{1161}\u{11a8}", "각"),
        ("\u{344}", "\u{308}\u{301}"),
        ("\u{212b}", "Å"),
        ("\u{301}\u{323}", "\u{323}\u{301}"),
    ] {
        assert_eq!(clean(input, NAME_CAP), expected, "{input:?}");
    }
    assert_eq!(clean("e\u{301}", 1), "");
    let prefix = "a".repeat(63);
    assert_eq!(clean(format!("{prefix}e\u{301}"), NAME_CAP), prefix);
}

#[test]
fn ignored_text_does_not_consume_the_display_budget() {
    let input = format!("{}{}news", " ".repeat(10_000), "\u{200b}".repeat(10_000));
    assert_eq!(clean(input, NAME_CAP), "news");
}
