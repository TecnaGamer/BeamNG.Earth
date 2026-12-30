//! Consent and fallback policy for an update at startup. The downloader
//! independently verifies that the offered release has not changed.
#[derive(Debug, PartialEq)]
pub enum Response {
    Yes,
    No,
    Unavailable,
}

pub fn enabled(disabled: bool, packaged: bool, restarted: bool) -> bool {
    !disabled && packaged && !restarted
}

pub fn console(input: &str) -> Response {
    match input {
        "" | "y" | "yes" | "t" | "tak" => Response::Yes,
        _ => Response::No,
    }
}

fn broken(stderr: &str) -> bool {
    if stderr.contains("error while loading shared libraries")
        || stderr.contains("symbol lookup error")
    {
        return true;
    }
    // A dynamic loader's "version `…' not found". Only the next single quote
    // can end the version, so this stays linear even on a long diagnostic.
    let mut parts = stderr.split('\'').peekable();
    while let Some(part) = parts.next() {
        if part.contains("version `")
            && parts
                .peek()
                .is_some_and(|next| next.starts_with(" not found"))
        {
            return true;
        }
    }
    false
}

/// Never interpret a loader failure as a refusal. KDialog can interpret tags
/// as rich text, hiding the offered versions, so restrict it to plain text.
pub fn desktop<E>(
    title: &str,
    text: &str,
    mut which: impl FnMut(&str) -> Result<bool, E>,
    mut run: impl FnMut(&[&str]) -> Result<Option<(i32, String)>, E>,
) -> Result<Option<bool>, E> {
    let commands: [&[&str]; 2] = [
        &[
            "zenity",
            "--question",
            "--no-markup",
            "--title",
            title,
            "--text",
            text,
            "--no-wrap",
        ],
        &["kdialog", "--title", title, "--yesno", text],
    ];
    for cmd in commands {
        if !which(cmd[0])? || (cmd[0] == "kdialog" && text.contains('<')) {
            continue;
        }
        if let Some((code, err)) = run(cmd)? {
            if (code == 0 || code == 1) && !broken(&err) {
                return Ok(Some(code == 0));
            }
        }
    }
    Ok(None)
}

/// Only a positive answer can supply the offered version to the download
/// callback. Missing disclosures and interrupted input never approve.
pub fn offer<V, T, E>(
    latest: V,
    confirm: impl FnOnce(&V) -> Result<Response, E>,
    keep: impl FnOnce() -> Result<(), E>,
    fetch: impl FnOnce(V) -> Result<Option<T>, E>,
) -> Result<Option<T>, E> {
    match confirm(&latest)? {
        Response::Yes => fetch(latest),
        Response::No => {
            keep()?;
            Ok(None)
        }
        Response::Unavailable => Ok(None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quiet_start() {
        assert!(!enabled(true, true, false));
        assert!(!enabled(false, false, false));
        assert!(!enabled(false, true, true));
        assert!(enabled(false, true, false));
    }

    #[test]
    fn failed_tool_falls_through_but_no_is_final() {
        let mut used = Vec::new();
        let got = desktop::<()>(
            "Title",
            "Update?",
            |_| Ok(true),
            |argv| {
                used.push(argv[0].to_owned());
                let stderr = if argv[0] == "zenity" {
                    "version `Qt_6' not found"
                } else {
                    ""
                };
                Ok(Some((1, stderr.into())))
            },
        );
        assert_eq!(got, Ok(Some(false)));
        assert_eq!(used, ["zenity", "kdialog"]);
        assert!(broken("symbol lookup error"));
        assert!(!broken("version `x' loaded: ' not found"));
    }

    #[test]
    fn markup_never_reaches_kdialog() {
        assert_eq!(
            desktop::<()>("Title", "<q>", |n| Ok(n == "kdialog"), |_| panic!()),
            Ok(None)
        );
    }

    #[test]
    fn offer_preserves_version_and_refusal() {
        for answer in ["", "y", "yes", "t", "tak"] {
            assert_eq!(
                offer::<_, _, ()>("2", |_| Ok(console(answer)), || panic!(), |v| Ok(Some(v))),
                Ok(Some("2"))
            );
        }
        assert_eq!(
            offer::<_, (), ()>(
                "2",
                |_| Ok(Response::Unavailable),
                || panic!(),
                |_| panic!()
            ),
            Ok(None)
        );
        assert_eq!(
            offer::<_, (), ()>("2", |_| Ok(console("no")), || Ok(()), |_| panic!()),
            Ok(None)
        );
    }
}
