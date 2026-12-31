#![cfg(windows)]

#[test]
fn exact_pipe_reply_without_a_desktop() {
    let mut client = std::process::Command::new(env!("CARGO_BIN_EXE_earth-consent"));
    for key in ["TITLE", "TEXT", "SURE", "NO", "YES"] {
        client.env(format!("BNGE_ASK_{key}"), "test");
    }
    client
        .env("BNGE_ASK_SERVER", "4294967295")
        .env("BNGE_ASK_HOLD", "3")
        .env("BNGE_ASK_LIMIT", "75");
    let result = client.output().unwrap();
    assert!(result.status.success());
    assert_eq!(result.stdout, b"Timeout");
    let result = client.env_remove("BNGE_ASK_SURE").output().unwrap();
    assert!(!result.status.success());
    assert!(result.stdout.is_empty());
}
