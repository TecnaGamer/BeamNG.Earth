use super::*;

fn args(input: &[&str]) -> Vec<OsString> {
    input.iter().map(Into::into).collect()
}

#[test]
fn all_schema_kinds_reach_their_canonical_values() {
    let mut argv = Vec::new();
    for Flag(name, kind, _, _) in OPTIONS {
        argv.push(*name);
        argv.push(match kind {
            Kind::Text => "folder with spaces",
            Kind::Integer | Kind::Number | Kind::Cap | Kind::Memory => "2",
            Kind::Imagery => "off",
            Kind::TextureList => "16,32",
            Kind::Texture => "256",
            Kind::Radii => "150,400",
            Kind::OnOff => "off",
            Kind::OneOf(choices) => choices[0],
            Kind::IntChoices("cell_counts") => "64",
            Kind::IntChoices("block_sizes") => "1024",
            Kind::Choices("far_formats") => "cdae",
            Kind::Choices("near_visuals") => "mesh",
            Kind::Choices("deshadow_modes" | "colormatch_modes") => "off",
            Kind::Switch | Kind::Boolean | Kind::Verbose => continue,
            _ => panic!("new schema option needs a native test: {name}"),
        });
    }
    let values = parse(&args(&argv)).unwrap();
    assert_eq!(values.iter().count(), OPTIONS.len());
    assert_eq!(values.get("--imagery"), Some(&Value::Imagery(None)));
    assert_eq!(values.get("--near-radii"), Some(&Value::Radii(150., 400.)));
    assert_eq!(values.text("--telemetry"), Some("off"));
    assert_eq!(values.number("--max-ram-gb"), Some(2.));
    assert_eq!(
        values.path("--user-dir"),
        Some(Path::new("folder with spaces"))
    );
    assert_eq!(parse(&[]).unwrap().iter().count(), 0);
}

#[test]
fn exact_before_prefix_and_last_occurrence_wins() {
    let values = parse(&args(&[
        "--port=1",
        "--po",
        "１２_３",
        "--user=foo//../bar",
        "--tex=16,２５６",
        "--horizon",
        "--no-hor",
        "-vv",
        "--off",
    ]))
    .unwrap();
    assert_eq!(values.integer("--port"), Some(123));
    assert_eq!(
        values.path("--user-dir").unwrap().as_os_str(),
        "foo//../bar"
    );
    assert_eq!(values.get("--tex"), Some(&Value::Textures(vec![16, 256])));
    assert_eq!(values.boolean("--horizon"), Some(false));
    assert_eq!(values.boolean("--verbose"), Some(true));
    assert_eq!(values.boolean("--offline"), Some(true));
    assert_eq!(parse(&args(&["--he"])), Err(Error::Help));
    assert_eq!(
        parse(&args(&["--h"])),
        Err(Error::Invalid(
            "ambiguous option: --h could match --help, --hysteresis, --horizon".into()
        ))
    );
}

#[test]
fn refuse_invalid_options_before_later_overrides() {
    for (tokens, reason) in [
        (&["--port", "bad", "--port=42"][..], "invalid int value"),
        (&["--cache-cap=NaN"], "cache cap nan GB"),
        (&["--tex-near=24"], "power of two"),
        (&["--offline=true"], "ignored explicit argument"),
        (&["--weather=maybe"], "invalid choice"),
        (&["--unknown", "--offline"], "unrecognized arguments"),
        (&["--workers", "--verbose"], "expected one argument"),
        (&["--cache-dir=D:cache"], "after the drive letter"),
        (&["--near-radii=1,0"], "exact-level radius"),
        (&["--imagery=eox2023"], "invalid light_parse_chain"),
    ] {
        assert!(
            matches!(parse(&args(tokens)), Err(Error::Invalid(ref text)) if text.contains(reason)),
            "{tokens:?}"
        );
    }
}

#[test]
fn grid_sizes_change_choices_and_frozen_terrain() {
    let terrain = args(&["--near-visual=terrain", "--block=1024"]);
    assert!(parse(&terrain).is_err());
    assert!(parse_with_grid(&terrain, 2).is_ok());
    assert!(parse_with_grid(&args(&["--block=2048"]), 2).is_err());
    assert!(parse_with_grid(&args(&["--block=512"]), 2).is_ok());
    assert!(parse_with_grid(&[], 0).is_err());
    for token in ["--cells=64", "--horizon"] {
        assert!(parse(&args(&["--near-visual=terrain", token])).is_err());
    }
}

#[test]
fn converters_preserve_order_and_numeric_forms() {
    let parsed = parse(&args(&[
        "--imagery",
        " NAIP , eox2023,,usgs,naip ",
        "--tone",
        "-.75",
        "--far-radius=1_024.50",
    ]))
    .unwrap();
    assert_eq!(
        parsed.get("--imagery"),
        Some(&Value::Imagery(Some(vec![
            "naip".into(),
            "usgs".into(),
            "naip".into()
        ])))
    );
    assert_eq!(parsed.number("--tone"), Some(-0.75));
    assert_eq!(parsed.number("--far-radius"), Some(1024.5));
}

#[cfg(unix)]
#[test]
fn path_tokens_are_never_reencoded() {
    use std::os::unix::ffi::OsStrExt;
    let value = parse(&[OsStr::from_bytes(b"--user-dir=foo/\xff").into()]).unwrap();
    assert_eq!(
        value.path("--user-dir").unwrap().as_os_str().as_bytes(),
        b"foo/\xff"
    );
}
