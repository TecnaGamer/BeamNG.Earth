//! What the game shows while it waits, in every mode: anchor_progress, load_progress and the climate class.
use super::*;

/// The next frame as it is on the wire: the order and the types of its fields count, too.
fn text(s: &mut TcpStream) -> String {
    String::from_utf8(frame::read_frame(s).unwrap().unwrap()).unwrap()
}

/// The small worker without Python, for BNGEARTH_JOB_WORKER.
fn fake(root: &Path) -> String {
    let path = std::path::absolute(env!("CARGO_BIN_EXE_fake-session-worker"));
    json!([path.unwrap(), root]).to_string()
}

fn ask(s: &mut TcpStream, request: u32, (lat, lon): (f64, f64)) {
    send(
        s,
        json!({"type":"prepare_anchor","requestId":request,"purpose":"teleport","lat":lat,"lon":lon}),
    );
}

/// The heartbeats of one request until its answer. Their times are checked here.
fn answer(s: &mut TcpStream, request: u32) -> (usize, String) {
    let first = format!(
        r#"{{"type":"anchor_progress","requestId":{request},"stage":"preparing","elapsed":0.0}}"#
    );
    assert_eq!(text(s), first);
    let start = Instant::now();
    for beat in 1.. {
        let msg = text(s);
        let Some(rest) = msg.strip_prefix(r#"{"type":"anchor_progress","#) else {
            return (beat - 1, msg);
        };
        let head = format!(r#""requestId":{request},"stage":"terrain","elapsed":"#);
        let elapsed = rest.strip_prefix(&head).expect(&msg);
        let elapsed = elapsed.strip_suffix('}').unwrap();
        assert_eq!(elapsed.split_once('.').unwrap().1.len(), 1, "{msg}");
        // The server looks five times a second. A busy computer may be later.
        let late = elapsed.parse::<f64>().unwrap() - 2. * beat as f64;
        assert!((0. ..1.).contains(&late), "{msg}");
        assert!((start.elapsed().as_secs_f64() - 2. * beat as f64).abs() < 1.5);
    }
    unreachable!()
}

fn counts(aid: u64) -> String {
    format!(
        r#"{{"type":"load_progress","anchorId":{aid},"ground":[1,1],"roads":[0,0],"trees":[0,0],"far":[0,0],"net":[0,0.0,0.0,"",false]}}"#
    )
}

fn pose(s: &mut TcpStream, aid: u64) {
    send(s, json!({"type":"pose","anchorId":aid,"x":0,"y":0,"z":0}));
}

/// Every message until the answer to a greeting, without gravity: that one has its own tests.
fn others(s: &mut TcpStream) -> Vec<String> {
    send(s, json!({"type":"hello","protocol":4}));
    let mut seen = vec![];
    loop {
        let msg = text(s);
        if msg.starts_with(r#"{"type":"hello""#) {
            return seen;
        }
        seen.push(msg);
    }
}

#[test]
fn every_mode_sends_the_class_its_credit_and_the_counts_of_the_loading_line() {
    let modes: [(&str, &[&str]); 5] = [
        ("off", &[]),
        ("on", &["BNGE_SLOPE_ONLY"]),
        ("on", &["BNGE_WORLDCOVER"]),
        ("on", &["BNGEARTH_JOB_WORKER"]),
        ("off", &["BNGEARTH_JOB_WORKER"]),
    ];
    for (surface, names) in modes {
        let root = fixture();
        fs::write(root.0.join("plan.json"), "{}").unwrap();
        let (mut server, port, _) = configured_surface(&root.0, surface, |cmd| {
            cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
                .args(["--gravity", "off"]);
            for name in names {
                let value = match *name {
                    "BNGEARTH_JOB_WORKER" => fake(&root.0),
                    _ => "1".into(),
                };
                cmd.env(name, value);
            }
        });
        let mut player = connect(port);
        send(
            &mut player,
            json!({"type":"hello","protocol":4,"format":3,"streamLease":1,"terrainFiles":1}),
        );
        let credit = receive(&mut player, "hello")["attribution"].to_string();
        let map = "Climate: Beck et al. (2023), Köppen-Geiger, CC BY 4.0";
        assert_eq!(credit.matches(map).count(), 1, "{names:?} {credit}");
        ask(&mut player, 1, (0., 0.));
        // The Gulf of Guinea. Zero is an answer and not a missing one.
        let (_, ready) = answer(&mut player, 1);
        assert!(ready.starts_with(r#"{"type":"anchor_ready""#), "{ready}");
        assert!(ready.ends_with(r#","koppen":0}"#), "{ready}");
        // Not before the commit, and only for the active anchor. A pose commits, too.
        pose(&mut player, 9);
        assert_eq!(others(&mut player), [""; 0]);
        commit(&mut player, 1);
        assert_eq!(others(&mut player), [""; 0]);
        pose(&mut player, 1);
        pose(&mut player, 1);
        assert_eq!(others(&mut player), [counts(1)]);
        thread::sleep(Duration::from_millis(600));
        pose(&mut player, 1);
        assert_eq!(others(&mut player), [""; 0]);
        ask(&mut player, 2, (0.001, 0.));
        answer(&mut player, 2);
        // The old anchor, before and after the switch.
        pose(&mut player, 1);
        commit(&mut player, 2);
        pose(&mut player, 1);
        assert_eq!(others(&mut player), [""; 0]);
        pose(&mut player, 2);
        assert_eq!(others(&mut player), [counts(2)], "{names:?}");
        stop(&mut server);
    }
}

#[test]
fn a_long_preparation_beats_until_its_answer_and_an_older_one_not_at_all() {
    let root = fixture();
    // The words at even places are for the survey of each anchor. A worker that hangs is replaced.
    let words = json!({"jobs":["good","hang","good","good"]});
    fs::write(root.0.join("plan.json"), words.to_string()).unwrap();
    let (mut server, port, sid) = configured(&root.0, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env("BNGEARTH_JOB_WORKER", fake(&root.0));
    });
    let [mut player, mut other] = [connect(port), connect(port)];
    hello(&mut player, &sid);
    hello(&mut other, &sid);
    ask(&mut player, 1, (0., 0.));
    assert!(text(&mut player).contains(r#""stage":"preparing""#));
    thread::sleep(Duration::from_millis(500));
    // In the Alps: a cold climate without a dry season.
    ask(&mut player, 2, (46.5, 8.));
    let (beats, ready) = answer(&mut player, 2);
    assert!(beats >= 2, "{beats}: {ready}");
    assert!(
        ready.starts_with(r#"{"type":"anchor_ready","requestId":2,"#),
        "{ready}"
    );
    assert!(ready.ends_with(r#","koppen":29}"#), "{ready}");
    // The answer was the last message about this request. Another player hears nothing of it.
    thread::sleep(Duration::from_millis(2500));
    assert_eq!(others(&mut player), [""; 0]);
    assert_eq!(others(&mut other), [""; 0]);
    stop(&mut server);
}
