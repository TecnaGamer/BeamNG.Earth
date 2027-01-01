//! The owner of a job worker against a small fake one: real processes and pipes, no Python.
use earth_world::host::pool::process_cpu;
use earth_world_host::jobs::{Block, Built, Control, Fault, Kind, Owner, Settings, Shared};
use serde_json::{json, Value};
use std::{
    fs,
    io::{BufRead, BufReader},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

mod questions;
mod setup;
use setup::BLOCK;

const FAKE: &str = env!("CARGO_BIN_EXE_fake-job-worker");
const FILES: usize = 23;

fn never() -> bool {
    false
}
const WANTED: Control<'static> = Control {
    cancelled: &never,
    waiting: &never,
    stop: &never,
};

struct Bench {
    top: PathBuf,
    owner: Option<Owner>,
    serial: u64,
    retry: Vec<PathBuf>,
}

impl Drop for Bench {
    fn drop(&mut self) {
        self.owner.take();
        let _ = fs::remove_dir_all(&self.top);
    }
}

impl Bench {
    fn new(plan: Value, change: impl FnOnce(&mut Settings)) -> Self {
        static COUNT: AtomicU64 = AtomicU64::new(0);
        let k = COUNT.fetch_add(1, Ordering::Relaxed);
        let top = std::env::temp_dir().join(format!("earth-jobs-{}-{k}", std::process::id()));
        fs::create_dir_all(top.join("game/temp/beamngEarth/s1")).unwrap();
        fs::write(top.join("plan.json"), plan.to_string()).unwrap();
        let mut settings = setup::settings(&top, Path::new(FAKE));
        change(&mut settings);
        Self {
            owner: Some(Owner::new(Shared::new(settings))),
            top,
            serial: 0,
            retry: vec![],
        }
    }

    fn owner(&mut self) -> &mut Owner {
        self.owner.as_mut().unwrap()
    }

    fn build(&mut self, block: &Block, control: &Control<'_>) -> Result<Built, Fault> {
        let mut serial = || {
            self.serial += 1;
            Ok(self.serial)
        };
        let owner = self.owner.as_mut().unwrap();
        owner.build(block, control, &mut serial, &mut self.retry)
    }

    fn good(&mut self) -> Built {
        self.build(&BLOCK, &WANTED).unwrap()
    }

    fn bad(&mut self) -> Kind {
        self.build(&BLOCK, &WANTED).unwrap_err().kind
    }

    fn seen(&self) -> Vec<Value> {
        let text = fs::read_to_string(self.top.join("seen")).unwrap_or_default();
        text.lines()
            .filter_map(|l| serde_json::from_str(l).ok())
            .collect()
    }

    /// The numbers of starts and jobs so far.
    fn counts(&self) -> (usize, usize) {
        let count = |name| fs::metadata(self.top.join(name)).map_or(0, |m| m.len() as usize);
        (count("starts"), count("jobs"))
    }

    fn files(&self) -> Vec<String> {
        let names = fs::read_dir(self.top.join("game/temp/beamngEarth/s1")).unwrap();
        let mut names: Vec<_> = names
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        names.sort();
        names
    }
}

fn ended(pid: u32) -> bool {
    let end = Instant::now() + Duration::from_secs(5);
    while process_cpu(pid).is_some() {
        if Instant::now() > end {
            return false;
        }
        thread::sleep(Duration::from_millis(10));
    }
    true
}

#[test]
fn a_block_and_its_survey_from_a_good_worker() {
    let mut b = Bench::new(json!({}), |s| {
        s.options.sea = true;
        // Cargo sets this one for the tests.
        s.environment
            .retain(|(name, _)| name != "CARGO_MANIFEST_DIR");
        s.environment.push(("EARTH_ONLY".into(), "1".into()));
    });
    let survey = b.owner().survey(7, (46.5, 8.), 1024, &WANTED).unwrap();
    assert_eq!(survey, BLOCK.survey);
    let built = b.good();
    let stem = "hm_7_512_-256_1";
    assert_eq!(
        (&*built.heightmap, &*built.ter),
        (&*format!("{stem}.png"), &*format!("{stem}.ter"))
    );
    assert_eq!(
        (built.layers.len(), &built.layers[19]),
        (20, &format!("{stem}_m19.png"))
    );
    assert_eq!(built.materials, [0, 15, 4]);
    assert_eq!(
        (built.q, built.max_height, built.ground_z),
        (1. / 128., 512., Some(9.5))
    );
    assert!(built.complete);
    assert_eq!((built.paths.len(), b.files().len()), (FILES, 22));
    assert!(b
        .files()
        .iter()
        .all(|n| built.paths.iter().any(|p| p.ends_with(n))));
    let pid = b.owner().pid().unwrap();
    b.owner.take();
    assert!(ended(pid));
    let seen = b.seen();
    let start = &seen[0]["start"];
    let names = seen[0]["names"].as_array().unwrap();
    assert!(names.contains(&json!("EARTH_ONLY")) && !names.contains(&json!("CARGO_MANIFEST_DIR")));
    // Without roads there is nothing to grade: the worker refuses other starts.
    for name in ["roads", "grading", "road_widths", "gas_stations"] {
        assert_eq!(start[name], false, "{name}");
    }
    assert_eq!(
        (&start["sea"], &start["offline"], &start["run"]),
        (&json!(true), &json!(true), &Value::Null)
    );
    assert_eq!(start["host_pid"], std::process::id());
    assert_eq!(
        seen[1]["job"],
        json!({"n": 1, "kind": "survey", "args": {"lat": 46.5, "lon": 8.0, "size": 1024}})
    );
    assert_eq!(
        seen[2]["job"],
        json!({"n": 2, "kind": "build", "args": {
            "aid": 7, "lat": 46.5, "lon": 8.0, "hm_zoom": 14, "q": 0.0078125, "cx": 512.0, "cy": -256.0,
            "size": 1024, "name": format!("{stem}.png"), "ter_name": format!("{stem}.ter"),
            "provisional": false, "ground_at": [3.0, 4.0]}})
    );
    assert_eq!(seen[3], json!({ "bye": pid }));
    assert_eq!((seen.len(), b.counts()), (4, (1, 2)));
}

#[test]
fn a_dead_worker_is_replaced_and_its_job_repeated_once() {
    // During a job, in the middle of a frame, and three times for want of memory.
    for word in ["die", "cut", "fault memory"] {
        let mut b = Bench::new(json!({"jobs": [word, "good", word, word, "good"]}), |_| {});
        let first = b.good();
        assert!(
            first.ter.ends_with("_2.ter"),
            "a repeated job has new names"
        );
        assert_eq!((b.files().len(), b.counts()), (22, (2, 2)), "{word}");
        // The values the first worker chose go to the next one. This frame is larger than a pipe.
        let seen = b.seen();
        let runs: Vec<_> = seen
            .iter()
            .filter_map(|s| s.get("start").map(|s| &s["run"]))
            .collect();
        assert_eq!(
            (runs[0], runs[1].as_object().unwrap().len()),
            (&Value::Null, 40)
        );
        let want = if word == "fault memory" {
            Kind::Memory
        } else {
            Kind::Died
        };
        assert_eq!(b.bad(), want);
        assert_eq!((b.files().len(), b.counts()), (22, (3, 4)), "{word}");
        // The next worker is there before the next job.
        b.owner().tidy(&WANTED);
        assert_eq!(b.counts(), (4, 4));
        b.good();
        assert_eq!((b.files().len(), b.counts()), (44, (4, 5)));
        assert_eq!(b.retry, [""; 0].map(PathBuf::from));
    }
}

#[test]
fn a_worker_that_dies_after_its_answer_costs_no_repeat() {
    for word in ["then die", "talk"] {
        let mut b = Bench::new(json!({"jobs": [word]}), |_| {});
        b.good();
        thread::sleep(Duration::from_millis(300));
        b.good();
        assert_eq!((b.files().len(), b.counts()), (44, (2, 2)), "{word}");
    }
}

#[test]
fn a_faulty_job_is_not_repeated_and_the_worker_goes_on() {
    let words = [
        "fault disk",
        "fault refused",
        "fault failed",
        "no file",
        "fault cancelled",
        "good",
    ];
    let mut b = Bench::new(json!({ "jobs": words }), |_| {});
    for kind in [Kind::Disk, Kind::Refused, Kind::Failed, Kind::Answer] {
        assert_eq!(b.bad(), kind);
        assert_eq!(b.files(), [""; 0]);
    }
    assert_eq!(b.counts(), (1, 4));
    // Nobody has cancelled this one. The list that says so goes away before the second attempt.
    let list = "game/temp/beamngEarth/s1/abandoned_anchors.json";
    fs::write(b.top.join(list), "[7]").unwrap();
    b.good();
    assert_eq!((b.files().len(), b.counts()), (22, (1, 6)));
}

#[test]
fn a_broken_channel_ends_the_worker_without_a_repeat() {
    for word in ["garbage", "wrong number", "fault unheard"] {
        let mut b = Bench::new(json!({"jobs": [word]}), |_| {});
        b.owner().ready(&WANTED).unwrap();
        let pid = b.owner().pid().unwrap();
        assert_eq!(b.bad(), Kind::Answer, "{word}");
        assert!(ended(pid));
        assert_eq!((b.files().len(), b.counts()), (0, (1, 1)));
        b.good();
        assert_eq!(b.counts(), (2, 2));
    }
}

#[test]
fn a_hung_worker_is_stopped_by_time_and_cpu_use() {
    let ms = Duration::from_millis;
    let mut b = Bench::new(json!({"jobs": ["hang", "good", "spin"]}), |s| {
        s.limits.job = ms(1500);
        s.limits.repeat = ms(3000);
    });
    let begun = Instant::now();
    b.good();
    assert!(begun.elapsed() >= ms(1500));
    assert_eq!((b.files().len(), b.counts()), (22, (2, 2)));
    // Work goes on up to three times the limit. The game has given up by then: no repeat.
    let begun = Instant::now();
    assert_eq!(b.bad(), Kind::Hung);
    assert!(begun.elapsed() >= ms(4500));
    assert_eq!((b.files().len(), b.counts()), (22, (2, 3)));
}

#[test]
fn starts_that_fail() {
    let start = |b: &Bench| b.counts().0;
    let mut b = Bench::new(json!({"starts": ["die", "no build"]}), |_| {});
    b.good();
    assert_eq!(start(&b), 3);

    let mut b = Bench::new(json!({"starts": ["die", "noise", "die", "good"]}), |_| {});
    assert_eq!((b.bad(), start(&b)), (Kind::Start, 3));
    // No attempt for a while, then the next one.
    assert_eq!((b.bad(), start(&b)), (Kind::Start, 3));
    thread::sleep(Duration::from_millis(900));
    b.good();
    assert_eq!(start(&b), 4);

    // It would refuse the same start again.
    let mut b = Bench::new(json!({"starts": ["refuse"]}), |_| {});
    assert_eq!((b.bad(), start(&b)), (Kind::Start, 1));
    assert_eq!(
        (b.owner().pid(), b.bad(), start(&b)),
        (None, Kind::Start, 1)
    );

    // It never reads. Its first frame does not fit into a pipe, and this must not hold the host.
    let mut b = Bench::new(
        json!({"starts": ["good", "deaf", "other run"], "jobs": ["die"]}),
        |s| {
            s.limits.start = Duration::from_millis(4000);
        },
    );
    b.good();
    assert_eq!(start(&b), 4);
    let deaf = b.seen().iter().find_map(|s| s["deaf"].as_u64()).unwrap();
    assert!(ended(deaf as u32));

    let mut b = Bench::new(json!({}), |s| s.program[0] += "-missing");
    assert_eq!(b.bad(), Kind::Start);
}

#[test]
fn a_cancelled_job_leaves_no_file_and_its_anchor_can_come_back() {
    let words = ["left", "good", "slow", "hang"];
    let mut b = Bench::new(json!({ "jobs": words }), |_| {});
    let top = b.top.clone();
    let sent = |jobs: u64| {
        let top = top.clone();
        move || fs::metadata(top.join("jobs")).is_ok_and(|m| m.len() >= jobs)
    };
    let until = |c: &dyn Fn() -> bool, w: &dyn Fn() -> bool, b: &mut Bench| {
        let control = Control {
            cancelled: c,
            waiting: w,
            stop: &never,
        };
        b.build(&BLOCK, &control).unwrap_err().kind
    };
    // Before it is sent: the worker never sees it.
    assert_eq!(until(&|| true, &never, &mut b), Kind::Cancelled);
    assert_eq!(b.counts(), (1, 0));
    // The worker finds its anchor on the list, and the next job of the anchor finds no list.
    assert_eq!(until(&sent(1), &never, &mut b), Kind::Cancelled);
    assert_eq!(b.files(), [""; 0]);
    b.good();
    assert_eq!(b.seen().last().unwrap()["listed"], "");
    // Built in spite of the list.
    assert_eq!(until(&sent(3), &never, &mut b), Kind::Cancelled);
    assert_eq!((b.files().len(), b.counts()), (22, (1, 3)));
    // It does not react, and somebody else waits for the worker.
    let begun = Instant::now();
    assert_eq!(until(&sent(4), &|| true, &mut b), Kind::Cancelled);
    let spent = begun.elapsed();
    assert!(spent >= Duration::from_millis(300) && spent < Duration::from_secs(10));
    assert_eq!((b.files().len(), b.counts()), (22, (1, 4)));
    b.good();
    assert_eq!((b.files().len(), b.counts()), (44, (2, 5)));
}

#[test]
fn a_job_waits_until_its_anchor_is_off_the_list() {
    let mut b = Bench::new(json!({"jobs": ["slow"]}), |_| {});
    let list = b
        .top
        .join("game/temp/beamngEarth/s1/abandoned_anchors.json");
    let jobs = b.top.join("jobs");
    let cancelled = |b: &mut Bench, cancelled: &dyn Fn() -> bool| {
        let control = Control {
            cancelled,
            ..WANTED
        };
        assert_eq!(b.build(&BLOCK, &control).unwrap_err().kind, Kind::Cancelled);
        assert_eq!(b.counts(), (1, 1));
    };
    // A folder in its place stands in for a list that something holds open: it cannot be removed.
    cancelled(&mut b, &|| {
        if list.is_file() {
            fs::remove_file(&list).unwrap();
            fs::create_dir_all(list.join("x")).unwrap();
        }
        jobs.exists()
    });
    assert!(list.is_dir());
    let begun = Instant::now();
    cancelled(&mut b, &|| begun.elapsed() > Duration::from_millis(400));
    fs::remove_dir_all(&list).unwrap();
    b.good();
    assert_eq!(b.counts(), (1, 2));
}

#[test]
fn the_end_of_the_program_waits_for_nothing() {
    let mut b = Bench::new(
        json!({"starts": ["good", "stays"], "jobs": ["hang"]}),
        |s| {
            s.limits.bye = Duration::from_millis(300);
        },
    );
    let top = b.top.clone();
    let stop = move || top.join("jobs").exists();
    let control = Control {
        cancelled: &never,
        waiting: &never,
        stop: &stop,
    };
    let begun = Instant::now();
    assert_eq!(b.build(&BLOCK, &control).unwrap_err().kind, Kind::Cancelled);
    assert_eq!((b.files().len(), b.owner().pid()), (0, None));
    // An idle worker that does not leave.
    b.good();
    let pid = b.owner().pid().unwrap();
    b.owner.take();
    assert!(begun.elapsed() < Duration::from_secs(10));
    assert!(ended(pid));
}

#[test]
fn a_large_worker_is_replaced_between_two_jobs() {
    let mut b = Bench::new(json!({"jobs": ["large", "large"]}), |s| {
        s.limits.pause = Duration::from_secs(3600);
    });
    b.good();
    let pid = b.owner().pid().unwrap();
    b.owner().tidy(&WANTED);
    assert_eq!(b.counts(), (2, 1));
    assert!(b.seen().contains(&json!({ "bye": pid })));
    // Not again so soon.
    b.good();
    b.owner().tidy(&WANTED);
    assert_eq!(b.counts(), (2, 2));
}

#[test]
fn nothing_else_ends_with_the_worker() {
    let mut other = Bench::new(json!({"starts": ["deaf"]}), |_| {});
    let mut child = Command::new(FAKE)
        .arg(&other.top)
        .arg("--job-worker")
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    let mut b = Bench::new(json!({"jobs": ["garbage"]}), |_| {});
    assert_eq!(b.bad(), Kind::Answer);
    drop(b);
    let lives = child.try_wait().unwrap().is_none();
    child.kill().unwrap();
    child.wait().unwrap();
    assert!(lives);
    other.owner.take();
}

/// The packaged program for Windows. Elsewhere the program is the worker itself, or it is refused.
#[test]
fn a_worker_behind_a_loader() {
    let mut b = Bench::new(
        json!({"starts": ["loader"], "jobs": ["hang", "good"]}),
        |s| {
            s.limits.job = Duration::from_millis(1500);
        },
    );
    let started = b.owner().ready(&WANTED);
    let python = b.seen()[0]["pid"].as_u64().unwrap() as u32;
    if cfg!(windows) {
        started.unwrap();
        assert_eq!(b.owner().pid(), Some(python));
        b.good();
        assert_eq!((b.files().len(), b.counts()), (22, (3, 2)));
    } else {
        // The next one is a plain worker.
        started.unwrap();
        assert_eq!(b.counts().0, 3);
    }
    assert!(ended(python));
}

#[test]
fn no_worker_outlives_its_host() {
    let b = Bench::new(json!({"jobs": ["hang"]}), |_| {});
    let mut host = Command::new(FAKE)
        .arg(&b.top)
        .arg("host")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    // A log that nobody reads any more does not end the host.
    drop(host.stderr.take());
    let mut line = String::new();
    BufReader::new(host.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let pid = line.trim().parse().unwrap();
    while b.counts().1 == 0 {
        thread::sleep(Duration::from_millis(10));
    }
    let alive = process_cpu(pid).is_some();
    host.kill().unwrap();
    host.wait().unwrap();
    assert!(alive && ended(pid));
}

#[test]
fn two_workers_of_one_session_share_the_first_ones_values() {
    let mut b = Bench::new(json!({}), |_| {});
    let shared: Arc<Shared> = Shared::new(setup::settings(&b.top, Path::new(FAKE)));
    b.owner.take();
    let serial = AtomicU64::new(0);
    thread::scope(|scope| {
        for _ in 0..2 {
            scope.spawn(|| {
                let mut next = || Ok(serial.fetch_add(1, Ordering::Relaxed));
                let mut owner = Owner::new(shared.clone());
                owner
                    .build(&BLOCK, &WANTED, &mut next, &mut vec![])
                    .unwrap();
            });
        }
    });
    let seen = b.seen();
    let runs: Vec<_> = seen.iter().filter_map(|s| s.get("start")).collect();
    assert_eq!(
        (runs[0]["run"].is_null(), runs[1]["run"].is_null()),
        (true, false)
    );
    assert_eq!((runs.len(), b.files().len()), (2, 44));
}
