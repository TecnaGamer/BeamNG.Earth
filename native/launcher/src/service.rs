//! Server session for a host-supplied executable. The owner of the
//! installation supplies the server command, verified settings and stop
//! channel. No program path is taken from forwarded command-line tokens.
use crate::{
    entry::Options,
    generation::{self, Action},
    monitor,
    restart::Window,
    sequence::Session,
    shutdown,
};
use std::{
    ffi::OsString,
    fs::{File, OpenOptions},
    io::{self, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

// Match srvrestart.py's EXIT_CODE, MAX_RESTARTS and WINDOW_S.
const RESTART: i32 = 85;
const WINDOW: Window = Window {
    most: 5,
    seconds: 600.,
};

pub struct Config {
    /// Dedicated supervisor log in an existing directory.
    pub log: PathBuf,
    pub port: u16,
    pub startup_timeout: Duration,
    pub stop_timeout: Duration,
}

impl Config {
    pub fn new(log: PathBuf, port: u16) -> Self {
        Self {
            log,
            port,
            startup_timeout: Duration::from_secs(120),
            stop_timeout: Duration::from_secs(15),
        }
    }
}

pub struct Generation<'a> {
    pub options: &'a Options,
    pub first: bool,
    /// Server arguments with at most the first separator consumed.
    pub forwarded: &'a [OsString],
}

#[derive(Debug, PartialEq)]
pub enum Event<'a> {
    Spawned(u32),
    Phase(&'a str),
    Ready,
    Restarting,
}

/// Notification and stop callbacks should return promptly so the supervisor
/// can observe cancellation and enforce its deadlines.
pub trait Host {
    /// Build the entire command including the validated server arguments.
    /// Read saved settings afresh for each subsequent generation. Use
    /// Plan::into_command to publish a checked settings and restart view.
    fn prepare(&mut self, generation: Generation<'_>) -> io::Result<Command>;
    fn notify(&mut self, event: Event<'_>) -> io::Result<()>;
    /// The bounded log snapshot contains the validated listener line.
    /// A terminal host can relay the selected port without reopening the file.
    fn ready(&mut self, _tail: &[u8]) -> io::Result<()> {
        self.notify(Event::Ready)
    }
    fn cancelled(&self) -> bool;
    /// Only a game-aware host can opt in to supervising a direct session.
    fn direct_session(&self) -> bool {
        false
    }
    /// Check the game without waiting for it. An error still drains the server.
    fn game_finished(&mut self) -> io::Result<bool> {
        Ok(false)
    }
    /// Return true when a graceful request was sent. Only the supervisor
    /// waits on the child, including after a failed graceful request.
    fn request_stop(&mut self, child: &mut Child) -> io::Result<bool>;
}

#[derive(Debug)]
pub enum Outcome {
    Exited(ExitStatus),
    StartupFailed(String),
    RestartLimit,
    Cancelled,
}

/// Single owner. Unwinding an I/O error or a reporting callback cannot leave
/// a running server behind. A successful try_wait already reaped the child.
struct Owned(Option<Child>);
impl Owned {
    fn poll(&mut self) -> io::Result<Option<ExitStatus>> {
        let status = self.0.as_mut().expect("live child").try_wait()?;
        if status.is_some() {
            self.0 = None;
        }
        Ok(status)
    }

    fn stop(&mut self, host: &mut impl Host, timeout: Duration) -> io::Result<()> {
        if self.poll()?.is_some() {
            return Ok(());
        }
        if host
            .request_stop(self.0.as_mut().expect("live child"))
            .unwrap_or(false)
        {
            let start = Instant::now();
            let drained = shutdown::poll_until(
                || self.poll(),
                || {
                    if start.elapsed() >= timeout {
                        Err(io::ErrorKind::TimedOut.into())
                    } else {
                        Ok(())
                    }
                },
                || {
                    thread::sleep(
                        Duration::from_millis(50).min(timeout.saturating_sub(start.elapsed())),
                    );
                    Ok(())
                },
            );
            match drained {
                Ok(_) => return Ok(()),
                Err(e) if e.kind() == io::ErrorKind::TimedOut => (),
                Err(e) => return Err(e),
            }
        }
        self.force()
    }

    fn force(&mut self) -> io::Result<()> {
        if let Some(child) = self.0.as_mut() {
            if let Err(e) = child.kill() {
                // A normal exit can race the stop request.
                if child.try_wait()?.is_none() {
                    return Err(e);
                }
            } else {
                child.wait()?;
            }
            self.0 = None;
        }
        Ok(())
    }
}

impl Drop for Owned {
    fn drop(&mut self) {
        let _ = self.force();
    }
}

struct Tail {
    file: File,
    size: Option<u64>,
    bytes: Vec<u8>,
}

impl Tail {
    fn open(path: &Path) -> io::Result<(File, Self)> {
        let create = match path.symlink_metadata() {
            Ok(meta) if !meta.is_file() => {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "expected a regular log file",
                ));
            }
            Ok(meta) if meta.len() == 0 => false,
            Ok(_) => {
                monitor::rotate(path, 2)?;
                true
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => true,
            Err(err) => return Err(err),
        };
        let out = OpenOptions::new()
            .write(true)
            .create_new(create)
            .open(path)?;
        if out.metadata()?.len() != 0 {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "server log is in use",
            ));
        }
        // Independent file position. Reading a cloned stdout handle would
        // also seek the writer and could overwrite subsequent log records.
        Ok((
            out,
            Self {
                file: File::open(path)?,
                size: None,
                bytes: Vec::new(),
            },
        ))
    }
    fn refresh(&mut self) -> io::Result<bool> {
        let len = self.file.metadata()?.len();
        if self.size == Some(len) {
            return Ok(false);
        }
        // The preceding byte tells us whether the tail starts at a record
        // boundary. Never promote the suffix of a long line to a listener.
        let offset = len.saturating_sub(monitor::TAIL_BYTES as u64);
        let begin = offset.saturating_sub(1);
        self.file.seek(SeekFrom::Start(begin))?;
        self.bytes.clear();
        (&self.file)
            .take(len - begin)
            .read_to_end(&mut self.bytes)?;
        if offset != 0 {
            let skip = self
                .bytes
                .iter()
                .position(|&c| matches!(c, b'\r' | b'\n'))
                .map_or(self.bytes.len(), |i| i + 1);
            self.bytes.drain(..skip);
        }
        self.size = Some(len);
        Ok(true)
    }
}

fn launch(command: &mut Command, log: &Path, times: &[f64]) -> io::Result<(Owned, Tail)> {
    crate::server_env::publish(command, times);
    let (output, tail) = Tail::open(log)?;
    let child = command
        .stderr(Stdio::from(output.try_clone()?))
        .stdout(Stdio::from(output))
        .spawn()?;
    Ok((Owned(Some(child)), tail))
}

fn early_exit(tail: &mut Tail, status: ExitStatus) -> io::Result<Outcome> {
    tail.refresh()?;
    let code = status.code();
    #[cfg(unix)]
    let code = {
        use std::os::unix::process::ExitStatusExt;
        code.or_else(|| status.signal().map(|signal| -signal))
    };
    Ok(Outcome::StartupFailed(monitor::diagnostic(
        &tail.bytes,
        code.map(i64::from),
    )))
}

/// The listener marker must belong to the current live generation. Never
/// connect to the game protocol to check readiness.
fn observe(
    mut child: Owned,
    mut tail: Tail,
    cfg: &Config,
    host: &mut impl Host,
) -> io::Result<Outcome> {
    let start = Instant::now();
    let mut watch = monitor::Watch::new(0., cfg.startup_timeout.as_secs_f64(), i64::from(cfg.port));
    host.notify(Event::Spawned(child.0.as_ref().expect("new child").id()))?;
    // A cached native child can bind in a few milliseconds. Observe
    // that fast path promptly, then back off during slower preparation.
    let mut interval = Duration::from_millis(4);
    while watch.pending(start.elapsed().as_secs_f64()) {
        if host.cancelled() {
            child.stop(host, cfg.stop_timeout)?;
            return Ok(Outcome::Cancelled);
        }
        if let Some(status) = child.poll()? {
            return early_exit(&mut tail, status);
        }
        if tail.refresh()? && watch.inspect(&tail.bytes, |text| host.notify(Event::Phase(text)))? {
            if let Some(status) = child.poll()? {
                return early_exit(&mut tail, status);
            }
            if let Err(error) = host.ready(&tail.bytes) {
                child.stop(host, cfg.stop_timeout)?;
                return Err(error);
            }
            drop(tail);
            loop {
                let done = if host.cancelled() {
                    Ok(true)
                } else {
                    host.game_finished()
                };
                if !matches!(done, Ok(false)) {
                    child.stop(host, cfg.stop_timeout)?;
                    done?;
                    return Ok(Outcome::Cancelled);
                }
                if let Some(status) = child.poll()? {
                    return Ok(Outcome::Exited(status));
                }
                thread::sleep(Duration::from_millis(500));
            }
        }
        thread::sleep(interval.min(cfg.startup_timeout.saturating_sub(start.elapsed())));
        interval = (interval * 2).min(Duration::from_millis(250));
    }
    tail.refresh()?;
    child.stop(host, cfg.stop_timeout)?;
    Ok(Outcome::StartupFailed(monitor::diagnostic(
        &tail.bytes,
        None,
    )))
}

/// A direct session delegates game startup to the host after readiness.
/// An installation host must explicitly supply the executable and log path.
pub fn run(options: &Options, cfg: &Config, host: &mut impl Host) -> io::Result<Outcome> {
    if !options.no_game && !(options.launch == Some("direct") && host.direct_session()) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "server-only mode requires --no-game",
        ));
    }
    let session = Session::default();
    let mut times = Vec::new();
    let forwarded = options.forwarded();
    loop {
        if host.cancelled() {
            return Ok(Outcome::Cancelled);
        }
        let mut cmd = host.prepare(Generation {
            options,
            first: session.first_start(),
            forwarded,
        })?;
        if host.cancelled() {
            return Ok(Outcome::Cancelled);
        }
        let (child, tail) = launch(&mut cmd, &cfg.log, &times)?;
        drop(cmd);
        let result = observe(child, tail, cfg, host)?;
        let Outcome::Exited(status) = result else {
            return Ok(result);
        };
        match generation::action(
            host.cancelled(),
            || Ok::<_, io::Error>(status.code() == Some(RESTART)),
            || {
                let now = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map_err(io::Error::other)?
                    .as_secs_f64();
                times.retain(|&t| WINDOW.recent(now, t));
                if !WINDOW.allows(times.len()) {
                    return Ok(false);
                }
                times.push(now);
                Ok(true)
            },
        )? {
            Action::Stop => return Ok(result),
            Action::Refuse => return Ok(Outcome::RestartLimit),
            Action::Restart => host.notify(Event::Restarting)?,
        }
    }
}
