//! One generation uses the same settings in the launcher, asset preparation
//! and server. Never re-read or re-serialize an already checked snapshot.
#[derive(Debug, PartialEq)]
pub struct Snapshot<T> {
    pub settings: T,
    pub readable: bool,
    pub text: T,
}

pub fn snapshot<T, E>(
    settings: T,
    readable: bool,
    supplied: Option<T>,
    encode: impl FnOnce(&T) -> Result<Option<T>, E>,
    empty: impl FnOnce() -> (T, T),
) -> Result<Snapshot<T>, E> {
    let encoded = match supplied {
        Some(text) => Some(text),
        None => encode(&settings)?,
    };
    Ok(match encoded {
        Some(text) => Snapshot {
            settings,
            readable,
            text,
        },
        None => {
            let (settings, text) = empty();
            Snapshot {
                settings,
                readable: false,
                text,
            }
        }
    })
}

pub fn running(value: Option<bool>) -> Option<&'static str> {
    value.map(|active| if active { "1" } else { "0" })
}

pub fn cliffs_enabled(flag: &str) -> bool {
    matches!(flag, "1" | "on" | "true")
}

/// The offline override is for cliff preparation only. Publish the chosen
/// Overture release only to the server and after the temporary flag is gone.
pub fn prepare<E>(
    enabled: bool,
    cache: impl FnOnce() -> Result<(), E>,
    assets: impl FnOnce() -> Result<(), E>,
    remove_override: impl FnOnce() -> Result<(), E>,
    publish_release: impl FnOnce() -> Result<(), E>,
) -> Result<(), E> {
    if enabled {
        cache()?;
    }
    assets()?;
    remove_override()?;
    publish_release()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn prechecked_text_is_the_only_snapshot() {
        let chosen = snapshot::<_, ()>(
            "first",
            true,
            Some("exact bytes"),
            |_| panic!(),
            || panic!(),
        )
        .unwrap();
        assert_eq!(
            chosen,
            Snapshot {
                settings: "first",
                readable: true,
                text: "exact bytes"
            }
        );
    }
    #[test]
    fn unrepresentable_snapshot_resets_both_views() {
        let chosen =
            snapshot::<_, ()>("large", true, None, |_| Ok(None), || ("default", "{}")).unwrap();
        assert_eq!(
            chosen,
            Snapshot {
                settings: "default",
                readable: false,
                text: "{}"
            }
        );
    }
    #[test]
    fn absent_game_state_and_explicit_false_differ() {
        assert_eq!(running(None), None);
        assert_eq!(running(Some(false)), Some("0"));
        assert_eq!(running(Some(true)), Some("1"));
    }
    #[test]
    fn prep_order_and_early_error() {
        let seen = std::cell::RefCell::new(Vec::new());
        let add = |n| {
            seen.borrow_mut().push(n);
            Ok(())
        };
        prepare::<()>(
            cliffs_enabled("on"),
            || add(1),
            || add(2),
            || add(3),
            || add(4),
        )
        .unwrap();
        assert_eq!(*seen.borrow(), [1, 2, 3, 4]);
        assert_eq!(
            prepare(
                cliffs_enabled("off"),
                || panic!(),
                || Err("prep"),
                || panic!(),
                || panic!()
            ),
            Err("prep")
        );
    }
}
