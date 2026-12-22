//! Exercise the source binary directly. No game, server, network or package
//! installation is needed to render help or reject invalid input.
use std::process::{Command, Output};

fn run(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_earth-launcher"))
        .env("COLUMNS", "80")
        .args(args)
        .output()
        .expect("run the native launcher")
}

#[test]
fn help_is_successful_and_goes_to_stdout() {
    let out = run(&["--help"]);
    assert!(out.status.success());
    assert_eq!(out.stderr, b"");
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.starts_with("usage: earth-launcher"));
    assert!(text.contains("--launch {auto,steam,direct}"));
    assert!(text.contains("after --: more options for the server"));
}

#[test]
fn bad_option_is_usage_error_and_goes_to_stderr() {
    let out = run(&["--gpu=invalid"]);
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(out.stdout, b"");
    let text = String::from_utf8(out.stderr).unwrap();
    assert!(text.starts_with("usage: earth-launcher"));
    assert!(text.ends_with(
        "argument --gpu: invalid choice: 'invalid' (choose from auto, discrete, off)\n"
    ));
}

fn reduced(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_earth-launcher"))
        .env("COLUMNS", "80")
        .env("BNGE_GROUND_SQUARE", "2")
        .env_remove("HOME")
        .env_remove("USERPROFILE")
        .env_remove("LOCALAPPDATA")
        .args(args)
        .output()
        .expect("run with a two-metre terrain grid")
}

#[test]
fn server_help_uses_current_grid_and_forwarded_help_uses_supervisor_grid() {
    for (args, square) in [(["--server", "--help"], 2), (["--", "--help"], 1)] {
        let out = reduced(&args);
        assert!(out.status.success());
        assert_eq!(out.stderr, b"");
        assert_eq!(
            out.stdout,
            earth_world::server_flags::help::help("earthd", 80, square).as_bytes()
        );
    }
}

#[test]
fn invalid_server_options_use_the_expected_stream_and_usage() {
    let out = reduced(&["--server", "--block=2048"]);
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(out.stdout, b"");
    let message = String::from_utf8(out.stderr).unwrap();
    assert!(message.starts_with("usage: earthd"));
    assert!(message.ends_with("argument --block: invalid choice: '2048' (choose from 512, 1024)\n"));

    let out = reduced(&["--no-game", "--", "--block=512"]);
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(out.stderr, b"");
    let message = String::from_utf8(out.stdout).unwrap();
    assert!(message.ends_with("argument --block: invalid choice: '512' (choose from 1024, 2048)\n"));
}

#[test]
fn planning_does_not_start_a_server() {
    for args in [
        &["--server", "--block", "512", "--offline"][..],
        #[cfg(not(feature = "bundled-mod"))]
        &["--no-game", "--", "--offline"],
        #[cfg(feature = "bundled-mod")]
        &["--no-game", "--", "--imagery", "off"],
    ] {
        let out = reduced(args);
        assert_eq!(out.status.code(), Some(1));
        assert_eq!(out.stdout, b"");
        assert!(String::from_utf8(out.stderr)
            .unwrap()
            .contains("this source build cannot run"));
    }
}

#[test]
fn imagery_diagnostics_preserve_converter_names() {
    let direct = reduced(&["--server", "--imagery=unknown"]);
    let forwarded = reduced(&["--", "--imagery=unknown"]);
    assert_eq!(direct.status.code(), Some(2));
    assert_eq!(forwarded.status.code(), Some(2));
    assert!(String::from_utf8(direct.stderr)
        .unwrap()
        .contains("invalid parse_chain value"));
    assert!(String::from_utf8(forwarded.stdout)
        .unwrap()
        .contains("invalid light_parse_chain value"));
}

#[test]
fn server_settings_are_read_once_and_explicit_cache_wins() {
    let home = std::env::temp_dir().join(format!("earth-launcher-home-{}", std::process::id()));
    std::fs::create_dir(&home).unwrap();
    let settings = earth_launcher::app_settings::data_dir(&home, None, cfg!(windows)).unwrap();
    std::fs::create_dir_all(&settings).unwrap();
    let file = settings.join("app.json");
    let raw = br#"{"cacheDir":"D:relative","unknown":3}"#;
    std::fs::write(&file, raw).unwrap();
    let call = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_earth-launcher"))
            .env("HOME", &home)
            .env("USERPROFILE", &home)
            .env_remove("LOCALAPPDATA")
            .args(args)
            .output()
            .unwrap()
    };
    let refused = call(&["--server", "--offline"]);
    assert_eq!(refused.status.code(), Some(2));
    assert!(String::from_utf8(refused.stderr)
        .unwrap()
        .contains("D:relative"));
    assert_eq!(
        call(&["--server", "--offline", "--cache-dir=override"])
            .status
            .code(),
        Some(1)
    );
    assert_eq!(call(&["--server", "--help"]).status.code(), Some(0));
    assert_eq!(std::fs::read(file).unwrap(), raw);
    std::fs::remove_dir_all(home).unwrap();
}
