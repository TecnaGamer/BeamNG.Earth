//! One local query per child. The launcher enforces a deadline even if a
//! provider hangs while connecting. Never log process arguments.
#[cfg(windows)]
mod wmi;

#[cfg(any(windows, test))]
fn report(rows: Vec<(u32, String)>) -> Vec<serde_json::Value> {
    rows.into_iter()
        // The launcher's CEF rule needs an exact "--type" marker. Avoid
        // forwarding unrelated command lines to the launcher.
        .filter(|(_, line)| line.contains("--type"))
        .map(|(pid, line)| serde_json::json!({"ProcessId": pid, "CommandLine": line}))
        .collect()
}

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    use std::process::ExitCode;
    let Ok(rows) = wmi::game_processes() else {
        return ExitCode::FAILURE;
    };
    // The parent discards all output on a failed exit or incomplete JSON.
    match serde_json::to_writer(std::io::stdout().lock(), &report(rows)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => ExitCode::FAILURE,
    }
}

#[cfg(not(windows))]
fn main() -> std::process::ExitCode {
    std::process::ExitCode::FAILURE
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserves_candidate_text_and_order() {
        let line = "\"C:\\Games\\雪\" --type=renderer\n".to_owned();
        let rows = report(vec![
            (11, line.clone()),
            (10, "game -gfx".into()),
            (9, "a--type=x".into()),
        ]);
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0]["ProcessId"], 11);
        assert_eq!(rows[0]["CommandLine"], line);
        assert_eq!(rows[1]["ProcessId"], 9);
        assert_eq!(rows[1]["CommandLine"], "a--type=x");
        assert!(report(vec![]).is_empty());
    }
}
