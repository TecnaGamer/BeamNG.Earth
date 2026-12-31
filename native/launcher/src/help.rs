//! Render the existing launcher option table without an embedded interpreter.
use crate::cli::{self, Kind};

fn label(flag: &str, kind: &Kind) -> String {
    let metavar = match kind {
        Kind::Switch | Kind::Build(_) | Kind::Remainder => return flag.into(),
        Kind::BeamMpWait => "SECONDS",
        #[cfg(feature = "cached-world")]
        Kind::Repository => "OWNER/NAME",
        Kind::Path => "PATH",
        Kind::Launch => return format!("{flag} {{{}}}", cli::LAUNCH.join(",")),
        Kind::Text => "USER_DIR",
        Kind::Graphics => return format!("{flag} {{{}}}", cli::GRAPHICS.join(",")),
        Kind::Gpu => "MODE",
        Kind::Language => "LOCALE",
    };
    format!("{flag} {metavar}")
}

use earth_world::server_flags::formatting::{self, paragraph, row, width};

pub fn usage(program: &str, columns: usize) -> String {
    let options = cli::arguments()
        .filter(|(_, kind, _)| !matches!(kind, Kind::Remainder))
        .map(|(flag, kind, _)| format!("[{}]", label(flag, kind)));
    formatting::usage(program, columns, options, true)
}

pub fn help(program: &str, columns: usize) -> String {
    let max = width(columns);
    let mut out = usage(program, columns);
    out.push('\n');
    paragraph(&mut out, cli::DESCRIPTION, 0, max);
    out.push_str("\npositional arguments:\n");
    for (flag, kind, description) in cli::arguments() {
        if matches!(kind, Kind::Remainder) {
            row(&mut out, flag, description, max);
        }
    }
    out.push_str("\noptions:\n");
    row(
        &mut out,
        "-h, --help",
        "show this help message and exit",
        max,
    );
    for (flag, kind, description) in cli::arguments() {
        if !matches!(kind, Kind::Remainder) {
            row(&mut out, &label(flag, kind), description, max);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn all_declared_options_in_help() {
        let out = help("earth-launcher", 80);
        assert!(
            out.starts_with("usage: earth-launcher [-h] [--no-game] [--no-gcpatch] [--keep-mod]\n")
        );
        assert!(
            out.ends_with("  --language LOCALE     launcher language (default: system language)\n")
        );
        assert!(out.contains("--launch {auto,steam,direct}"));
        assert!(out.contains("--gfx {dx11,dx12,vk,}"));
        let normalized = out.split_whitespace().collect::<Vec<_>>().join(" ");
        for (key, _, description) in cli::ARGUMENTS {
            assert!(out.contains(key));
            assert!(normalized.contains(description), "{key}");
        }
    }

    #[test]
    fn wrap_cache_path_on_the_hyphen_when_it_fits() {
        let text = help("earth-launcher", 50);
        assert!(text.contains("back to .cache/beamng-\n                        earth in your home"));
    }

    #[test]
    fn terminal_sizes_are_bounded() {
        for columns in [0, 10, 40, 60, 80, 100, 120, 180, 512, usize::MAX] {
            let text = help("earth-launcher", columns);
            assert!(text.len() < 10_000);
            if columns >= 60 {
                assert!(text.lines().all(|l| l.len() <= columns - 2));
            }
        }
    }
}
