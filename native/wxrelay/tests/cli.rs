use std::fs;
use std::path::Path;
use std::process::{Command, Output};

fn wxrelay() -> Command {
    Command::new(env!("CARGO_BIN_EXE_wxrelay"))
}

fn replay(input: &Path, output: &Path) -> Command {
    let mut command = wxrelay();
    command.arg("replay").arg(input).arg(output);
    command
}

fn assert_failure(result: Output, error: &str) {
    assert!(!result.status.success());
    assert!(result.stdout.is_empty());
    let stderr = String::from_utf8(result.stderr).unwrap();
    assert!(stderr.contains(error), "{stderr}");
    assert!(!stderr.contains("temporary-test-seed"), "{stderr}");
}

#[test]
fn replay_cli_reports_empty_recording() {
    let root = tempfile::tempdir().unwrap();
    let destination = root.path().join("output");
    let result = replay(root.path(), &destination)
        .arg("--unsigned")
        .output()
        .unwrap();
    assert_failure(result, "no reflectivity");
    assert!(!destination.exists());
}

#[test]
fn replay_cli_requires_one_explicit_signing_mode() {
    let root = tempfile::tempdir().unwrap();
    let destination = root.path().join("output");
    for options in [
        &[][..],
        &["--unsigned", "--unsigned"],
        &["--seed-file"],
        &["--unsigned", "--seed-file", "temporary-test-seed"],
        &["--seed-file", "temporary-test-seed", "--unsigned"],
        &["--seed-file", "temporary-test-seed", "--seed-file", "other"],
    ] {
        let result = replay(root.path(), &destination)
            .args(options)
            .output()
            .unwrap();
        assert_failure(result, "requires exactly one of --unsigned or --seed-file");
    }
    assert!(!destination.exists());
}

#[test]
fn keygen_creates_seed_and_prints_only_public_key() {
    let root = tempfile::tempdir().unwrap();
    let seed = root.path().join("temporary-test-seed");
    let keygen = || wxrelay().arg("keygen").arg(&seed).output().unwrap();
    let result = keygen();
    assert!(result.status.success());
    assert!(result.stderr.is_empty());
    let stdout = String::from_utf8(result.stdout).unwrap();
    let newline = stdout.strip_suffix('\n').unwrap();
    // The Windows stdout implementation may emit CRLF.
    let hex = newline.strip_suffix('\r').unwrap_or(newline);
    assert_eq!(hex.len(), 64);
    assert!(hex
        .bytes()
        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)));
    let metadata = fs::metadata(&seed).unwrap();
    assert_eq!(metadata.len(), 32);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt as _;
        assert_eq!(metadata.permissions().mode() & 0o777, 0o600);
    }
    assert_failure(keygen(), "seed file already exists");
    let destination = root.path().join("output");
    let result = replay(root.path(), &destination)
        .arg("--seed-file")
        .arg(&seed)
        .output()
        .unwrap();
    assert_failure(result, "no reflectivity");
    assert!(!destination.exists());
}

#[test]
fn replay_cli_rejects_seed_with_wrong_length() {
    let root = tempfile::tempdir().unwrap();
    let seed = root.path().join("temporary-test-seed");
    let destination = root.path().join("output");
    for len in [31, 33] {
        fs::write(&seed, vec![0; len]).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt as _;
            fs::set_permissions(&seed, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let result = replay(root.path(), &destination)
            .arg("--seed-file")
            .arg(&seed)
            .output()
            .unwrap();
        assert_failure(result, "seed file must contain exactly 32 bytes");
    }
    assert!(!destination.exists());
}

#[cfg(unix)]
#[test]
fn replay_cli_rejects_exposed_seed_permissions() {
    use std::os::unix::fs::PermissionsExt as _;

    let root = tempfile::tempdir().unwrap();
    let seed = root.path().join("temporary-test-seed");
    fs::write(&seed, [0; 32]).unwrap();
    fs::set_permissions(&seed, fs::Permissions::from_mode(0o644)).unwrap();
    let destination = root.path().join("output");
    let result = replay(root.path(), &destination)
        .arg("--seed-file")
        .arg(&seed)
        .output()
        .unwrap();
    assert_failure(result, "must be owner-only");
    assert!(!destination.exists());
}
