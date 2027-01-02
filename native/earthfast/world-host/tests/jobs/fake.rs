//! A stand-in for server/jobworker.py that speaks the same frames and misbehaves on demand.
//!   fake-job-worker FOLDER --job-worker     a worker. FOLDER/plan.json: {"starts": [..], "jobs": [..]}
//!   fake-job-worker FOLDER host             a host with a worker in the middle of a job, to be killed
//! The k-th start and the k-th job of a test, counted over all processes, do what the k-th word of
//! the plan says; without a word: what a good worker does. FOLDER/seen gets one line for each.
use earth_world_host::jobs::{Control, Owner, Shared};
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process, thread,
    time::Duration,
};

mod setup;

const HOUR: Duration = Duration::from_secs(3600);

/// What the host says about the map cells and the elevation.
const CELLS: [&str; 6] = [
    "BNE_V2_CIP",
    "BNE_V2_CIP_BUILD",
    "BNGE_OVERTURE_RELEASE",
    "BNGE_DEM_CDN",
    "BNGEARTH_ASK_CELLS",
    "BNGEARTH_ASK_ELEVATION",
];

struct Fake {
    top: PathBuf,
    plan: Value,
}

impl Fake {
    /// The next word of a list of the plan. A test runs its workers one after the other.
    fn next(&self, list: &str) -> String {
        let path = self.top.join(list);
        let k = fs::metadata(&path).map_or(0, |m| m.len() as usize);
        fs::write(&path, vec![b'.'; k + 1]).unwrap();
        self.plan[list][k].as_str().unwrap_or("good").to_owned()
    }

    fn seen(&self, line: &Value) {
        let mut file = fs::OpenOptions::new()
            .append(true)
            .create(true)
            .open(self.top.join("seen"))
            .unwrap();
        file.write_all(format!("{line}\n").as_bytes()).unwrap();
    }
}

fn bytes(head: &Value) -> Vec<u8> {
    let data = head.to_string();
    let mut out = b"BNJ1".to_vec();
    out.extend((data.len() as u32).to_le_bytes());
    out.extend(0u64.to_le_bytes());
    out.extend(data.as_bytes());
    out
}

fn send(data: &[u8]) {
    let mut out = io::stdout();
    out.write_all(data).and_then(|()| out.flush()).unwrap();
}

fn receive() -> Option<Value> {
    let mut head = [0; 16];
    io::stdin().read_exact(&mut head).ok()?;
    let mut data = vec![0; u32::from_le_bytes(head[4..8].try_into().unwrap()) as usize];
    io::stdin().read_exact(&mut data).ok()?;
    Some(serde_json::from_slice(&data).unwrap())
}

fn fault(n: &Value, kind: &str) -> Value {
    let fault = json!({"kind": kind, "type": "Error", "text": "on demand", "trace": "Trace\n"});
    json!({"n": n, "fault": fault, "s": 0.1, "mb": 50})
}

fn block(args: &Value, out: &Path, files: usize) -> Value {
    let stem = args["name"].as_str().unwrap().strip_suffix(".png").unwrap();
    let layers: Vec<_> = (0..20).map(|i| format!("{stem}_m{i}.png")).collect();
    let mut names = vec![format!("{stem}.png"), format!("{stem}.ter")];
    names.extend(layers.clone());
    for name in &names[..files] {
        fs::write(out.join(name), name).unwrap();
    }
    let q = args["q"].as_f64().unwrap();
    json!({
        "heightmap": names[0], "ter": names[1], "cx": args["cx"], "cy": args["cy"], "q": q,
        "zBase": 8.0, "maxHeight": q * 65536., "groundZ": 9.5, "minU": 9.0, "maxU": 10.0,
        "layers": layers, "mats": [0, 15, 4], "surfaceComplete": true, "roadsComplete": true,
        "stages": {}, "started": 1.0, "finished": 2.0,
    })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let top = PathBuf::from(&args[0]);
    if args[1] == "host" {
        return host(&top);
    }
    let plan = fs::read(top.join("plan.json")).unwrap();
    let fake = Fake {
        plan: serde_json::from_slice(&plan).unwrap(),
        top,
    };
    let start = fake.next("starts");
    match start.as_str() {
        // As the packaged program for Windows does it: another process does the work.
        "loader" => {
            let code = process::Command::new(std::env::current_exe().unwrap())
                .args(&args)
                .status()
                .unwrap();
            process::exit(code.code().unwrap_or(1));
        }
        // Not even the end of its input ends it.
        "deaf" => {
            fake.seen(&json!({"deaf": process::id()}));
            thread::sleep(HOUR);
        }
        "die" => process::exit(3),
        "noise" => {
            println!("Hello from a library");
            thread::sleep(HOUR);
        }
        _ => {}
    }
    let init = receive().unwrap();
    let run = init["args"]["run"].clone();
    let long = "x".repeat(4000);
    let first: Value = (0..40).map(|i| (format!("V{i}"), json!(long))).collect();
    let mut hello = json!({"pid": process::id(), "kinds": ["build", "survey"], "start_s": 0.1,
        "run": if run.is_null() { first } else { run.clone() }});
    let names: Vec<_> = std::env::vars().map(|(name, _)| name).collect();
    let cells: serde_json::Map<_, _> = std::env::vars()
        .filter(|(name, _)| CELLS.contains(&name.as_str()))
        .map(|(name, value)| (name, value.into()))
        .collect();
    if cells.get("BNGEARTH_ASK_CELLS") == Some(&json!("1")) {
        hello["cells"] = json!({"build": cells["BNE_V2_CIP_BUILD"]});
        hello["tags"] = json!(std::env::var("BNGEARTH_ASK_TAGS").ok());
    }
    fake.seen(
        &json!({"start": init["args"], "pid": process::id(), "names": names, "cells": cells,
            "second": std::env::var("BNGE_BNWT_URL").ok(),
            "base": std::env::var("BNGE_CDN_BASE").ok(),
            "tags": std::env::var("BNGEARTH_ASK_TAGS").ok()}),
    );
    match start.as_str() {
        "refuse" => return send(&bytes(&fault(&json!(0), "refused"))),
        "no build" => hello["kinds"] = json!(["survey"]),
        "ask" => send(&bytes(&json!({"n": 0, "ask": 1, "what": "files",
            "archive": "cells", "keys": [[14, 1, 1]]}))),
        "other run" => hello["run"] = json!({"V0": "y"}),
        "other tags" => hello["tags"] = Value::Null,
        "other cells" => hello["cells"] = json!({"refused": "pipeline differ"}),
        _ => {}
    }
    send(&bytes(&json!({"n": 0, "ok": hello, "s": 0.1, "mb": 50})));
    let out = PathBuf::from(init["args"]["out_dir"].as_str().unwrap());
    let (jobs, next) = std::sync::mpsc::channel();
    thread::spawn(move || {
        // The end of the host is seen during a job, too.
        while let Some(head) = receive() {
            jobs.send(head).unwrap();
        }
        process::exit(0);
    });
    let mut asked = 0;
    loop {
        let head = next.recv().unwrap();
        if !head["answer"].is_null() {
            // It crossed the end of its job.
            fake.seen(&json!({"late": head}));
            continue;
        }
        if head["kind"] == "bye" {
            fake.seen(&json!({"bye": process::id()}));
            if start == "stays" {
                thread::sleep(HOUR);
            }
            return;
        }
        let word = fake.next("jobs");
        let list = out.join("abandoned_anchors.json");
        let listed = fs::read_to_string(&list).unwrap_or_default();
        fake.seen(&json!({"job": head, "pid": process::id(), "word": word, "listed": listed}));
        let (n, args) = (&head["n"], &head["args"]);
        if head["kind"] == "survey" {
            send(&bytes(
                &json!({"n": n, "ok": {"q": 0.0078125, "hm_zoom": 14}, "s": 0.1, "mb": 50}),
            ));
            continue;
        }
        let mut answer = json!({"n": n, "ok": block(args, &out, 3), "s": 0.1, "mb": 50});
        let mut ask = || {
            asked += 1;
            let own = json!([[14, asked, 5]]);
            let keys = fake.plan.get("keys").unwrap_or(&own);
            let cells = json!("cells");
            let archive = fake.plan.get("archive").unwrap_or(&cells);
            json!({"n": n, "ask": asked, "what": "files", "archive": archive, "keys": keys})
        };
        // "ask 3": three questions, and a block once they are answered.
        if let Some(count) = word.strip_prefix("ask ").and_then(|k| k.parse().ok()) {
            for _ in 0..count {
                send(&bytes(&ask()));
            }
            let mut files = true;
            for _ in 0..count {
                let head = next.recv().unwrap();
                files &= head["ok"] == true;
                fake.seen(&json!({"heard": head}));
            }
            if !files {
                // Python goes on for a while, or gives up as it likes.
                send(&bytes(&fault(n, "failed")));
                continue;
            }
        }
        match word.as_str() {
            "ask and die" => {
                send(&bytes(&ask()));
                process::exit(7);
            }
            // Whatever the answer is.
            "ask and go on" => {
                send(&bytes(&ask()));
                fake.seen(&json!({"heard": next.recv().unwrap()}));
                answer["ok"] = block(args, &out, 22);
            }
            "ask until left" => {
                send(&bytes(&ask()));
                next.recv().unwrap();
                let begun = std::time::Instant::now();
                let mut left = String::new();
                while left.is_empty() && begun.elapsed() < Duration::from_secs(1) {
                    thread::sleep(Duration::from_millis(5));
                    left = fs::read_to_string(&list).unwrap_or_default();
                }
                fake.seen(&json!({"stopped": left}));
                answer = fault(n, "supply");
            }
            "ask and be deaf" => {
                send(&bytes(&ask()));
                thread::sleep(HOUR);
            }
            "ask wrongly" => {
                let mut head = ask();
                head["ask"] = json!(9);
                send(&bytes(&head));
                continue;
            }
            "die" => process::exit(7),
            "hang" => thread::sleep(HOUR),
            "spin" => loop {
                std::hint::spin_loop();
            },
            "left" | "left without files" => {
                // As a build does it: given up once its anchor is on the list.
                while fs::read_to_string(&list).unwrap_or_default().is_empty() {
                    thread::sleep(Duration::from_millis(5));
                }
                let asked = word != "left";
                answer = fault(n, if asked { "supply" } else { "cancelled" });
            }
            "cut" => {
                send(&bytes(&answer)[..50]);
                process::exit(0);
            }
            "garbage" => {
                send(b"garbage in the channel\n");
                continue;
            }
            "wrong number" => answer["n"] = json!(n.as_u64().unwrap() + 1),
            "no file" => {}
            word if word.starts_with("fault ") => answer = fault(n, &word[6..]),
            _ => {
                if word == "slow" {
                    thread::sleep(Duration::from_millis(700));
                }
                // Until the test lets it go.
                while word == "held" && !fake.top.join("go").exists() {
                    thread::sleep(Duration::from_millis(5));
                }
                answer["ok"] = block(args, &out, 22);
                if word == "short" {
                    answer["ok"]["roadsComplete"] = json!(false);
                }
                if word == "large" {
                    answer["mb"] = json!(5000);
                }
                // Much relief, and the car stands outside.
                if word == "away" {
                    let q = 2. * args["q"].as_f64().unwrap();
                    answer["ok"]["q"] = json!(q);
                    answer["ok"]["maxHeight"] = json!(q * 65536.);
                    answer["ok"]["groundZ"] = json!(null);
                }
            }
        }
        send(&bytes(&answer));
        match word.as_str() {
            "then die" => process::exit(9),
            "talk" => send(&bytes(&answer)),
            "ask later" => send(&bytes(&ask())),
            _ => {}
        }
    }
}

/// Print the worker's process id, then wait for a block that never comes.
fn host(top: &Path) {
    let mut owner = Owner::new(Shared::new(setup::settings(
        top,
        &std::env::current_exe().unwrap(),
    )));
    let never = || false;
    let control = Control {
        cancelled: &never,
        waiting: &never,
        stop: &never,
    };
    owner.ready(&control).unwrap();
    println!("{}", owner.pid().unwrap());
    let _ = owner.build(&setup::BLOCK, &control, &mut || Ok(0), &mut vec![]);
}
