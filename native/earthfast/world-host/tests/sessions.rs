use earth_transport::{frame, End, Options};
use earth_world::host::requests::Route;
use earth_world_host::{Action, Message, Reply, Server, Service};
use serde_json::value::RawValue;
use std::{
    io::Write,
    net::{Ipv4Addr, TcpStream},
    time::{Duration, Instant},
};

const WAIT: Duration = Duration::from_secs(15);

#[derive(Default)]
struct Probe {
    seen: Vec<(u64, String, Option<&'static str>)>,
    closed: Vec<(u64, usize, Option<End>)>,
}
impl Service for Probe {
    type Session = usize;
    fn connected(&mut self, _: u64) -> usize {
        0
    }
    fn dispatch(
        &mut self,
        id: u64,
        n: &mut usize,
        kind: &str,
        route: Option<Route>,
        _: &Message,
        reply: Reply<'_>,
    ) -> Action {
        *n += 1;
        self.seen
            .push((id, kind.to_owned(), route.map(|r| r.handler)));
        let response = match kind {
            "large" => format!(r#"{{"type":"page","text":"{}"}}"#, "x".repeat(256 * 1024)),
            _ => format!(r#"{{"type":"answer","count":{n},"text":"Zürich"}}"#),
        };
        reply
            .send(&RawValue::from_string(response).unwrap())
            .unwrap();
        Action::Continue
    }
    fn disconnected(&mut self, id: u64, n: usize, error: Option<End>) {
        self.closed.push((id, n, error))
    }
}

fn open(s: &Server<Probe>) -> TcpStream {
    let stream = TcpStream::connect((Ipv4Addr::LOCALHOST, s.port())).unwrap();
    stream.set_read_timeout(Some(WAIT)).unwrap();
    stream
}

fn server() -> Server<Probe> {
    Server::bind(0, Options::default(), Probe::default()).unwrap()
}
fn until(s: &mut Server<Probe>, done: impl Fn(&Probe) -> bool) {
    let end = Instant::now() + WAIT;
    while !done(s.service()) {
        assert!(
            Instant::now() < end,
            "timed out with {} frames",
            s.service().seen.len()
        );
        s.poll(Duration::from_millis(100));
    }
}
fn send(sock: &mut TcpStream, kind: &str) {
    sock.write_all(&frame::frame(format!(r#"{{"type":"{kind}"}}"#).as_bytes()))
        .unwrap()
}
fn next(sock: &mut TcpStream) -> Vec<u8> {
    frame::read_frame(sock).unwrap().unwrap()
}

#[test]
fn reconnect_is_independent_and_routes_are_static() {
    let mut s = server();
    let mut a = open(&s);
    let mut b = open(&s);
    for kind in ["hello", "prepare_anchor", "on_cache"] {
        send(&mut a, kind)
    }
    send(&mut b, "cache");
    until(&mut s, |p| p.seen.len() == 4);
    let id = s.service().seen.iter().find(|m| m.1 == "hello").unwrap().0;
    let a_routes: Vec<_> = s
        .service()
        .seen
        .iter()
        .filter(|m| m.0 == id)
        .map(|m| m.2)
        .collect();
    assert_eq!(a_routes, [None, Some("prepare_anchor"), None]);
    assert!(s
        .service()
        .seen
        .iter()
        .any(|m| m.0 != id && m.2 == Some("on_cache")));
    for n in 1..=3 {
        assert_eq!(
            next(&mut a),
            format!(r#"{{"type":"answer","count":{n},"text":"Zürich"}}"#).as_bytes()
        );
    }
    let first = next(&mut b);
    drop(a);
    until(&mut s, |p| p.closed.len() == 1);
    assert_eq!(s.service().closed[0].1, 3);
    let mut c = open(&s);
    send(&mut c, "hello");
    until(&mut s, |p| p.seen.len() == 5);
    assert_ne!(s.service().seen.last().unwrap().0, id);
    assert_eq!(next(&mut c), first);
    s.shutdown();
    assert_eq!(s.connections(), 0);
    assert_eq!(s.service().closed.len(), 3);
    s.shutdown();
    assert_eq!(s.service().closed.len(), 3);
}

#[test]
fn malformed_or_partial_frames_end_only_the_sender() {
    let mut s = server();
    let mut healthy = open(&s);
    for (n, data) in [
        frame::frame(b"[]"),
        frame::frame(b"{"),
        frame::frame(br#"{"type":1}"#),
        vec![1, 2],
        vec![7, 0, 0, 0, 1],
    ]
    .into_iter()
    .enumerate()
    {
        let mut client = open(&s);
        client.write_all(&data).unwrap();
        client.shutdown(std::net::Shutdown::Write).unwrap();
        until(&mut s, |p| p.closed.len() > n);
        assert!(s.service().closed[n].2.as_ref().unwrap().protocol);
    }
    send(&mut healthy, "hello");
    until(&mut s, |p| p.seen.len() == 1);
    assert_eq!(s.connections(), 1);
    assert!(!next(&mut healthy).is_empty());
}

#[test]
fn blocked_reader_does_not_stop_a_second_client() {
    let mut s = server();
    let mut slow = open(&s);
    let mut fast = open(&s);
    for _ in 0..48 {
        send(&mut slow, "large")
    }
    send(&mut fast, "cache");
    until(&mut s, |p| p.seen.iter().any(|m| m.1 == "cache"));
    assert!(next(&mut fast).len() < 100);
    let reader = std::thread::spawn(move || {
        for _ in 0..48 {
            assert!(next(&mut slow).len() > 256 * 1024)
        }
    });
    until(&mut s, |p| p.closed.len() == 1);
    reader.join().unwrap();
    assert_eq!(s.service().closed[0].1, 48);
    assert_eq!(s.connections(), 1);
}

#[test]
fn peer_drop_during_a_batch_releases_session() {
    let mut s = server();
    let mut sock = open(&s);
    for _ in 0..40 {
        send(&mut sock, "large")
    }
    until(&mut s, |p| !p.seen.is_empty());
    drop(sock);
    until(&mut s, |p| p.closed.len() == 1);
    assert_eq!(s.connections(), 0);
}

#[test]
fn late_job_cannot_target_a_reconnected_game() {
    let mut s = server();
    let mut sock = open(&s);
    send(&mut sock, "route");
    until(&mut s, |p| !p.seen.is_empty());
    next(&mut sock);
    let id = s.service().seen[0].0;
    drop(sock);
    until(&mut s, |p| p.closed.len() == 1);
    let mut second = open(&s);
    send(&mut second, "route");
    until(&mut s, |p| p.seen.len() == 2);
    next(&mut second);
    let payload = RawValue::from_string(r#"{"type":"route","id":3}"#.into()).unwrap();
    assert_eq!(
        s.send(id, &payload),
        Err(earth_world_host::SendError::Disconnected)
    );
    s.send(s.service().seen[1].0, &payload).unwrap();
    assert_eq!(next(&mut second), payload.get().as_bytes());
    s.shutdown();
    assert_eq!(s.poll(WAIT), 0);
}

/// JSON inside JSON strings: each layer starts a parser of its own in serde_json's raw_value support. Before 1.0.157
/// their depths did not add up, so a frame well under MAX_FRAME overflowed the stack and ended the server
/// (RUSTSEC-2026-0650). In a process of its own, as an overflow cannot be caught.
#[test]
fn deeply_nested_json_is_an_error_not_the_end_of_the_server() {
    const CHILD: &str = "EARTH_TEST_NESTED_JSON";
    if std::env::var_os(CHILD).is_none() {
        let out = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "--nocapture"])
            .arg("deeply_nested_json_is_an_error_not_the_end_of_the_server")
            .env(CHILD, "1")
            .output()
            .unwrap();
        let text = String::from_utf8_lossy(&out.stdout);
        assert!(
            out.status.success() && text.contains("the server answered after the nested frames"),
            "{}\n{text}\n{}",
            out.status,
            String::from_utf8_lossy(&out.stderr)
        );
        return;
    }
    let mut hidden = "1".to_owned();
    for _ in 0..300 {
        let list = format!("{}{hidden}{}", "[".repeat(120), "]".repeat(120));
        let text = list.replace('\\', r"\u005c").replace('"', r"\u0022");
        hidden = format!(r#"{{"$serde_json::private::RawValue":"{text}"}}"#);
    }
    let plain = format!("{}1{}", "[".repeat(100_000), "]".repeat(100_000));
    let mut s = server();
    for (n, value) in [hidden, plain].iter().enumerate() {
        let body = format!(r#"{{"type":"pose","x":{value}}}"#);
        assert!(body.len() < frame::MAX_FRAME);
        let mut client = open(&s);
        client.write_all(&frame::frame(body.as_bytes())).unwrap();
        until(&mut s, |p| p.closed.len() > n);
        let end = s.service().closed[n].2.as_ref().unwrap();
        assert!(end.protocol, "{}", end.text);
        assert!(end.text.starts_with("bad JSON frame: "), "{}", end.text);
        println!("{}", end.text);
    }
    assert!(s.service().seen.is_empty());
    let mut healthy = open(&s);
    send(&mut healthy, "hello");
    until(&mut s, |p| p.seen.len() == 1);
    assert!(!next(&mut healthy).is_empty());
    println!("the server answered after the nested frames");
}
