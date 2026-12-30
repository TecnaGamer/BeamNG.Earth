//! A child process built into this integration test only. It never opens a
//! network connection and neither the fixture nor its controls are in main.
use earth_launcher::{
    command::Plan,
    entry::{self, Options, Request},
    player,
    server_env::{self, Inputs},
    service::{self, Config, Event, Generation, Host, Outcome},
};
use std::{
    env, fs,
    io::{self, Read, Write},
    path::PathBuf,
    process::{self, Child, Command, Stdio},
    sync::atomic::{AtomicUsize, Ordering},
    thread,
    time::{Duration, Instant},
};

#[test]
#[ignore = "invoked by the test supervisor as a separate process"]
fn fixture_child() {
    let Ok(mode) = env::var("FIXTURE_MODE") else {
        return;
    };
    assert_eq!(env::var("BNGEARTH_RESTARTABLE").unwrap(), "1");
    let start: serde_json::Value =
        serde_json::from_str(&env::var("BNGEARTH_START_SETTINGS").unwrap()).unwrap();
    let settings: serde_json::Value =
        serde_json::from_str(&env::var("BNGEARTH_SETTINGS_SNAPSHOT").unwrap()).unwrap();
    let cliff: serde_json::Value =
        serde_json::from_str(&env::var("BNGEARTH_CLIFF_CHOICES").unwrap()).unwrap();
    assert_eq!(start["values"]["cliffDetail"], cliff["cliffDetail"]);
    assert_eq!(start["values"]["expWinter"], settings["expWinter"]);
    assert_eq!(start["values"]["expLeafCycle"], settings["expWinter"]);
    assert_eq!(settings["expWinter"], env::var_os("BNE_WINTER").is_some());
    assert_eq!(env::var("BNGE_CACHE_DIR").unwrap(), "test-cache");
    assert_eq!(env::var("BNGE_OVERTURE_RELEASE").unwrap(), "fixture");
    assert!(env::var_os("BNGEARTH_PREP_OFFLINE").is_none());
    assert_eq!(
        env::var("BNGEARTH_PARENT").unwrap(),
        env::var("FIXTURE_PARENT").unwrap()
    );
    let history = env::var("BNGEARTH_RESTART_TIMES").unwrap();
    for stamp in history.split(',').filter(|s| !s.is_empty()) {
        assert_eq!(stamp.split_once('.').unwrap().1.len(), 3);
    }
    let count = history.split(',').filter(|s| !s.is_empty()).count();
    assert_eq!(count.to_string(), env::var("FIXTURE_GENERATION").unwrap());
    let mut vars = server_env::environment(env::vars_os());
    let plan = earth_world::startup::Settings::read(std::path::Path::new(""), None, |_| None)
        .resolve(&["--offline".into()])
        .unwrap();
    let performance = player::prepare(&plan, &mut vars);
    let memory = performance
        .memory
        .as_ref()
        .unwrap()
        .resolve(Some(32.), Default::default())
        .unwrap();
    assert!(!memory.small_machine);
    assert_eq!(memory.tier, if count == 0 { "small" } else { "desktop" });
    assert_eq!(memory.limit_mb, if count == 0 { 6144. } else { 8192. });
    let view = performance.view.unwrap();
    assert!(view.supervised);
    assert!(view.fixed.is_empty());
    assert_eq!(view.values["expWinter"], settings["expWinter"]);
    assert_eq!(view.values["cliffDetail"], cliff["cliffDetail"]);
    assert_eq!(view.values["serverCores"], settings["serverCores"]);
    assert_eq!(
        performance.choices.cores,
        Some(if count == 0 { 2 } else { 4 })
    );
    assert_eq!(
        vars[std::ffi::OsStr::new("BNGE_MAX_RAM_GB")],
        if count == 0 { "6" } else { "8" }
    );
    assert_eq!(settings["expWinter"], count % 2 == 0);
    assert_eq!(
        cliff["cliffDetail"],
        if count == 0 { "low" } else { "high" }
    );
    println!("\n2026-01-01 INFO earthd: startup: loading generation {count}");
    if mode == "fail" {
        println!("2026-01-01 ERROR earthd: missing data");
        io::stdout().flush().unwrap();
        process::exit(3);
    }
    let port = if mode == "wrong" { 47614 } else { 47613 };
    if matches!(mode.as_str(), "partial" | "boundary") {
        let prefix = if mode == "partial" { "x" } else { "\n" };
        let mut record =
            format!("{prefix}earthd listening on 127.0.0.1:{port} fixture\n").into_bytes();
        record.resize(earth_launcher::monitor::TAIL_BYTES + 1, b'x');
        io::stdout().write_all(&record).unwrap();
    } else {
        println!("earthd listening on 127.0.0.1:{port} fixture");
    }
    io::stdout().flush().unwrap();
    if mode == "cancel" {
        let mut b = [0; 1];
        assert_eq!(io::stdin().read(&mut b).unwrap(), 0);
        fs::write("drained", "ok").unwrap();
        return;
    }
    let start = Instant::now();
    let done = PathBuf::from(format!("release-{count}"));
    while !done.exists() {
        assert!(
            start.elapsed() < Duration::from_secs(15),
            "supervisor did not signal the fixture"
        );
        thread::sleep(Duration::from_millis(10));
    }
    match mode.as_str() {
        "restart" => process::exit(85),
        "crash" => process::exit(7),
        _ => (),
    }
}

struct Fixture {
    dir: PathBuf,
    modes: Vec<&'static str>,
    launched: Vec<u32>,
    ready: usize,
    stops: usize,
    phases: Vec<String>,
    cancel: bool,
}
impl Fixture {
    fn new(modes: &[&'static str]) -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let dir = env::temp_dir().join(format!(
            "earth-launcher-test-{}-{}",
            process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        Self {
            dir,
            modes: modes.to_vec(),
            launched: vec![],
            ready: 0,
            stops: 0,
            phases: vec![],
            cancel: false,
        }
    }
    fn config(&self) -> Config {
        let mut config = Config::new(self.dir.join("server.log"), 47613);
        config.startup_timeout = Duration::from_secs(8);
        config.stop_timeout = Duration::from_secs(1);
        config
    }
    fn run(&mut self) -> io::Result<Outcome> {
        service::run(&manual(), &self.config(), self)
    }
    fn assert_reaped(&self) {
        #[cfg(target_os = "linux")]
        for pid in &self.launched {
            assert!(
                !PathBuf::from(format!("/proc/{pid}")).exists(),
                "child {pid} still present"
            );
        }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir);
    }
}
impl Host for Fixture {
    fn prepare(&mut self, generation: Generation<'_>) -> io::Result<Command> {
        let n = self.launched.len();
        assert_eq!(generation.first, n == 0);
        assert!(generation.options.no_game);
        assert_eq!(generation.forwarded, ["--offline", "--", "two words"]);
        let mut cmd = Command::new(env::current_exe()?);
        cmd.args(["--ignored", "--exact", "fixture_child", "--nocapture"])
            .current_dir(&self.dir)
            .stdin(Stdio::piped());
        let plan = Plan {
            command: cmd,
            profile: self.dir.clone(),
            port: 47613,
            parsed: earth_world::server_flags::parse(&["--offline".into()]).unwrap(),
        };
        let dir = self.dir.join("settings");
        fs::create_dir_all(&dir)?;
        let data = serde_json::json!({
            "version": 5,
            "serverCores": if n == 0 { "2" } else { "4" },
            "maxRamGb": if n == 0 { "6" } else { "8" },
            "expWinter": n.is_multiple_of(2),
            "cliffDetail": if n == 0 { "low" } else { "high" },
        });
        fs::write(dir.join("beamngEarth.json"), data.to_string())?;
        let snapshot = plan.snapshot();
        let mut cmd = plan.into_command(
            [(
                "BNGE_SERVER_ENV".into(),
                "BNGEARTH_PARENT=stale BNGEARTH_RESTART_TIMES=stale BNE_CLIFFS=1".into(),
            )],
            Inputs {
                settings: snapshot.settings(),
                overture_release: Some("fixture"),
                ..Default::default()
            },
            |_| Ok("test-cache".into()),
            |env| {
                assert_eq!(env[std::ffi::OsStr::new("BNGEARTH_PREP_OFFLINE")], "1");
                assert!(!env.contains_key(std::ffi::OsStr::new("BNGE_OVERTURE_RELEASE")));
                Ok(())
            },
        )?;
        cmd.env("FIXTURE_PARENT", process::id().to_string())
            .env("FIXTURE_GENERATION", n.to_string())
            .env("FIXTURE_MODE", self.modes[n]);
        Ok(cmd)
    }
    fn notify(&mut self, event: Event<'_>) -> io::Result<()> {
        match event {
            Event::Spawned(pid) => self.launched.push(pid),
            Event::Phase(phase) => self.phases.push(phase.into()),
            Event::Ready => {
                let n = self.ready;
                self.ready += 1;
                match self.modes[n] {
                    "cancel" | "ignore" => self.cancel = true,
                    "report_error" => return Err(io::Error::other("report failed")),
                    _ => fs::write(self.dir.join(format!("release-{n}")), b"ok")?,
                }
            }
            Event::Restarting => assert_eq!(self.ready, self.launched.len()),
        }
        Ok(())
    }
    fn cancelled(&self) -> bool {
        self.cancel
    }
    fn request_stop(&mut self, child: &mut Child) -> io::Result<bool> {
        self.stops += 1;
        drop(child.stdin.take());
        Ok(true)
    }
}
fn manual() -> Box<Options> {
    let Request::Session(opts) =
        entry::parse(["--no-game", "--", "--offline", "--", "two words"].map(Into::into)).unwrap()
    else {
        panic!("not a session")
    };
    opts
}

#[test]
fn requested_restart_replaces_one_child_and_rotates_the_log() {
    let mut fixture = Fixture::new(&["restart", "normal"]);
    assert!(matches!(fixture.run().unwrap(),Outcome::Exited(code) if code.success()));
    assert_eq!(
        fixture.phases,
        ["loading generation 0", "loading generation 1"]
    );
    assert_eq!(fixture.ready, 2);
    assert_eq!(fixture.stops, 0);
    assert!(fs::read_to_string(fixture.dir.join("server.log.1"))
        .unwrap()
        .contains("generation 0"));
    fixture.assert_reaped();
}

#[test]
fn five_restarts_per_window_then_refusal() {
    let mut fixture = Fixture::new(&["restart"; 6]);
    assert!(matches!(fixture.run().unwrap(), Outcome::RestartLimit));
    assert_eq!(fixture.ready, 6);
    fixture.assert_reaped();
}

#[test]
fn startup_failure_reports_log_without_restarting() {
    let mut fixture = Fixture::new(&["fail"]);
    let Outcome::StartupFailed(message) = fixture.run().unwrap() else {
        panic!("startup succeeded")
    };
    assert!(
        message.contains("exit code 3") && message.contains("missing data"),
        "{message}"
    );
    assert_eq!(fixture.ready, 0);
    fixture.assert_reaped();
}

#[test]
fn wrong_port_cannot_use_stale_marker() {
    let mut fixture = Fixture::new(&["wrong"]);
    let mut cfg = fixture.config();
    fs::write(&cfg.log, "earthd listening on 127.0.0.1:47613 old\n").unwrap();
    cfg.startup_timeout = Duration::from_millis(500);
    cfg.stop_timeout = Duration::ZERO;
    let outcome = service::run(&manual(), &cfg, &mut fixture).unwrap();
    assert!(matches!(outcome, Outcome::StartupFailed(_)));
    assert_eq!(fixture.ready, 0);
    assert_eq!(fixture.stops, 1);
    fixture.assert_reaped();
}

#[test]
fn cancellation_allows_a_graceful_stop_or_forces_a_stuck_child() {
    for mode in ["cancel", "ignore"] {
        let mut fixture = Fixture::new(&[mode]);
        assert!(matches!(fixture.run().unwrap(), Outcome::Cancelled));
        assert_eq!(fixture.stops, 1);
        assert_eq!(fixture.dir.join("drained").exists(), mode == "cancel");
        fixture.assert_reaped();
    }
}

#[test]
fn crash_and_callback_failure_cannot_leave_a_child_or_restart() {
    let mut fixture = Fixture::new(&["crash"]);
    assert!(matches!(fixture.run().unwrap(),Outcome::Exited(code) if code.code()==Some(7)));
    fixture.assert_reaped();
    let mut fixture = Fixture::new(&["report_error"]);
    assert_eq!(fixture.run().unwrap_err().to_string(), "report failed");
    fixture.assert_reaped();
}

#[test]
fn game_mode_and_prior_cancellation_do_not_spawn() {
    let mut fixture = Fixture::new(&[]);
    assert_eq!(
        service::run(&Options::default(), &fixture.config(), &mut fixture)
            .unwrap_err()
            .kind(),
        io::ErrorKind::InvalidInput
    );
    fixture.cancel = true;
    assert!(matches!(fixture.run().unwrap(), Outcome::Cancelled));
    assert!(!fixture.config().log.exists());
}

#[test]
fn long_tail_accepts_only_whole_records() {
    let mut fixture = Fixture::new(&["partial"]);
    let mut cfg = fixture.config();
    cfg.startup_timeout = Duration::from_secs(1);
    cfg.stop_timeout = Duration::ZERO;
    let outcome = service::run(&manual(), &cfg, &mut fixture).unwrap();
    assert!(matches!(outcome, Outcome::StartupFailed(_)));
    assert_eq!(fixture.ready, 0);
    assert!(fs::metadata(&cfg.log).unwrap().len() > earth_launcher::monitor::TAIL_BYTES as u64);
    fixture.assert_reaped();

    let mut fixture = Fixture::new(&["boundary"]);
    fs::write(fixture.config().log, b"").unwrap();
    assert!(matches!(fixture.run().unwrap(), Outcome::Exited(code) if code.success()));
    assert_eq!(fixture.ready, 1);
    fixture.assert_reaped();
}

#[cfg(unix)]
#[test]
fn refuse_log_symlinks_before_spawning() {
    let mut fixture = Fixture::new(&["normal"]);
    let other = fixture.dir.join("other");
    fs::write(&other, b"untouched").unwrap();
    std::os::unix::fs::symlink(&other, fixture.config().log).unwrap();
    assert_eq!(
        fixture.run().unwrap_err().kind(),
        io::ErrorKind::InvalidInput
    );
    assert!(fixture.launched.is_empty());
    assert_eq!(fs::read(other).unwrap(), b"untouched");
}
