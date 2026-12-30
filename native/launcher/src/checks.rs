//! Startup log and local-port policy. File, process and socket operations
//! stay with the host, including the lock used to reap the server.
use std::time::Duration;

/// Text-mode readlines hint. One complete long line can exceed the hint.
pub const LOG_HINT: usize = 64 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub enum Next {
    Read,
    Wait(Duration),
    Done,
}

/// Drain all available lines before polling the server. A live process
/// at EOF can append later, even in the middle of a traceback.
pub fn log_step<E>(
    has_lines: bool,
    emit: impl FnOnce() -> Result<(), E>,
    exited: impl FnOnce() -> Result<bool, E>,
) -> Result<Next, E> {
    if has_lines {
        emit()?;
        Ok(Next::Read)
    } else if exited()? {
        Ok(Next::Done)
    } else {
        Ok(Next::Wait(Duration::from_millis(500)))
    }
}

/// A negative Windows TCP-table result is authoritative. Only a missing
/// table result needs the potentially slower loopback connection.
pub fn port_busy<E>(
    table: Option<bool>,
    probe: impl FnOnce(&'static str, u8) -> Result<(), E>,
    io_error: impl FnOnce(&E) -> bool,
) -> Result<bool, E> {
    if let Some(busy) = table {
        return Ok(busy);
    }
    match probe("127.0.0.1", 1) {
        Ok(()) => Ok(true),
        Err(e) if io_error(&e) => Ok(false),
        Err(e) => Err(e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn emit_before_poll_then_wait_at_eof() {
        assert_eq!(log_step::<()>(true, || Ok(()), || panic!()), Ok(Next::Read));
        assert_eq!(
            log_step::<()>(false, || panic!(), || Ok(false)),
            Ok(Next::Wait(Duration::from_millis(500)))
        );
        assert_eq!(
            log_step::<()>(false, || panic!(), || Ok(true)),
            Ok(Next::Done)
        );
    }

    #[test]
    fn propagate_log_errors_to_host() {
        assert_eq!(log_step(true, || Err(1), || panic!()), Err(1));
        assert_eq!(log_step(false, || panic!(), || Err(2)), Err(2));
    }

    #[test]
    fn windows_definitive_results_skip_loopback() {
        for busy in [true, false] {
            assert_eq!(
                port_busy::<()>(Some(busy), |_, _| panic!(), |_| panic!()),
                Ok(busy)
            );
        }
    }

    #[test]
    fn unknown_table_falls_back_to_one_local_probe() {
        assert_eq!(
            port_busy::<()>(
                None,
                |addr, timeout| {
                    assert_eq!((addr, timeout), ("127.0.0.1", 1));
                    Ok(())
                },
                |_| panic!()
            ),
            Ok(true)
        );
        assert_eq!(port_busy(None, |_, _| Err(1), |e| *e == 1), Ok(false));
        assert_eq!(port_busy(None, |_, _| Err(2), |e| *e == 1), Err(2));
    }
}
