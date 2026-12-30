//! Program permissions are keyed by the complete, case-insensitive GitHub
//! repository name. A pasted URL and an approval key have different rules.

pub fn repo(s: &str) -> bool {
    let Some((owner, project)) = s.split_once('/') else {
        return false;
    };
    (1..=39).contains(&owner.len())
        && !owner.starts_with('-')
        && owner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        && (1..=100).contains(&project.len())
        && project
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.'))
        && !project.contains("..")
}

pub fn addon_key(s: &str) -> Option<String> {
    if !repo(s) {
        return None;
    }
    let mut key = format!("addon:{s}");
    key.make_ascii_lowercase();
    Some(key)
}

/// Only called for the player's explicit launcher option. A lookup by the
/// running game must never write a permission or resolve the data folder.
pub enum Grant<E> {
    Invalid,
    Saved,
    Failed(E),
}

pub fn allow_addon<E>(name: &str, save: impl FnOnce(&str) -> Result<(), E>) -> Grant<E> {
    let Some(key) = addon_key(name) else {
        return Grant::Invalid;
    };
    match save(&key) {
        Ok(()) => Grant::Saved,
        Err(error) => Grant::Failed(error),
    }
}

pub const REFUSED: &str = "Not allowed. To be asked again, close BeamNG.Earth and start it again.";
pub const ANSWERS: &[(&str, &str)] = &[
    ("no", REFUSED),
    ("limit", REFUSED),
    ("timeout", "No answer in the window outside the game. Press the button again to be asked once more."),
    ("busy", "Another question from BeamNG.Earth is already open outside the game. Answer that one first."),
    ("unsaved", "Your answer could not be saved (is the disk full?)."),
    ("removed", "Remove was pressed in the meantime: nothing was allowed or started."),
    ("none", concat!(
        "This needs your permission outside the game, and no window can be shown here. On a Steam Deck, start ",
        "BeamNG.Earth once in Desktop Mode and press the button there. Otherwise start it once with {option}.",
    )),
];

pub fn answer_template(answer: &str) -> &'static str {
    ANSWERS
        .iter()
        .find(|(key, _)| *key == answer)
        .map_or(REFUSED, |(_, text)| text)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn permission_is_for_one_literal_repo() {
        assert_eq!(
            addon_key("User-A/Some_Tool.GIT").as_deref(),
            Some("addon:user-a/some_tool.git")
        );
        assert!(repo(&format!("{}/{}", "a".repeat(39), "b".repeat(100))));
        assert!(!repo(&format!("{}/x", "a".repeat(40))));
        assert!(!repo(&format!("x/{}", "b".repeat(101))));
        for bad in [
            " x/y",
            "x/y\n",
            "x/y/z",
            "x/a..b",
            "-a/b",
            "x/é",
            "github.com/x/y",
        ] {
            assert!(matches!(
                allow_addon::<()>(bad, |_| panic!("invalid grant")),
                Grant::Invalid
            ));
        }
    }

    #[test]
    fn a_failed_save_is_never_a_yes() {
        let result = allow_addon("Owner/Tool", |key| {
            assert_eq!(key, "addon:owner/tool");
            Err("no space")
        });
        assert!(matches!(result, Grant::Failed("no space")));
        assert_eq!(answer_template("unexpected"), REFUSED);
        assert!(answer_template("none").contains("{option}"));
    }
}
