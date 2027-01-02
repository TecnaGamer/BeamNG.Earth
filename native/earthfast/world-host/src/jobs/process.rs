//! One worker process and its two pipes. Neither side of the channel can block the owner: a thread
//! writes the frames, another one reads them.
use super::{
    frame::{self, End},
    os, Message,
};
use serde_json::Value;
use std::{
    ffi::{OsStr, OsString},
    io::{self, BufReader, Write},
    path::Path,
    process::{Child, Command, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

/// The variable that names the worker program: a JSON list of texts, such as
/// ["/usr/bin/python3", "/src/launcher.py"]. Not BNGE_*: unknown names of that kind are part of the
/// terrain blocks' cache keys.
pub const PROGRAM: &str = "BNGEARTH_JOB_WORKER";

/// The worker's program from the text of PROGRAM, with the option that makes it a worker.
pub fn program(text: &str) -> Result<Vec<String>, String> {
    let mut words: Vec<String> = serde_json::from_str(text)
        .map_err(|e| format!("{PROGRAM} is not a JSON list of texts: {e}"))?;
    if words.iter().any(|w| w.is_empty() || w.contains('\0')) {
        return Err(format!("{PROGRAM} holds an empty text"));
    }
    match words.first().map(Path::new) {
        Some(first) if first.is_absolute() && first.is_file() => {}
        _ => {
            return Err(format!(
                "{PROGRAM} does not begin with an absolute path to a program"
            ))
        }
    }
    words.push("--job-worker".into());
    Ok(words)
}

/// Not for the worker: a secret of the Python server, what only native code reads (every unknown
/// BNGE_* name would change the cache keys), and what earthd.py drops at its start.
const KEPT_HERE: [&str; 18] = [
    "BNGE_DEM_LEDGER_KEY",
    "BNGE_PINNED_DEM",
    "BNGE_ROAD_RELEASE",
    "BNGE_SLOPE_ONLY",
    "BNGE_WORLDCOVER",
    "BNGE_LIVE_WEATHER",
    "BNGE_TERRAIN_REUSE",
    "BNGE_PICK_FILTER",
    "BNGE_PICK_START",
    "BNGE_PICK_TITLE",
    "BNE_CUSTOM",
    "BNGEARTH_ASK_CELLS",
    "BNGEARTH_ASK_ELEVATION",
    "BNGEARTH_ASK_TAGS",
    PROGRAM,
    "BNGE_DEC_NS",
    "BNGE_MT_START_BINDINGS",
    "BNGE_MT_START_LIST",
];

/// The worker's whole environment: this program's own, and the player's choices (such as
/// BNGE_MAX_RAM_GB and BNGE_NATIVE_THREADS) where nothing is set yet.
pub fn environment(
    own: impl IntoIterator<Item = (OsString, OsString)>,
    choices: &[(&str, String)],
) -> Vec<(OsString, OsString)> {
    let mut out: Vec<_> = own
        .into_iter()
        .filter(|(name, _)| !KEPT_HERE.iter().any(|k| name.eq_ignore_ascii_case(k)))
        .collect();
    for (name, value) in choices {
        let same = |n: &OsStr| n.eq_ignore_ascii_case(name);
        if !out.iter().any(|(n, v)| same(n) && !v.is_empty()) {
            out.retain(|(n, _)| !same(n));
            out.push((name.into(), value.into()));
        }
    }
    out
}

/// Put these in place of what the environment has.
pub fn replace(environment: &mut Vec<(OsString, OsString)>, values: &[(&str, String)]) {
    for (name, value) in values {
        environment.retain(|(n, _)| !n.eq_ignore_ascii_case(name));
        environment.push((name.into(), value.into()));
    }
}

pub(super) struct Process {
    child: Child,
    group: os::Group,
    to: Option<mpsc::Sender<Vec<u8>>>,
    from: mpsc::Receiver<Result<Message, End>>,
    /// The number of the last frame sent.
    pub n: u64,
    /// The process that does the work, once it has said hello.
    pub pid: u32,
}

/// A log that the worker can write to. The null device if this program has none.
fn log() -> Stdio {
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawHandle;
        if io::stderr().as_raw_handle().is_null() {
            return Stdio::null();
        }
    }
    Stdio::inherit()
}

impl Process {
    pub fn start(program: &[String], environment: &[(OsString, OsString)]) -> io::Result<Self> {
        let mut command = Command::new(&program[0]);
        command
            .args(&program[1..])
            .env_clear()
            .envs(environment.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(log());
        os::prepare(&mut command);
        let mut child = command.spawn()?;
        let group = os::Group::new(&child);
        let mut stdin = child.stdin.take().expect("piped");
        let mut stdout = BufReader::new(child.stdout.take().expect("piped"));
        let (to, frames) = mpsc::channel::<Vec<u8>>();
        // One answer at a time. A worker that talks without being asked fills this and waits.
        let (answers, from) = mpsc::sync_channel(1);
        // From here on dropping the process ends it.
        let process = Self {
            pid: child.id(),
            child,
            group,
            to: Some(to),
            from,
            n: 0,
        };
        thread::Builder::new()
            .name("bnge-job-write".into())
            .spawn(move || {
                // The end of this thread closes the worker's standard input.
                while let Ok(data) = frames.recv() {
                    if stdin.write_all(&data).and_then(|()| stdin.flush()).is_err() {
                        break;
                    }
                }
            })?;
        thread::Builder::new()
            .name("bnge-job-read".into())
            .spawn(move || loop {
                let got = frame::read(&mut stdout);
                let last = got.is_err();
                if answers.send(got).is_err() || last {
                    break;
                }
            })?;
        Ok(process)
    }

    /// A failed write shows as the end of the answers.
    pub fn send(&self, frame: Vec<u8>) {
        if let Some(to) = &self.to {
            let _ = to.send(frame);
        }
    }

    pub fn receive(&self, wait: Duration) -> Option<Result<Message, End>> {
        match self.from.recv_timeout(wait) {
            Ok(got) => Some(got),
            Err(mpsc::RecvTimeoutError::Timeout) => None,
            Err(mpsc::RecvTimeoutError::Disconnected) => Some(Err(End::Closed)),
        }
    }

    /// The process that sent the hello. It is this child, or on Windows the Python that the packaged
    /// program's loader has started.
    pub fn attach(&mut self, pid: u32) -> Result<(), String> {
        self.group.attach(&self.child, pid)?;
        self.pid = pid;
        Ok(())
    }

    fn wait(&mut self, limit: Duration) -> Option<String> {
        let start = Instant::now();
        loop {
            match self.child.try_wait() {
                Ok(Some(status)) if self.group.gone() => return Some(status.to_string()),
                Err(e) => return Some(format!("exit unknown: {e}")),
                _ if start.elapsed() >= limit => return None,
                _ => thread::sleep(Duration::from_millis(5)),
            }
        }
    }

    /// Ask the idle worker to leave, so that its exit handlers run. How it ended.
    pub fn leave(mut self, limit: Duration, gone: Duration) -> Result<String, String> {
        let bye = serde_json::json!({"n": self.n + 1, "kind": "bye"});
        self.send(frame::pack(&bye).expect("a short frame"));
        match self.wait(limit) {
            Some(status) => Ok(status),
            None => self.kill(gone),
        }
    }

    /// End the worker and wait until nothing of it is left that could still write a file.
    /// Err: it was not seen to end within the limit.
    pub fn kill(&mut self, limit: Duration) -> Result<String, String> {
        self.group.terminate();
        // An error here means that it has ended already.
        let _ = self.child.kill();
        self.to.take();
        self.wait(limit)
            .ok_or_else(|| format!("process {} did not end", self.pid))
    }

    /// The stream has ended: how did the process?
    pub fn ended(&mut self, limit: Duration) -> Result<String, String> {
        match self.wait(limit) {
            Some(status) => Ok(status),
            None => self.kill(limit),
        }
    }
}

impl Drop for Process {
    fn drop(&mut self) {
        if !matches!(self.child.try_wait(), Ok(Some(_))) || !self.group.gone() {
            let _ = self.kill(Duration::from_secs(5));
        }
    }
}

/// One line of the log for each event. Texts from the worker cannot move the terminal's cursor.
pub(super) fn say(text: &str) {
    let clean: String = text
        .chars()
        .filter(|c| !c.is_control() || matches!(c, '\n' | '\t'))
        .collect();
    // Not eprintln: it panics when the log cannot be written, on a full disk or into a closed pipe.
    let _ = writeln!(io::stderr(), "earthd: job worker: {clean}");
}

pub(super) fn whole(head: &Message, name: &str) -> Option<u64> {
    head.get(name).and_then(Value::as_u64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_host_tells_the_worker_to_ask_for_cells() {
        let own = [("BNGEARTH_ASK_CELLS".into(), "1".into())];
        assert_eq!(environment(own, &[]), []);
    }

    #[test]
    fn nor_for_elevation() {
        let own = [("BNGEARTH_ASK_ELEVATION".into(), "1".into())];
        assert_eq!(environment(own, &[]), []);
    }

    #[test]
    fn nor_for_road_tags() {
        let own = [("BNGEARTH_ASK_TAGS".into(), "2026".into())];
        assert_eq!(environment(own, &[]), []);
    }

    #[test]
    fn the_worker_gets_the_players_choices_and_none_of_the_hosts_own_names() {
        let pairs = |list: &[(&str, &str)]| -> Vec<(OsString, OsString)> {
            list.iter().map(|(k, v)| (k.into(), v.into())).collect()
        };
        let own = pairs(&[
            ("PATH", "/bin"),
            ("bnge_dem_ledger_key", "secret"),
            ("BNGE_PINNED_DEM", "x"),
            ("BNGEARTH_JOB_WORKER", "[]"),
            ("BNGE_DEC_NS", "x"),
            ("BNGE_PINNED_DEM_2", "stays"),
            ("BNGE_MAX_RAM_GB", "4"),
            ("BNGE_NATIVE_THREADS", ""),
        ]);
        let choices = [
            ("BNGE_MAX_RAM_GB", "8".into()),
            ("BNGE_NATIVE_THREADS", "2".into()),
        ];
        assert_eq!(
            environment(own, &choices),
            pairs(&[
                ("PATH", "/bin"),
                ("BNGE_PINNED_DEM_2", "stays"),
                ("BNGE_MAX_RAM_GB", "4"),
                ("BNGE_NATIVE_THREADS", "2"),
            ])
        );
    }

    #[test]
    fn the_program_is_a_list_that_begins_with_an_existing_file() {
        let exe = std::env::current_exe().unwrap();
        let exe = exe.to_str().unwrap();
        let text = |words: &[&str]| serde_json::to_string(words).unwrap();
        assert_eq!(
            program(&text(&[exe, "a b"])).unwrap(),
            [exe, "a b", "--job-worker"]
        );
        let folder = std::env::temp_dir();
        for bad in [
            "",
            "x",
            "{}",
            "[]",
            "[1]",
            "\"/bin/sh\"",
            &text(&["python3"]),
            &text(&[exe, ""]),
            &text(&[exe, "a\0"]),
            &text(&[folder.to_str().unwrap()]),
            &text(&[&format!("{exe}-missing")]),
        ] {
            assert!(program(bad).is_err(), "{bad}");
        }
    }
}
