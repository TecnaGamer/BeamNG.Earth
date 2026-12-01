use std::process::Command;

#[test]
fn replay_cli_reports_empty_recording() {
    let root = tempfile::tempdir().unwrap();
    let destination = root.path().join("output");
    // Resolve relative to this test binary so the cross-built test can also
    // run with Windows path semantics under Wine.
    let test_exe = std::env::current_exe().unwrap();
    let binary = test_exe
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join(format!("wxrelay{}", std::env::consts::EXE_SUFFIX));
    let result = Command::new(binary)
        .arg("replay")
        .arg(root.path())
        .arg(&destination)
        .arg("--unsigned")
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("no reflectivity"));
    assert!(!destination.exists());
}
