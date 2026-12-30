//! Transfer limits apply to actual bytes read, including when the remote
//! release did not advertise a size. Never publish an oversized chunk.
pub const INSECURE: &str = "the download was redirected off https";
pub const TOO_LARGE: &str = "the file is too large";
pub const MISMATCH: &str = "the file did not match its checksum (deleted)";

pub fn check_redirect(url: &str) -> Result<(), &'static str> {
    if url.starts_with("https://") {
        Ok(())
    } else {
        Err(INSECURE)
    }
}

pub fn transfer<B: AsRef<[u8]>, E>(
    limit: usize,
    mut read: impl FnMut() -> Result<B, E>,
    mut write: impl FnMut(B, usize) -> Result<(), E>,
    too_large: impl Fn() -> E,
) -> Result<(), E> {
    let mut total = 0;
    loop {
        let chunk = read()?;
        let n = chunk.as_ref().len();
        if n == 0 {
            return Ok(());
        }
        if n > limit - total {
            return Err(too_large());
        }
        total += n;
        write(chunk, total)?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn require_https_after_redirect() {
        assert_eq!(check_redirect("https://assets/file"), Ok(()));
        for url in [
            "http://assets/file",
            "HTTPS://assets/file",
            "file:///tmp/x",
            "https:",
        ] {
            assert_eq!(check_redirect(url), Err(INSECURE));
        }
    }

    #[test]
    fn refuse_before_write() {
        for limit in 0..=6 {
            let mut source = ["abc", "de", ""].into_iter();
            let mut out = Vec::new();
            let result = transfer(
                limit,
                || Ok(source.next().unwrap()),
                |chunk, n| {
                    out.push((chunk, n));
                    Ok(())
                },
                || TOO_LARGE,
            );
            assert_eq!(result.is_ok(), limit >= 5);
            assert_eq!(
                out,
                &[("abc", 3), ("de", 5)][..usize::from(limit >= 3) + usize::from(limit >= 5)]
            );
        }
    }

    #[test]
    fn stop_on_error() {
        let mut reads = 0;
        assert_eq!(
            transfer(
                8,
                || {
                    reads += 1;
                    Ok("a")
                },
                |_, _| Err("cancel"),
                || TOO_LARGE
            ),
            Err("cancel")
        );
        assert_eq!(reads, 1);
        assert_eq!(
            transfer(8, || Err::<&str, _>("read"), |_, _| panic!(), || TOO_LARGE),
            Err("read")
        );
    }
}
