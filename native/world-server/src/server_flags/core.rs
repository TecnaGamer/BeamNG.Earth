//! CLI validation shared by the launcher, Python source runner and earthd.
pub fn texture(px: u32) -> bool {
    (16..=2048).contains(&px) && px.is_power_of_two()
}

pub fn radii(exact: f64, next: f64) -> bool {
    0. <= exact && exact <= next
}

pub fn cache_cap(gb: f64, maximum: f64) -> bool {
    (0.0..=maximum).contains(&gb)
}

pub fn prefetch_km(metres: f64) -> f64 {
    metres / 1000.
}

/// Keep source order and duplicates. Unknown names are reported together.
/// A chain consisting only of retired sources is invalid, not an opt-out.
pub fn imagery<T: Clone, E>(
    items: impl IntoIterator<Item = Result<T, E>>,
    skip: impl Fn(&T) -> Result<bool, E>,
    known: impl Fn(&T) -> Result<bool, E>,
) -> Result<Result<Vec<T>, Vec<T>>, E> {
    let mut chain = Vec::new();
    for item in items {
        let item = item?;
        if !skip(&item)? {
            chain.push(item);
        }
    }
    let mut unknown = Vec::new();
    for name in &chain {
        if !known(name)? {
            unknown.push(name.clone());
        }
    }
    if chain.is_empty() || !unknown.is_empty() {
        return Ok(Err(unknown));
    }
    Ok(Ok(chain))
}

/// Delay the environment reads: a disabled or offline server must never
/// consult the project-wide setting, even with a malformed environment.
pub fn uploads<E>(
    enabled: bool,
    offline: impl FnOnce() -> Result<bool, E>,
    ci: impl FnOnce() -> Result<bool, E>,
    consent: impl FnOnce() -> Result<String, E>,
) -> Result<bool, E> {
    Ok(enabled
        && !offline()?
        && !ci()?
        && !matches!(consent()?.as_str(), "off" | "0" | "false" | "no"))
}

pub fn layout<E>(
    mesh: bool,
    invalid_cells: impl FnOnce() -> Result<bool, E>,
    invalid_block: impl FnOnce() -> Result<Option<String>, E>,
    horizon: impl FnOnce() -> Result<bool, E>,
) -> Result<Option<String>, E> {
    if mesh {
        return Ok(None);
    }
    if invalid_cells()? {
        return Ok(Some(
            "--cells 64 needs --near-visual mesh (terrain mode is frozen at the v1.3.1 layout)"
                .into(),
        ));
    }
    if let Some(block) = invalid_block()? {
        return Ok(Some(format!(
            "--block {block} needs --near-visual mesh (terrain mode is frozen at its layout)"
        )));
    }
    if horizon()? {
        return Ok(Some(
            "--horizon needs --near-visual mesh (terrain mode is frozen at the v1.3.1 layout)"
                .into(),
        ));
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn boundaries() {
        for px in 0..=4096 {
            assert_eq!(
                texture(px),
                matches!(px, 16 | 32 | 64 | 128 | 256 | 512 | 1024 | 2048)
            );
        }
        assert!(radii(0., f64::INFINITY));
        assert!(!radii(f64::NAN, 0.));
        assert!(cache_cap(0., 1e6));
        assert!(!cache_cap(f64::INFINITY, 1e6));
        assert_eq!(prefetch_km(3000.), 3.);
    }
    #[test]
    fn precedence() {
        assert!(!uploads::<()>(true, || Ok(true), || panic!(), || panic!()).unwrap());
        assert!(!uploads::<()>(true, || Ok(false), || Ok(false), || Ok("false".into())).unwrap());
        let msg = layout::<()>(false, || Ok(true), || panic!(), || panic!())
            .unwrap()
            .unwrap();
        assert!(msg.starts_with("--cells"));
        assert_eq!(
            layout::<()>(true, || panic!(), || panic!(), || panic!()).unwrap(),
            None
        );
    }
    #[test]
    fn chains() {
        let parse = |tokens: Vec<&'static str>| {
            imagery::<_, ()>(
                tokens.into_iter().map(Ok),
                |s| Ok(*s == "retired"),
                |s| Ok(*s == "one"),
            )
            .unwrap()
        };
        assert_eq!(parse(vec!["one", "retired", "one"]), Ok(vec!["one", "one"]));
        assert_eq!(parse(vec!["retired"]), Err(vec![]));
        assert_eq!(
            parse(vec!["bad", "one", "other"]),
            Err(vec!["bad", "other"])
        );
    }
}
