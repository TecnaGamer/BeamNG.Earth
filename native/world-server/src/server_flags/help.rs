//! Render help directly from the same table and choices used for parsing.
use super::{
    convert::{choices, int_choices},
    formatting::{self, paragraph, row, width},
    schema::{Flag, Kind, OPTIONS},
};

fn label(flag: &Flag, square: u32, usage: bool) -> String {
    let Flag(name, kind, _, _) = *flag;
    let metavar = match kind {
        Kind::Boolean => {
            return if usage {
                "--horizon | --no-horizon"
            } else {
                "--horizon, --no-horizon"
            }
            .to_owned()
        }
        Kind::Switch => return name.to_owned(),
        Kind::Verbose => return if usage { "-v" } else { "-v, --verbose" }.to_owned(),
        Kind::IntChoices(key) => {
            let [a, b] = int_choices(key, if square == 2 { 2 } else { 1 });
            format!("{{{a},{b}}}")
        }
        Kind::OneOf(_) | Kind::Choices(_) | Kind::OnOff => {
            format!("{{{}}}", choices(kind).join(","))
        }
        Kind::Cap | Kind::Memory => "GB".to_owned(),
        _ => name
            .trim_start_matches('-')
            .replace('-', "_")
            .to_ascii_uppercase(),
    };
    format!("{name} {metavar}")
}

pub fn usage(program: &str, columns: usize, square: u32) -> String {
    let flags = OPTIONS
        .iter()
        .map(|flag| format!("[{}]", label(flag, square, true)));
    formatting::usage(program, columns, flags, false)
}

pub fn help(program: &str, columns: usize, square: u32) -> String {
    let mut out = usage(program, columns, square);
    let max = width(columns);
    out.push('\n');
    paragraph(&mut out, "BeamNG.Earth companion server", 0, max);
    out.push_str("\noptions:\n");
    row(
        &mut out,
        "-h, --help",
        "show this help message and exit",
        max,
    );
    for flag in OPTIONS {
        let text = flag.3.replace("%%", "%").replace("{cap}", "20");
        row(&mut out, &label(flag, square, false), &text, max);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usage_shows_grid_and_option_forms() {
        let one = usage("earthd", 80, 1);
        let two = usage("earthd", 80, 2);
        assert!(one.starts_with(
            "usage: earthd [-h] [--port PORT] [--user-dir USER_DIR] [--cache-dir CACHE_DIR]\n"
        ));
        assert!(one.contains("[--block {1024,2048}]"));
        assert!(two.contains("[--block {512,1024}]"));
        assert!(one.contains("[--horizon | --no-horizon]"));
        assert!(one.ends_with("[--cache-cap GB] [-v]\n"));
    }

    #[test]
    fn all_flags_are_described_and_placeholders_resolved() {
        let text = help("earthd", 80, 1);
        for flag in OPTIONS {
            assert!(
                text.contains(&format!("\n  {}", label(flag, 1, false))),
                "{}",
                flag.0
            );
        }
        assert!(text.contains("60 % from 22 GB"));
        assert!(text.contains("else 20)"));
        assert!(!text.contains("{cap}"));
        assert!(text.ends_with("  -v, --verbose\n"));
    }

    #[test]
    fn paths_compounds_and_terminal_extremes() {
        assert!(help("earthd", 40, 1)
            .contains("<user-dir>/temp/beam\n                  ngEarth/<sessionId>/"));
        assert!(help("earthd", 55, 1).contains("line-of-\n                        sight horizon"));
        for columns in [0, 10, 20, 40, 80, 120, 200, usize::MAX] {
            let text = help("earthd", columns, 1);
            assert!(text.len() < 40_000);
            if columns >= 100 {
                assert!(text.lines().all(|line| line.len() <= columns - 2));
            }
        }
    }
}
