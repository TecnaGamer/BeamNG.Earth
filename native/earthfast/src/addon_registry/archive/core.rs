//! Admission and live-reload inventory for BeamNG mod archives.
//! Both scans consume central-directory order, including duplicate names.
use std::{borrow::Cow, collections::HashSet};

const CODE_LIMIT: usize = 6000;
const ROOTS: &[&str] = &[
    "lua/",
    "ui/",
    "scripts/",
    "vehicles/",
    "levels/",
    "art/",
    "gameplay/",
    "settings/",
    "mods_data/",
    "campaigns/",
    "core/",
    "flowEditor/",
    "locales/",
];

const UNSAFE: &str = "the downloaded zip has unsafe file names (deleted)";

fn normalized(name: &str) -> Cow<'_, str> {
    if name.contains('\\') {
        Cow::Owned(name.replace('\\', "/"))
    } else {
        Cow::Borrowed(name)
    }
}

fn parent(name: &str) -> bool {
    name.split('/').any(|s| s == "..")
}

#[derive(Default)]
pub struct Layout {
    seen: bool,
    root: bool,
    unsafe_name: bool,
}
impl Layout {
    pub fn add(&mut self, name: &str) {
        self.seen = true;
        let path = normalized(name);
        self.unsafe_name |= path.starts_with('/') || path.contains(':') || parent(&path);
        if !self.root {
            self.root = ROOTS.iter().any(|r| path.starts_with(r));
        }
    }
    pub fn reason(&self) -> &'static str {
        if !self.seen {
            "the downloaded zip is empty (deleted)"
        } else if self.unsafe_name {
            UNSAFE
        } else if !self.root {
            "the downloaded zip is not laid out as a BeamNG mod (deleted)"
        } else {
            ""
        }
    }
}

// Used only if the installed game directory cannot be consulted.
fn stock(top: &str) -> bool {
    matches!(
        top,
        "core"
            | "ui"
            | "gameplay"
            | "career"
            | "editor"
            | "util"
            | "freeroam"
            | "scenario"
            | "campaign"
            | "flowgraph"
            | "render"
            | "trackbuilder"
            | "spawn"
            | "test"
            | "tech"
            | "physicsBenchmark"
            | "dynamicDecals"
            | "map"
            | "mp"
            | "simTimeAuthority"
            | "ge_utils"
            | "extensions"
            | "commands"
            | "settings"
            | "screenshot"
            | "photoMode"
            | "quickrace"
            | "bigMap"
            | "missions"
            | "hints"
            | "levels"
            | "multiplayer"
    )
}

#[derive(Default)]
pub struct Code {
    pub modules: Vec<String>,
    pub extensions: Vec<String>,
    pub overrides: usize,
    pub ui: bool,
    pub vehicle: bool,
}

/// "a/b" of the GE Lua file lua/ge/extensions/a/b.lua, None for any other entry.
fn extension(path: &str) -> Option<&str> {
    let rel = path
        .strip_prefix("lua/ge/extensions/")?
        .strip_suffix(".lua")?;
    (!parent(path)).then_some(rel)
}

/// The entry's name with forward slashes when it is a GE Lua file.
pub fn code_path(raw: &str) -> Option<String> {
    let path = normalized(raw);
    extension(&path)?;
    Some(path.into_owned())
}

impl Code {
    /// `game` holds the code_path names the game has itself. Without it the
    /// game's own top folders decide.
    pub fn add(&mut self, raw: &str, game: Option<&HashSet<String>>) {
        let path = normalized(raw);
        self.ui |= path.starts_with("ui/");
        self.vehicle |= path.starts_with("lua/vehicle/") || path.starts_with("vehicles/");
        let Some(rel) = extension(&path) else {
            return;
        };
        let own = match game {
            Some(files) => files.contains(&*path),
            None => stock(rel.split('/').next().unwrap_or_default()),
        };
        // Overrides and later UI / vehicle entries still matter after the list fills.
        if own {
            self.overrides += 1;
        } else if self.modules.len() < CODE_LIMIT
            && !rel
                .as_bytes()
                .get(..b"beamngearth".len())
                .is_some_and(|prefix| prefix.eq_ignore_ascii_case(b"beamngearth"))
        {
            self.modules.push(rel.into());
            self.extensions.push(rel.replace('/', "_"));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unsafe_beats_a_game_root() {
        let mut l = Layout::default();
        assert!(l.reason().contains("empty"));
        l.add("archive/lua/a");
        assert!(l.reason().contains("laid out"));
        l.add(r"ui\index.html");
        assert_eq!(l.reason(), "");
        l.add(r"scripts\..\file");
        assert_eq!(l.reason(), UNSAFE);
    }
    #[test]
    fn late_flags_and_overrides_survive_truncation() {
        let mut c = Code::default();
        for _ in 0..CODE_LIMIT + 1 {
            c.add(r"lua\ge\extensions\a\b.lua", None);
        }
        for name in [
            "lua/ge/extensions/core/a.lua",
            "ui/index.html",
            "vehicles/a",
        ] {
            c.add(name, None);
        }
        assert!(c.vehicle && c.ui);
        assert_eq!(
            (c.modules.len(), c.extensions.len(), c.overrides),
            (CODE_LIMIT, CODE_LIMIT, 1)
        );
        assert_eq!(c.modules[0], "a/b");
        assert_eq!(c.extensions[0], "a_b");
    }
    #[test]
    fn game_files_precede_reserved_prefix_filter() {
        let names = [
            "lua/ge/extensions/BeamNGEarth_api.lua",
            "lua/ge/extensions/BeamNGEarth_mod.lua",
            r"lua\ge\extensions\core\local.lua",
            "lua/ge/extensions/x/../file.lua",
            "lua/ge/extensions/readme.txt",
        ];
        let files: Vec<_> = names.iter().filter_map(|n| code_path(n)).collect();
        assert_eq!(
            files,
            [names[0], names[1], "lua/ge/extensions/core/local.lua"]
        );
        // The game's folder decides alone when it is known, for "core" too.
        let game = HashSet::from([names[0].to_owned(), names[3].to_owned()]);
        let mut c = Code::default();
        for name in names {
            c.add(name, Some(&game));
        }
        assert_eq!(c.modules, ["core/local"]);
        assert_eq!(c.overrides, 1);
    }
}
