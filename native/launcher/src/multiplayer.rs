//! BeamMP supervisor policy. The official launcher is an external program.
pub fn valid_wait(value: f64) -> bool {
    value > 0. && value <= 600.
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Choice {
    Existing,
    Never,
    Install,
    Skip,
}

pub fn choice(folded: &str) -> Choice {
    match folded {
        "h" | "have" | "have it" | "have it already" => Choice::Existing,
        "d" | "don't" | "dont" | "never" => Choice::Never,
        // Only explicit words and the advertised Y shortcut. In particular,
        // "s" can mean "skip" even in a locale that accepts "sim" or "sí".
        "y" | "yes" | "ja" | "sí" | "si" | "oui" | "はい" | "예" | "tak" | "sim" | "да" | "так"
        | "ano" | "是" => Choice::Install,
        _ => Choice::Skip,
    }
}

pub fn disclosure<E>(
    entries: &[(String, String); 3],
    mut english: impl FnMut(&str, &str) -> Result<Option<String>, E>,
    mut translated: impl FnMut(&str) -> Result<Option<String>, E>,
) -> Result<Option<(String, String)>, E> {
    let mut verified = Vec::with_capacity(3);
    for (key, expected) in entries {
        verified.push(english(key, expected)?.unwrap_or_default());
    }
    if verified.iter().any(String::is_empty) {
        return Ok(None);
    }
    let mut local = Vec::with_capacity(3);
    for ((key, _), fallback) in entries.iter().zip(&verified) {
        local.push(
            translated(key)?
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| fallback.clone()),
        );
    }
    let lines = |texts: &[String]| format!("{}\n{}", texts[0].trim(), texts[1].trim());
    let mut notice = lines(&local);
    if local[..2] != verified[..2] {
        notice.push('\n');
        notice.push_str(&lines(&verified));
    }
    Ok(Some((notice, local.remove(2))))
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Skip {
    Disabled,
    Proton,
    Running,
    Outside,
    Off,
}

/// Keep checks lazy: never look up settings or launchers for a disabled start.
pub fn eligible<D, E>(
    disabled: bool,
    windows: bool,
    proton: bool,
    wine: impl FnOnce() -> Result<bool, E>,
    running: impl FnOnce() -> Result<bool, E>,
    profile: impl FnOnce() -> Result<(D, bool), E>,
    enabled: impl FnOnce(&D) -> Result<bool, E>,
) -> Result<Result<D, Skip>, E> {
    if disabled {
        return Ok(Err(Skip::Disabled));
    }
    if wine()? || (!windows && proton) {
        return Ok(Err(Skip::Proton));
    }
    if running()? {
        return Ok(Err(Skip::Running));
    }
    let (data, outside) = profile()?;
    if !windows && outside {
        return Ok(Err(Skip::Outside));
    }
    if !enabled(&data)? {
        return Ok(Err(Skip::Off));
    }
    Ok(Ok(data))
}

/// The caller has just started the child. Stop it exactly once on timeout
/// or any failure (including interruption or a watcher that cannot start).
pub fn ready<E>(
    wait: impl FnOnce() -> Result<bool, E>,
    announce_and_watch: impl FnOnce() -> Result<(), E>,
    stop: impl FnOnce() -> Result<(), E>,
) -> Result<bool, E> {
    let result = wait().and_then(|ok| {
        if ok {
            announce_and_watch()?;
        }
        Ok(ok)
    });
    if !matches!(result, Ok(true)) {
        stop()?;
    }
    result
}

/// Read the log only while the child is alive. One warning at most.
pub fn incompatible<E>(
    mut sleep: impl FnMut(u32) -> Result<(), E>,
    mut exited: impl FnMut() -> Result<bool, E>,
    mut outdated: impl FnMut() -> Result<bool, E>,
) -> Result<bool, E> {
    for _ in 0..60 {
        sleep(5)?;
        if exited()? {
            break;
        }
        if outdated()? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_explicit_acceptance() {
        for s in ["", "s", "ye", "sí?", "no", "yes please"] {
            assert_eq!(choice(s), Choice::Skip);
        }
        for s in ["sí", "y", "sim", "是", "oui", "так", "ano"] {
            assert_eq!(choice(s), Choice::Install);
        }
        for v in [0., -0.01, 600.01, f64::NAN, f64::INFINITY] {
            assert!(!valid_wait(v));
        }
        assert!(valid_wait(600.));
    }
    #[test]
    fn requires_verified_english_and_keeps_both_notices() {
        let lines = [
            ("a".into(), "notice".into()),
            ("b".into(), "ask".into()),
            ("c".into(), "choices ".into()),
        ];
        assert_eq!(
            disclosure::<()>(&lines, |_, _| Ok(None), |_| panic!()),
            Ok(None)
        );
        assert_eq!(
            disclosure::<()>(
                &lines,
                |_, s| Ok(Some(s.into())),
                |k| Ok((k == "a").then(|| "local".into()))
            ),
            Ok(Some(("local\nask\nnotice\nask".into(), "choices ".into())))
        );
    }
    #[test]
    fn already_running_never_touches_profile() {
        assert_eq!(
            eligible::<(), ()>(
                false,
                true,
                false,
                || Ok(false),
                || Ok(true),
                || panic!(),
                |_| panic!()
            ),
            Ok(Err(Skip::Running))
        );
    }
    #[test]
    fn owned_child_cleanup() {
        for (wait, watch, result) in [
            (Ok(false), Ok(()), Ok(false)),
            (Err(1), Ok(()), Err(1)),
            (Ok(true), Err(2), Err(2)),
            (Ok(true), Ok(()), Ok(true)),
        ] {
            let mut count = 0;
            assert_eq!(
                ready(
                    || wait,
                    || {
                        assert_eq!(wait, Ok(true));
                        watch
                    },
                    || {
                        count += 1;
                        Ok(())
                    }
                ),
                result
            );
            assert_eq!(count, usize::from(result != Ok(true)));
        }
    }
    #[test]
    fn watcher_is_bounded() {
        let mut seconds = 0;
        assert_eq!(
            incompatible::<()>(
                |n| {
                    seconds += n;
                    Ok(())
                },
                || Ok(false),
                || Ok(false)
            ),
            Ok(false)
        );
        assert_eq!(seconds, 300);
        assert_eq!(
            incompatible::<()>(|_| Ok(()), || Ok(true), || panic!()),
            Ok(false)
        );
    }
}
