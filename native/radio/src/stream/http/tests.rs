use super::*;
use crate::stream::{hls, icy, playlist};
use std::{
    cell::{Cell, RefCell},
    collections::VecDeque,
    io::Cursor,
    rc::Rc,
};

const URL: &str = "https://radio.example:8443/dir/start?sig=%2F";
const ZERO: Duration = Duration::ZERO;
fn sec(n: u64) -> Duration {
    Duration::from_secs(n)
}
pub(in crate::stream) type Piece = (Duration, Cursor<Vec<u8>>);
pub(in crate::stream) type Reply = VecDeque<Piece>;

fn plain(data: impl Into<Vec<u8>>) -> Reply {
    [(ZERO, Cursor::new(data.into()))].into()
}
fn parts(data: &[(Duration, &[u8])]) -> Reply {
    data.iter()
        .map(|(time, b)| (*time, Cursor::new(b.to_vec())))
        .collect()
}
pub(in crate::stream) fn ok(data: &[u8]) -> Reply {
    let mut bytes =
        format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).into_bytes();
    bytes.extend(data);
    plain(bytes)
}
pub(in crate::stream) fn redirect(location: &str) -> Reply {
    plain(format!(
        "HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n"
    ))
}
#[derive(Clone)]
pub(in crate::stream) struct Script(Rc<Events>);
struct Events {
    now: Cell<Instant>,
    replies: RefCell<VecDeque<Reply>>,
    answers: RefCell<VecDeque<Vec<IpAddr>>>,
    local: RefCell<Vec<(IpAddr, u8)>>,
    queries: RefCell<Vec<String>>,
    dials: RefCell<Vec<CheckedAddr>>,
    names: RefCell<Vec<String>>,
    requests: RefCell<Vec<Vec<u8>>>,
    connect_time: Cell<Duration>,
    tls_time: Cell<Duration>,
    write_time: Cell<Duration>,
    cancel_during_wait: RefCell<Option<Arc<Cancel>>>,
}
impl Script {
    pub(in crate::stream) fn new(replies: impl IntoIterator<Item = Reply>) -> Self {
        Self(Rc::new(Events {
            now: Cell::new(Instant::now()),
            replies: RefCell::new(replies.into_iter().collect()),
            answers: Default::default(),
            local: Default::default(),
            queries: Default::default(),
            dials: Default::default(),
            names: Default::default(),
            requests: Default::default(),
            connect_time: Default::default(),
            tls_time: Default::default(),
            write_time: Default::default(),
            cancel_during_wait: Default::default(),
        }))
    }
    fn advance(&self, duration: Duration, deadline: Instant) -> io::Result<()> {
        let end = self.now() + duration;
        self.0.now.set(end.min(deadline));
        before(end, deadline).map(|_| ())
    }
    pub(in crate::stream) fn attempt<'a>(&self, limits: &'a Mutex<Limits>, quota: u32) -> Attempt<'a, Self, Self> {
        Attempt::with_limits(self.clone(), self.clone(), quota, limits, Arc::default()).unwrap()
    }

    pub(in crate::stream) fn requests(&self) -> Vec<String> {
        self.0.requests.borrow().iter().map(|r| String::from_utf8(r.clone()).unwrap()).collect()
    }
}
impl Resolver for Script {
    fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
        for &(ip, prefix) in self.0.local.borrow().iter() {
            report(ip, prefix);
        }
        Ok(())
    }

    fn resolve(
        &self,
        name: &str,
        _: Instant,
        report: &mut dyn FnMut(IpAddr),
    ) -> Result<(), UrlError> {
        self.0.queries.borrow_mut().push(name.into());
        let ips = self
            .0
            .answers
            .borrow_mut()
            .pop_front()
            .unwrap_or_else(|| vec!["8.8.8.8".parse().unwrap()]);
        ips.into_iter().for_each(report);
        Ok(())
    }
}
impl Transport for Script {
    type Connection = Memory;
    fn now(&self) -> Instant {
        self.0.now.get()
    }
    fn wait_until(&self, t: Instant) {
        self.0.now.set(t);
        if let Some(cancel) = self.0.cancel_during_wait.take() {
            cancel.stop();
        }
    }
    fn connect(&self, addr: CheckedAddr, end: Instant) -> io::Result<Memory> {
        self.0.dials.borrow_mut().push(addr);
        self.advance(self.0.connect_time.get(), end)?;
        Ok(Memory {
            script: self.clone(),
            reply: VecDeque::new(),
        })
    }
}
pub(in crate::stream) struct Memory {
    script: Script,
    reply: Reply,
}
impl Connection for Memory {
    fn start_tls(&mut self, target: &CheckedTarget, end: Instant) -> io::Result<()> {
        self.script
            .0
            .names
            .borrow_mut()
            .push(target.url().host().to_owned());
        self.script.advance(self.script.0.tls_time.get(), end)
    }
    fn write_request(&mut self, data: &[u8], end: Instant) -> io::Result<()> {
        self.script.advance(self.script.0.write_time.get(), end)?;
        self.script.0.requests.borrow_mut().push(data.to_vec());
        self.reply = self
            .script
            .0
            .replies
            .borrow_mut()
            .pop_front()
            .ok_or(io::Error::other("missing scripted response"))?;
        Ok(())
    }
    fn read(&mut self, out: &mut [u8], end: Instant) -> io::Result<usize> {
        while let Some((delay, cursor)) = self.reply.front_mut() {
            self.script.advance(std::mem::take(delay), end)?;
            let n = cursor.read(out)?;
            if n > 0 {
                return Ok(n);
            }
            self.reply.pop_front();
        }
        Ok(0)
    }
}
fn url() -> StreamUrl {
    StreamUrl::parse(URL).unwrap()
}
fn fetch(script: &Script, kind: BodyKind) -> io::Result<Vec<u8>> {
    let limits = Mutex::default();
    let mut attempt = script.attempt(&limits, 100);
    let mut response = attempt.get(&url(), kind)?;
    if matches!(kind, BodyKind::Stream) {
        let mut bytes = Vec::new();
        response.read_to_end(&mut bytes)?;
        Ok(bytes)
    } else {
        response.into_bytes()
    }
}

#[test]
fn icy_status_identity_and_exact_request() {
    let s = Script::new([plain("ICY 200 OK\r\nIcY-MeTaInT: 2\r\nContent-Type: audio/mpeg\r\nSet-Cookie: secret=foo\r\n\r\nab\0cd")]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 1);
    let mut r = a.get(&url(), BodyKind::Stream).unwrap();
    assert_eq!(r.content_type.as_deref(), Some("audio/mpeg"));
    let mut icy = icy::Icy::new(r.icy_metaint.unwrap()).unwrap();
    let mut body = Vec::new();
    r.read_to_end(&mut body).unwrap();
    let audio: Vec<_> = icy
        .events(&body)
        .filter_map(|e| match e {
            icy::Event::Audio(b) => Some(b),
            _ => None,
        })
        .flatten()
        .copied()
        .collect();
    assert_eq!(audio, b"abcd");
    assert_eq!(s.0.requests.borrow().as_slice(), [b"GET /dir/start?sig=%2F HTTP/1.1\r\nHost: radio.example:8443\r\nUser-Agent: BeamNG.Earth\r\nIcy-MetaData: 1\r\n\r\n"]);
    assert_eq!(*s.0.names.borrow(), ["radio.example"]);
    assert_eq!(
        s.0.dials.borrow()[0].socket_addr().to_string(),
        "8.8.8.8:8443"
    );
}

#[test]
fn each_redirect_rechecks_its_trimmed_location_and_tls_identity() {
    let s = Script::new([
        redirect(" \t../index\t"),
        redirect("//Other.example/live "),
        redirect("https://cdn.example/final"),
        ok(b"data"),
    ]);
    assert_eq!(fetch(&s, BodyKind::Stream).unwrap(), b"data");
    assert_eq!(
        *s.0.queries.borrow(),
        [
            "radio.example.",
            "radio.example.",
            "other.example.",
            "cdn.example."
        ]
    );
    assert_eq!(*s.0.names.borrow(), ["radio.example", "other.example", "cdn.example"]);
    let requests: Vec<_> =
        s.0.requests
            .borrow()
            .iter()
            .map(|b| String::from_utf8(b.clone()).unwrap())
            .collect();
    assert!(requests[1].starts_with("GET /index HTTP/1.1\r\nHost: radio.example:8443\r\n"));
    assert!(requests[3].starts_with("GET /final HTTP/1.1\r\nHost: cdn.example\r\n"));
}

#[test]
fn redirect_refusals_stop_before_any_forbidden_dial() {
    for location in [
        "http://127.1/",
        "file:///stream",
        "http://10.1.2.3/",
        "#loop",
        "https://mixed.example/",
    ] {
        let s = Script::new([redirect(location)]);
        s.0.answers.borrow_mut().extend([
            vec!["8.8.8.8".parse().unwrap()],
            vec!["8.8.8.8".parse().unwrap(), "::1".parse().unwrap()],
        ]);
        assert!(fetch(&s, BodyKind::Stream).is_err(), "{location}");
        assert_eq!(s.0.dials.borrow().len(), 1);
        assert_eq!(s.0.requests.borrow().len(), 1);
    }
    let s = Script::new([redirect("/next"), redirect(URL)]);
    assert!(fetch(&s, BodyKind::Stream).is_err());
    assert_eq!(s.0.requests.borrow().len(), 2);
    for hops in [5, 6] {
        let s = Script::new(
            (1..=hops)
                .map(|n| redirect(&format!("/{n}")))
                .chain([ok(b"end")]),
        );
        assert_eq!(fetch(&s, BodyKind::Stream).is_ok(), hops == 5);
        assert_eq!(s.0.requests.borrow().len(), 6);
    }
}

#[test]
fn playlist_deadlines_expire_despite_regular_body_progress() {
    let data = [b'x'; 1024];
    let head = b"HTTP/1.1 200 OK\r\nContent-Length: 6144\r\n\r\n";
    let drip = || parts(&[
        (sec(2), head),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
    ]);
    let redirected = || {
        let mut hop = redirect("/redirected");
        hop.front_mut().unwrap().0 = sec(4);
        hop
    };
    for kind in [BodyKind::Playlist, BodyKind::M3u8] {
        let s = Script::new([redirected(), drip()]);
        let start = s.now();
        assert_eq!(fetch(&s, kind).unwrap_err().kind(), io::ErrorKind::TimedOut);
        assert_eq!(s.now() - start, PLAYLIST_TIME);
    }
    let s = Script::new([redirected(), drip()]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 2);
    let start = s.now();
    let mut response = a.get(&url(), BodyKind::Stream).unwrap();
    let mut prefix = vec![0; 2048];
    response.read_exact(&mut prefix).unwrap();
    assert_eq!(s.now() - start, sec(24));
    let error = response.into_playlist(playlist::Format::M3u8, prefix).unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::TimedOut);
    assert_eq!(s.now() - start, PLAYLIST_TIME);
    assert_eq!(s.requests().len(), 2);
}

#[test]
fn discovery_deadline_is_shared_by_redirects_and_later_candidates() {
    let delayed = |seconds| parts(&[(sec(seconds), b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")]);
    let s = Script::new([redirect("/next"), delayed(5), delayed(5), delayed(5), delayed(5), delayed(5), delayed(5)]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 100);
    a.start_discovery();
    for n in 0..5 {
        let candidate = url().join(&format!("/candidate{n}")).unwrap();
        let mut response = a.get(&candidate, BodyKind::Stream).unwrap();
        assert_eq!(response.read(&mut [0]).unwrap(), 0);
    }
    assert_eq!(a.get(&url(), BodyKind::Stream).err().unwrap().kind(), io::ErrorKind::TimedOut);
    assert_eq!(s.requests().len(), 7);
}

#[test]
fn https_redirect_downgrade_stops_before_dns_and_dial() {
    let s = Script::new([redirect("/next"), redirect("http://cdn.example/final")]);
    let e = fetch(&s, BodyKind::Stream).unwrap_err();
    assert_eq!(e.get_ref().unwrap().downcast_ref(), Some(&UrlError::Downgrade));
    assert_eq!(*s.0.queries.borrow(), ["radio.example.", "radio.example."]);
    assert_eq!(s.0.dials.borrow().len(), 1);
    assert_eq!(s.requests().len(), 2);
}

#[test]
fn a_fresh_interface_snapshot_can_refuse_an_idle_connection() {
    let s = Script::new([ok(b"first")]);
    let limits = Mutex::default();
    let mut attempt = s.attempt(&limits, 2);
    let response = attempt.get(&url(), BodyKind::Playlist).unwrap();
    assert_eq!(response.into_bytes().unwrap(), b"first");
    s.0.local.borrow_mut().push(("8.8.8.1".parse().unwrap(), 24));
    let error = attempt.get(&url(), BodyKind::Playlist).err().unwrap();
    assert_eq!(error.get_ref().unwrap().downcast_ref(), Some(&UrlError::NonPublic));
    assert_eq!(s.requests().len(), 1);
    assert_eq!(s.0.dials.borrow().len(), 1);
}

#[test]
fn established_audio_can_continue_past_the_discovery_deadline() {
    let data = [b'x'; 1024];
    let s = Script::new([parts(&[
        (ZERO, b"HTTP/1.1 200 OK\r\nContent-Length: 5120\r\n\r\n"),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
        (sec(9), &data),
    ])]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 1);
    a.start_discovery();
    let start = s.now();
    let mut response = a.get(&url(), BodyKind::Stream).unwrap();
    response.read_exact(&mut [0; 1024]).unwrap();
    response.start_audio().unwrap();
    let mut rest = Vec::new();
    response.read_to_end(&mut rest).unwrap();
    assert_eq!(rest.len(), 4096);
    assert_eq!(s.now() - start, sec(45));
}

#[test]
fn a_reusable_socket_must_still_belong_to_the_new_dns_answer() {
    let s = Script::new([ok(b"1"), ok(b"2")]);
    s.0.answers
        .borrow_mut()
        .extend(["8.8.8.8", "1.1.1.1", "10.0.0.1"].map(|v| vec![v.parse().unwrap()]));
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 3);
    for expect in [b"1", b"2"] {
        assert_eq!(
            a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap(),
            expect
        );
    }
    assert!(a.get(&url(), BodyKind::M3u8).is_err());
    assert_eq!(s.0.dials.borrow().len(), 2);
    assert_eq!(
        s.0.dials.borrow()[1].socket_addr().ip().to_string(),
        "1.1.1.1"
    );
}

#[test]
fn nested_playlist_hls_reload_and_segments_share_quota_on_one_socket() {
    let manifest = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\ns.ts";
    let s = Script::new([
        redirect("/index.m3u"),
        ok(b"#EXTM3U\nchild.m3u8\n"),
        ok(manifest),
        ok(b"ts"),
        ok(manifest),
    ]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 5);
    let r = a.get(&url(), BodyKind::Playlist).unwrap();
    let base = r.url().clone();
    let entries = playlist::parse(&r.into_bytes().unwrap(), playlist::Format::M3u, 0).unwrap();
    let child = base.join(&entries[0]).unwrap();
    let media = a.get(&child, BodyKind::M3u8).unwrap().into_bytes().unwrap();
    let hls::Playlist::Media(m) = hls::parse(&media, 1).unwrap() else {
        panic!()
    };
    let seg = m.segments.first().unwrap();
    let segment = child.join(&seg.uri).unwrap();
    let kind = BodyKind::Segment {
        duration: seg.duration,
        target_duration: m.target_duration,
    };
    assert_eq!(a.get(&segment, kind).unwrap().into_bytes().unwrap(), b"ts");
    assert_eq!(
        a.get(&child, BodyKind::M3u8).unwrap().into_bytes().unwrap(),
        manifest
    );
    assert_eq!(a.requests_left(), 0);
    assert!(a.get(&segment, kind).is_err());
    assert_eq!(s.0.requests.borrow().len(), 5);
    assert_eq!(s.0.queries.borrow().len(), 5);
    assert_eq!(s.0.dials.borrow().len(), 1);
}

#[test]
fn header_count_line_length_and_aggregate_boundaries() {
    fn accept(fields: &str) -> bool {
        fetch(
            &Script::new([plain(format!("HTTP/1.1 200 OK\r\n{fields}\r\n"))]),
            BodyKind::Playlist,
        )
        .is_ok()
    }
    assert!(accept(&"x:\r\n".repeat(64)));
    assert!(!accept(&"x:\r\n".repeat(65)));
    let field = format!("x:{}\r\n", "a".repeat(HEADER_LINE - 2));
    assert!(accept(&field));
    assert!(!accept(&format!("x{field}")));
    let prefix = field.repeat(3);
    let last_len = HEAD_BYTES - "HTTP/1.1 200 OK\r\n".len() - prefix.len() - 6;
    let tail = format!("x:{}\r\n", "a".repeat(last_len));
    assert!(accept(&format!("{prefix}{tail}")));
    assert!(!accept(&format!("{prefix}x{tail}")));
    assert!(fetch(
        &Script::new([plain(format!(
            "HTTP/1.1 200 {}\r\n\r\n",
            "a".repeat(HEADER_LINE)
        ))]),
        BodyKind::Playlist
    )
    .is_err());
}

#[test]
fn chunk_size_extensions_trailers_and_truncated_frames() {
    fn stream(body: impl AsRef<[u8]>) -> io::Result<Vec<u8>> {
        let mut data = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
        data.extend(body.as_ref());
        fetch(&Script::new([plain(data)]), BodyKind::M3u8)
    }
    assert_eq!(
        stream(format!(
            "1;{}\r\na\r\n2\r\nbc\r\n0\r\nX-T: ok\r\n\r\n",
            "a".repeat(30)
        ))
        .unwrap(),
        b"abc"
    );
    for bad in [
        "1;extension-that-exceeds-32-bytes!\r\na\r\n0\r\n\r\n",
        "100001\r\n",
        "ffffffffffffffffffffffffffffffff\r\n",
        "+1\r\n",
        "-1\r\n",
        "1\r\na",
        "1\r\naX\r\n0\r\n\r\n",
        "2\r\na",
        "0\r\n",
        "0\r\nContent-Length: 1\r\n\r\n",
    ] {
        assert!(stream(bad).is_err(), "{bad:?}");
    }
    assert!(stream(format!("0\r\n{}\r\n", "X:\r\n".repeat(65))).is_err());
    let mut body = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n100000\r\n".to_vec();
    body.resize(body.len() + CHUNK_BYTES, b'x');
    body.extend(b"\r\n0\r\n\r\n");
    assert_eq!(
        fetch(
            &Script::new([plain(body)]),
            BodyKind::Segment {
                duration: sec(16),
                target_duration: sec(16)
            }
        )
        .unwrap()
        .len(),
        CHUNK_BYTES
    );
}

#[test]
fn reject_ambiguous_framing_invalid_status_and_early_eof() {
    for bad in [
        "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nx",
        "HTTP/1.1 200 OK\r\nContent-Length: 1\r\nContent-Length: 0\r\n\r\n",
        "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 0\r\n\r\n",
        "HTTP/1.1 200 OK\r\nContent-Length: +0\r\n\r\n",
        "HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip,chunked\r\n\r\n",
        "HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n",
        "HTTP/1.1 200 OK\r\n Bad: folded\r\n\r\n",
        "HTTP/1.1 200 OK\r\nX: a\0b\r\n\r\n",
        "ICY 404 Nope\r\n\r\n",
        "HTTP/2 200 OK\r\n\r\n",
        "HTTP/1.1 abc\r\n\r\n",
        "HTTP/1.1 200 OK\n\n",
        "HTTP/1.1 404 Missing\r\n\r\n",
        "HTTP/1.1 303 See Other\r\n\r\n",
    ] {
        assert!(
            fetch(&Script::new([plain(bad)]), BodyKind::Playlist).is_err(),
            "{bad:?}"
        );
    }
}

#[test]
fn no_reuse_after_partial_body_close_extra_bytes_or_framing_failure() {
    for (first, read_all) in [
        (ok(b"partial"), false),
        (plain("HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n"), true),
        (
            plain("HTTP/1.1 200 OK\r\nConnection: keep-alive, close\r\nContent-Length: 0\r\n\r\n"),
            true,
        ),
        (
            plain("HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\nsurplus"),
            true,
        ),
        (plain("HTTP/1.1 200 OK\r\n\r\nbody"), true),
    ] {
        let s = Script::new([first, ok(b"fresh")]);
        let limits = Mutex::default();
        let mut a = s.attempt(&limits, 2);
        let r = a.get(&url(), BodyKind::Playlist).unwrap();
        if read_all {
            r.into_bytes().unwrap();
        } else {
            drop(r);
        }
        assert_eq!(
            a.get(&url(), BodyKind::Playlist)
                .unwrap()
                .into_bytes()
                .unwrap(),
            b"fresh"
        );
        assert_eq!(s.0.dials.borrow().len(), 2);
    }
    let s = Script::new([
        plain("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nnothex\r\n"),
        ok(b"fresh"),
    ]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 2);
    let mut r = a.get(&url(), BodyKind::Playlist).unwrap();
    assert!(r.read(&mut [0; 1]).is_err());
    assert!(r.read(&mut [0; 1]).is_err());
    drop(r);
    s.wait_until(s.now() + sec(2));
    assert_eq!(
        a.get(&url(), BodyKind::Playlist)
            .unwrap()
            .into_bytes()
            .unwrap(),
        b"fresh"
    );
    assert_eq!(s.0.dials.borrow().len(), 2);
}

#[test]
fn body_caps_apply_to_content_length_eof_and_cumulative_chunks() {
    for (kind, cap) in [
        (BodyKind::Playlist, playlist::MAX_PLAYLIST_BYTES),
        (BodyKind::M3u8, playlist::MAX_M3U8_BYTES),
        (
            BodyKind::Segment {
                duration: sec(64),
                target_duration: sec(60),
            },
            SEGMENT_BYTES,
        ),
    ] {
        assert_eq!(
            fetch(&Script::new([ok(&vec![0; cap])]), kind)
                .unwrap()
                .len(),
            cap
        );
        let head = format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", cap + 1);
        assert!(fetch(&Script::new([plain(head)]), kind).is_err());
        let mut eof = b"HTTP/1.0 200 OK\r\n\r\n".to_vec();
        eof.resize(eof.len() + cap + 1, b'a');
        assert!(fetch(&Script::new([plain(eof)]), kind).is_err());
    }
    let mut body = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10000\r\n".to_vec();
    body.resize(body.len() + 65536, b'a');
    body.extend(b"\r\n1\r\nx\r\n0\r\n\r\n");
    assert!(fetch(&Script::new([plain(body)]), BodyKind::Playlist).is_err());
    for (value, success) in [
        ("65536", true),
        ("65537", false),
        ("0", false),
        ("-1", false),
    ] {
        assert_eq!(
            fetch(
                &Script::new([plain(format!("ICY 200 OK\r\nicy-metaint: {value}\r\n\r\n"))]),
                BodyKind::Stream
            )
            .is_ok(),
            success
        );
    }
}

#[test]
fn phase_deadlines_bound_connect_tls_write_and_first_byte() {
    for phase in ["connect", "tls", "write", "first"] {
        let s = Script::new([parts(&[(
            if phase == "first" { sec(8) } else { ZERO },
            b"HTTP/1.1 200 OK\r\n\r\n",
        )])]);
        match phase {
            "connect" => s.0.connect_time.set(sec(5)),
            "tls" => s.0.tls_time.set(sec(5)),
            "write" => s.0.write_time.set(sec(5)),
            _ => {}
        }
        assert_eq!(
            fetch(&s, BodyKind::Stream).unwrap_err().kind(),
            io::ErrorKind::TimedOut,
            "{phase}"
        );
    }
    let s = Script::new([parts(&[(sec(7), b"HTTP/1.1 200 OK\r\n\r\n")])]);
    s.0.connect_time.set(sec(4));
    s.0.tls_time.set(sec(4));
    s.0.write_time.set(sec(4));
    assert!(fetch(&s, BodyKind::Stream).is_ok());
}

#[test]
fn slowloris_cannot_extend_headers_body_chunk_lines_or_trailers() {
    let head = b"HTTP/1.1 200 OK\r\n";
    let chunk = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n";
    for reply in [
        parts(&[(ZERO, head), (sec(6), b"X:"), (sec(5), b"a\r\n\r\n")]),
        parts(&[
            (ZERO, b"ICY 200 OK\r\n\r\n"),
            (sec(6), b"a"),
            (sec(5), b"b"),
        ]),
        parts(&[
            (ZERO, chunk),
            (sec(6), b"1"),
            (sec(5), b"\r\nx\r\n0\r\n\r\n"),
        ]),
        parts(&[(ZERO, chunk), (sec(6), b"0\r\nX:"), (sec(5), b"a\r\n\r\n")]),
    ] {
        assert_eq!(
            fetch(&Script::new([reply]), BodyKind::Stream)
                .unwrap_err()
                .kind(),
            io::ErrorKind::TimedOut
        );
    }
    let s = Script::new([parts(&[
        (ZERO, b"ICY 200 OK\r\n\r\n"),
        (sec(9), &[1; 1024]),
        (sec(9), &[1; 1024]),
    ])]);
    assert_eq!(fetch(&s, BodyKind::Stream).unwrap().len(), 2048);
}

#[test]
fn read_rate_caps_direct_audio_and_paces_hls_across_requests() {
    let s = Script::new([ok(&vec![0; BYTES_PER_SEC * 8 + 1])]);
    assert!(fetch(&s, BodyKind::Stream).is_err());
    let block = vec![0; BYTES_PER_SEC];
    let s = Script::new([parts(&[
        (ZERO, b"ICY 200 OK\r\n\r\n"),
        (ZERO, &block),
        (sec(1), &block),
    ])]);
    assert_eq!(
        fetch(&s, BodyKind::Stream).unwrap().len(),
        2 * BYTES_PER_SEC
    );
    let kind = BodyKind::Segment {
        duration: sec(1),
        target_duration: sec(1),
    };
    assert!(fetch(&Script::new([ok(&vec![0; BYTES_PER_SEC + 1])]), kind).is_err());
    let s = Script::new((0..9).map(|_| ok(&block)));
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 9);
    let start = s.now();
    for _ in 0..9 {
        assert_eq!(
            a.get(&url(), kind).unwrap().into_bytes().unwrap().len(),
            BYTES_PER_SEC
        );
    }
    assert_eq!(s.now() - start, sec(1));
    assert_eq!(s.0.dials.borrow().len(), 1);
}

#[test]
fn segment_deadline_includes_connection_redirect_and_body() {
    let kind = BodyKind::Segment {
        duration: sec(4),
        target_duration: sec(4),
    };
    let s = Script::new([
        redirect("/new"),
        parts(&[
            (sec(2), b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\n"),
            (sec(2), b"x"),
        ]),
    ]);
    s.0.connect_time.set(sec(2));
    s.0.tls_time.set(sec(2));
    assert_eq!(fetch(&s, kind).unwrap_err().kind(), io::ErrorKind::TimedOut);
    for target_duration in [ZERO, sec(61)] {
        assert!(fetch(
            &Script::new([ok(b"x")]),
            BodyKind::Segment {
                duration: sec(1),
                target_duration
            }
        )
        .is_err());
    }
}

#[test]
fn global_slots_spacing_and_rolling_connect_limit_span_attempts() {
    let limits = Mutex::default();
    let s = Script::new((0..23).map(|_| plain("HTTP/1.0 200 OK\r\n\r\nx")));
    let mut a = s.attempt(&limits, 100);
    let mut b = s.attempt(&limits, 100);
    let c = s.attempt(&limits, 100);
    assert!(Attempt::with_limits(s.clone(), s.clone(), 100, &limits, Arc::default()).is_err());
    drop(c);
    let start = s.now();
    for _ in 0..10 {
        for attempt in [&mut a, &mut b] {
            attempt
                .get(&url(), BodyKind::Playlist)
                .unwrap()
                .into_bytes()
                .unwrap();
        }
    }
    assert_eq!(s.now() - start, sec(38));
    assert_eq!(s.0.dials.borrow().len(), 20);
    assert!(b.get(&url(), BodyKind::Playlist).is_err());
    s.wait_until(start + sec(60));
    assert!(a
        .get(&url(), BodyKind::Playlist)
        .unwrap()
        .into_bytes()
        .is_ok());
    assert_eq!(s.0.dials.borrow().len(), 21);
}

#[test]
fn exponential_backoff_and_bad_url_expiry_survive_a_new_attempt() {
    let limits = Mutex::default();
    let s = Script::new(
        (0..12)
            .map(|_| plain("HTTP/1.1 503 Busy\r\n\r\n"))
            .chain([ok(b"ok"), ok(b"ok")]),
    );
    let mut a = s.attempt(&limits, 100);
    for i in 0..12 {
        let start = s.now();
        assert!(a.get(&url(), BodyKind::Playlist).is_err());
        let dials = s.0.dials.borrow().len();
        let delay = (2 << i).min(300);
        s.wait_until(start + sec(delay - 1));
        assert!(a.get(&url(), BodyKind::Playlist).is_err());
        assert_eq!(dials, s.0.dials.borrow().len());
        s.wait_until(start + sec(delay));
    }
    assert!(a
        .get(&url(), BodyKind::Playlist)
        .unwrap()
        .into_bytes()
        .is_ok());
    a.mark_decoder_failure(&url());
    drop(a);
    let mut b = s.attempt(&limits, 2);
    s.wait_until(s.now() + sec(3599));
    assert!(b.get(&url(), BodyKind::Playlist).is_err());
    s.wait_until(s.now() + sec(1));
    assert!(b
        .get(&url(), BodyKind::Playlist)
        .unwrap()
        .into_bytes()
        .is_ok());
}

#[test]
#[ignore = "contacts a public HTTPS station; opt-in manual probe"]
fn public_https_audio() -> io::Result<()> {
    let station = StreamUrl::parse("https://ice1.somafm.com/groovesalad-128-mp3")
        .map_err(io::Error::other)?;
    let mut attempt = Attempt::new(6)?;
    let mut response = attempt.get(&station, BodyKind::Stream)?;
    let mut prefix = [0; 4096];
    response.read_exact(&mut prefix)?;
    assert_eq!(
        crate::stream::sniff::sniff(&prefix),
        crate::stream::sniff::Format::Mp3
    );
    Ok(())
}

#[test]
fn stale_keep_alive_get_is_rechecked_charged_and_retried_once() {
    let s = Script::new([ok(b"first"), plain(""), ok(b"next")]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 3);
    for expected in [b"first".as_slice(), b"next"] {
        assert_eq!(
            a.get(&url(), BodyKind::Playlist)
                .unwrap()
                .into_bytes()
                .unwrap(),
            expected
        );
    }
    assert_eq!(s.0.dials.borrow().len(), 2);
    assert_eq!(s.0.queries.borrow().len(), 3);
    assert_eq!(a.requests_left(), 0);

    let s = Script::new([ok(b"first"), plain("")]);
    s.0.answers
        .borrow_mut()
        .extend(["8.8.8.8", "8.8.8.8", "10.1.2.3"].map(|ip| vec![ip.parse().unwrap()]));
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 3);
    a.get(&url(), BodyKind::Playlist)
        .unwrap()
        .into_bytes()
        .unwrap();
    assert!(a.get(&url(), BodyKind::Playlist).is_err());
    assert_eq!(s.0.dials.borrow().len(), 1);
    assert_eq!(s.0.queries.borrow().len(), 3);
}

#[test]
fn quota_reserves_before_initial_request_and_redirect_resolution() {
    for quota in [0, 1] {
        let s = Script::new([redirect("/another")]);
        let limits = Mutex::default();
        let mut a = s.attempt(&limits, quota);
        assert!(a.get(&url(), BodyKind::Playlist).is_err());
        assert_eq!(s.0.queries.borrow().len(), quota as usize);
        assert_eq!(s.0.requests.borrow().len(), quota as usize);
    }
}

#[test]
fn chunked_hls_response_reuses_only_after_its_trailers() {
    let s = Script::new([plain("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nx\r\n0\r\nX-End: yes\r\n\r\n"),ok(b"y")]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 2);
    for expected in [b"x", b"y"] {
        assert_eq!(
            a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap(),
            expected
        );
    }
    assert_eq!(s.0.dials.borrow().len(), 1);
}

#[test]
fn decoder_metadata_caps_bound_s4_buffers() {
    for (rate, channels, ok) in [
        (7999, 2, false),
        (8000, 1, true),
        (96_000, 8, true),
        (96_001, 2, false),
        (44_100, 0, false),
        (44_100, 9, false),
    ] {
        assert_eq!(check_decoder_format(rate, channels).is_ok(), ok);
    }
}

#[test]
fn verified_tls_uses_checked_dns_sni_and_stops_on_a_fatal_alert() {
    use std::io::Write;
    struct Peer {
        written: Vec<u8>,
        alert: Cursor<[u8; 7]>,
    }
    impl Read for Peer {
        fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
            self.alert.read(out)
        }
    }
    impl Write for Peer {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            self.written.extend_from_slice(bytes);
            Ok(bytes.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let script = Script::new([]);
    let target = url().check(&script).unwrap();
    let mut peer = Peer {
        written: Vec::new(),
        alert: Cursor::new([21, 3, 3, 0, 2, 2, 40]),
    };
    let transport = TcpTransport::new().unwrap();
    assert!(transport.handshake(&target, &mut peer).is_err());
    // Decode the actual ring-backed ClientHello without a server key or socket.
    let mut server = rustls::server::Acceptor::default();
    server.read_tls(&mut peer.written.as_slice()).unwrap();
    let hello = server.accept().unwrap().unwrap();
    assert_eq!(hello.client_hello().server_name(), Some("radio.example"));
}

#[test]
fn sniffed_playlist_counts_prefix_and_finishes_the_original_get() {
    use crate::stream::sniff;
    for n in [
        playlist::MAX_PLAYLIST_BYTES,
        playlist::MAX_PLAYLIST_BYTES + 1,
    ] {
        let mut data = b"#EXTM3U\n".to_vec();
        data.resize(n, b'x');
        let s = Script::new([ok(&data)]);
        let limits = Mutex::default();
        let mut a = s.attempt(&limits, 1);
        let mut r = a.get(&url(), BodyKind::Stream).unwrap();
        let mut prefix = vec![0; 8];
        r.read_exact(&mut prefix).unwrap();
        assert_eq!(sniff::sniff(&prefix), sniff::Format::M3u);
        let result = r.into_playlist(playlist::Format::M3u, prefix);
        if n == playlist::MAX_PLAYLIST_BYTES {
            assert_eq!(result.unwrap(), data);
        } else {
            assert!(result.is_err());
        }
        assert_eq!(s.0.requests.borrow().len(), 1);
    }
}

#[test]
fn review_cross_host_hls_reuses_wires_for_ten_minutes() {
    let s = Script::new((0..150).flat_map(|_| [ok(b"#EXTM3U"), ok(b"ts")]));
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 300);
    let playlist = StreamUrl::parse("https://a.example/live.m3u8").unwrap();
    let segment = StreamUrl::parse("https://cdn.example/seg.ts").unwrap();
    let kind = BodyKind::Segment {
        duration: sec(4),
        target_duration: sec(4),
    };
    let start = s.now();
    for _ in 0..150 {
        assert_eq!(
            a.get(&playlist, BodyKind::M3u8)
                .unwrap()
                .into_bytes()
                .unwrap(),
            b"#EXTM3U"
        );
        assert_eq!(a.get(&segment, kind).unwrap().into_bytes().unwrap(), b"ts");
        s.wait_until(s.now() + sec(4));
    }
    assert_eq!(s.now() - start, sec(600));
    assert_eq!(s.0.dials.borrow().len(), 2);
    assert_eq!(s.0.queries.borrow().len(), 300);
}

#[test]
fn hls_dials_leave_budget_for_other_slots_and_expire_after_a_minute() {
    let s = Script::new((0..10).map(|_| plain("HTTP/1.0 200 OK\r\n\r\nx")));
    let limits = Mutex::default();
    let slot_id = Arc::new(());
    let reconnect = || {
        Attempt::with_limits(
            s.clone(),
            s.clone(),
            9,
            &limits,
            Arc::new(Cancel::for_slot(slot_id.clone())),
        )
        .unwrap()
    };
    let mut a = reconnect();
    let start = s.now();
    for _ in 0..6 {
        a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap();
    }
    assert_eq!(
        a.get(&url(), BodyKind::M3u8).err().unwrap().kind(),
        io::ErrorKind::WouldBlock
    );
    a.slot.cancel.stop();
    drop(a);
    let mut a = reconnect();
    assert_eq!(
        a.get(&url(), BodyKind::M3u8).err().unwrap().kind(),
        io::ErrorKind::WouldBlock
    );
    let mut b = s.attempt(&limits, 1);
    let mut c = s.attempt(&limits, 1);
    for other in [&mut b, &mut c] {
        assert_eq!(
            other
                .get(&url(), BodyKind::M3u8)
                .unwrap()
                .into_bytes()
                .unwrap(),
            b"x"
        );
    }
    s.wait_until(start + sec(60));
    assert_eq!(
        a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap(),
        b"x"
    );
    assert_eq!(s.0.dials.borrow().len(), 9);
}

#[test]
fn idle_wires_evict_the_least_recently_used_origin() {
    let s = Script::new((0..8).map(|_| ok(b"x")));
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 8);
    for host in ["a", "b", "c", "d", "a", "e", "a", "b"] {
        let url = StreamUrl::parse(&format!("https://{host}.example/file")).unwrap();
        a.get(&url, BodyKind::Playlist)
            .unwrap()
            .into_bytes()
            .unwrap();
    }
    assert_eq!(
        *s.0.names.borrow(),
        [
            "a.example",
            "b.example",
            "c.example",
            "d.example",
            "e.example",
            "b.example"
        ]
    );
}

#[test]
fn review_fast_start_burst_is_accepted() {
    let burst = vec![0; 96 * 1024];
    for kib in [16, 32, 40] {
        let tick = vec![0; kib * 1024];
        let mut pieces: Vec<(Duration, &[u8])> =
            vec![(ZERO, b"ICY 200 OK\r\n\r\n"), (ZERO, &burst)];
        pieces.extend(std::iter::repeat_n((sec(1), tick.as_slice()), 10));
        assert_eq!(
            fetch(&Script::new([parts(&pieces)]), BodyKind::Stream)
                .unwrap()
                .len(),
            burst.len() + 10 * tick.len()
        );
    }
}

#[test]
fn sniffed_codec_sets_sustained_rate_even_with_misleading_mime() {
    for (prefix, kib, accepted) in [
        (b"fLaC".as_slice(), 192, true),
        (b"fLaC", 224, false),
        (b"ID3", 64, true),
        (b"ID3", 96, false),
    ] {
        let mime = if prefix == b"fLaC" {
            "audio/mpeg"
        } else {
            "audio/flac"
        };
        let header = format!("HTTP/1.0 200 OK\r\nContent-Type: {mime}\r\n\r\n");
        let tick = vec![0; kib * 1024];
        let mut pieces = vec![
            (ZERO, header.as_bytes()),
            (ZERO, &prefix[..1]),
            (ZERO, &prefix[1..]),
        ];
        pieces.extend(std::iter::repeat_n((sec(1), tick.as_slice()), 20));
        let result = fetch(&Script::new([parts(&pieces)]), BodyKind::Stream);
        if accepted {
            assert_eq!(result.unwrap().len(), 20 * tick.len() + prefix.len());
        } else {
            assert_eq!(result.unwrap_err().kind(), io::ErrorKind::InvalidData);
        }
    }
}

#[test]
fn decoder_failure_bans_requested_and_tokenized_redirect_urls() {
    let s = Script::new([redirect("https://cdn.example/live?token=old"), ok(b"x")]);
    let limits = Mutex::default();
    let mut a = s.attempt(&limits, 2);
    let r = a.get(&url(), BodyKind::Stream).unwrap();
    let requested = r.requested_url().clone();
    let final_url = r.url().clone();
    assert_eq!(requested, url());
    assert_ne!(final_url, requested);
    drop(r);
    a.mark_decoder_failure(&final_url);
    let mut b = s.attempt(&limits, 2);
    for banned in [requested, final_url] {
        assert_eq!(
            b.get(&banned, BodyKind::Stream).err().unwrap().to_string(),
            "recent decoder failure"
        );
    }
    assert_eq!(s.0.queries.borrow().len(), 2);
}

#[test]
fn rapid_retune_keeps_admission_while_old_dns_is_stalled() {
    use crate::stream::slot::Slot as MixerSlot;
    use std::{sync::mpsc, thread};

    struct StalledDns(mpsc::Sender<()>, mpsc::Receiver<()>);
    impl Resolver for StalledDns {
        fn local_addresses(&self, _: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
            Ok(())
        }

        fn resolve(
            &self,
            _: &str,
            _: Instant,
            report: &mut dyn FnMut(IpAddr),
        ) -> Result<(), UrlError> {
            self.0.send(()).unwrap();
            self.1.recv_timeout(sec(3)).unwrap();
            report("8.8.8.8".parse().unwrap());
            Ok(())
        }
    }
    static LIMITS: std::sync::LazyLock<Mutex<Limits>> = std::sync::LazyLock::new(Mutex::default);
    let mut slot = MixerSlot::default();
    let mut another = MixerSlot::default();
    let other = Script::new([]);
    let _a = other.attempt(&LIMITS, 1);
    let _b = other.attempt(&LIMITS, 1);
    let (ready, started) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let (finished, done) = mpsc::channel();
    slot.spawn_with_limits(
        "stalled fixture".into(),
        move |worker| {
            let script = Script::new([]);
            let mut a = worker
                .http_attempt_with(script.clone(), StalledDns(ready, wait), 2)
                .unwrap();
            let error = a.get(&url(), BodyKind::Stream).err().unwrap();
            assert_eq!(error.kind(), io::ErrorKind::ConnectionAborted);
            assert!(script.0.dials.borrow().is_empty());
            finished.send(()).unwrap();
        },
        &LIMITS,
    ).unwrap();
    started.recv_timeout(sec(2)).unwrap();
    let old_tap = slot.tap().unwrap();
    slot.stop();
    for _ in 0..8 {
        for pending in [&mut slot, &mut another] {
            let result = pending.spawn_with_limits("must wait".into(), |_| panic!("extra worker"), &LIMITS);
            assert_eq!(result.unwrap_err().kind(), io::ErrorKind::WouldBlock);
            assert!(pending.tap().is_none());
        }
    }
    assert_eq!(old_tap.try_status().unwrap().buffered_frames, 0);
    release.send(()).unwrap();
    done.recv_timeout(sec(2)).unwrap();
    let (replacement, ran) = mpsc::channel();
    let end = Instant::now() + sec(2);
    while let Err(e) = slot.spawn_with_limits("replacement".into(), {
        let replacement = replacement.clone();
        move |_| replacement.send(()).unwrap()
    }, &LIMITS) {
        assert_eq!(e.kind(), io::ErrorKind::WouldBlock);
        assert!(Instant::now() < end);
        thread::yield_now();
    }
    ran.recv_timeout(sec(2)).unwrap();
}

fn xs(state: &mut u64) -> u64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    *state
}

#[test]
fn review_fuzz_head_and_framing_no_panic() {
    let seeds: [&[u8]; 6] = [
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5;x=y\r\nhello\r\n0\r\nX: y\r\n\r\n",
        b"ICY 200 OK\r\nicy-metaint: 16\r\n\r\n0123456789abcdef",
        b"HTTP/1.0 302 Found\r\nLocation: /x\r\nConnection: keep-alive\r\nContent-Length: 0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nFFFFFFFFFFFFFFFFFFFF\r\n",
        b"HTTP/1.1 200 OK\r\n\r\nabc",
    ];
    let alphabet = b"\r\n :;0123456789abcdefABCDEF\t\x00\x7fHTTP/1.ICYchunked-Length";
    let mut st = 0x1234_5678_9abc_def1u64;
    let mut parsed = 0u64;
    for _ in 0..200_000 {
        let mut b = seeds[(xs(&mut st) % 6) as usize].to_vec();
        let edits = xs(&mut st) % 6;
        for _ in 0..edits {
            let pos = if b.is_empty() {
                0
            } else {
                (xs(&mut st) as usize) % b.len()
            };
            match xs(&mut st) % 4 {
                0 => {
                    if !b.is_empty() {
                        b[pos] = alphabet[(xs(&mut st) as usize) % alphabet.len()];
                    }
                }
                1 => b.insert(pos, alphabet[(xs(&mut st) as usize) % alphabet.len()]),
                2 => {
                    if !b.is_empty() {
                        b.remove(pos);
                    }
                }
                _ => {
                    let n = (xs(&mut st) % 64) as usize;
                    b.splice(pos..pos, std::iter::repeat_n(b'a', n));
                }
            }
        }
        let mut input = std::io::BufReader::with_capacity(7, Cursor::new(b));
        if let Ok(h) = framing::head(&mut input) {
            parsed += 1;
            let mut f = if h.chunked {
                Framing::Chunk {
                    left: 0,
                    needs_crlf: false,
                }
            } else if let Some(n) = h.length {
                Framing::Length(n)
            } else {
                Framing::Eof
            };
            let mut out = [0u8; 13];
            for _ in 0..64 {
                match f.read(&mut input, &mut out, Some(1000)) {
                    Ok((_, true)) | Err(_) => break,
                    Ok((0, false)) if matches!(f, Framing::Eof) => break,
                    _ => {}
                }
            }
        }
    }
    assert!(parsed > 0 && parsed < 200_000);
}

#[test]
fn cancellation_interrupts_host_spacing_before_another_dial() {
    let limits = Mutex::default();
    let s = Script::new([plain("HTTP/1.0 200 OK\r\n\r\nx")]);
    let mut a = s.attempt(&limits, 2);
    a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap();
    let start = s.now();
    s.0.cancel_during_wait.replace(Some(a.slot.cancel.clone()));
    assert_eq!(
        a.get(&url(), BodyKind::M3u8).err().unwrap().kind(),
        io::ErrorKind::ConnectionAborted
    );
    assert!(s.now() - start < sec(2));
    assert_eq!(s.0.dials.borrow().len(), 1);
}

#[test]
fn flac_sniff_spans_icy_metadata_and_audio_reads() {
    let mut probe = RateProbe::new(Some(2));
    assert_eq!(probe.flac(b"f"), None);
    assert_eq!(probe.flac(b"L\x01StreamTitle='x';"), None);
    assert_eq!(probe.flac(b"aC"), Some(true));
}

#[test]
fn poisoned_limits_still_enforce_the_slot_cap() {
    let limits = Mutex::default();
    let _ = std::panic::catch_unwind(|| {
        let _guard = limits.lock().unwrap();
        panic!("synthetic limits poison");
    });
    let s = Script::new([]);
    let attempts: Vec<_> = (0..3).map(|_| s.attempt(&limits, 1)).collect();
    let fourth = Attempt::with_limits(s.clone(), s.clone(), 1, &limits, Arc::default());
    assert_eq!(fourth.err().unwrap().kind(), io::ErrorKind::WouldBlock);
    drop(attempts);
    let _replacement = s.attempt(&limits, 1);
}

#[test]
fn every_wire_request_is_charged_to_the_host_across_slots_and_reopens() {
    // redirect hops on one reused socket (no dial, so no dial spacing) each count, and a second attempt on the same
    // limits (another slot, or this one reopened) shares the host's rolling minute
    let s = Script::new([redirect("/b"), redirect("/c"), ok(b"x"), ok(b"y"), ok(b"z")]);
    let limits = Mutex::default();
    let t0 = s.now();
    let mut a = s.attempt(&limits, 100);
    a.set_request_ceiling(3);
    assert_eq!(a.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap(), b"x");
    assert_eq!(s.0.dials.borrow().len(), 1, "the hops reused the socket");
    assert!(s.now() < t0 + sec(60), "three requests: within the ceiling, no wait");
    drop(a);
    s.wait_until(t0 + sec(35));
    let mut b = s.attempt(&limits, 100);
    b.set_request_ceiling(3);
    assert_eq!(b.get(&url(), BodyKind::M3u8).unwrap().into_bytes().unwrap(), b"y");
    assert!(s.now() >= t0 + sec(60), "the fourth waited for the first to leave the minute");
    // a request whose deadline comes before the budget frees is refused, not sent
    let mut c = s.attempt(&limits, 100);
    c.set_request_ceiling(1);
    let seg = BodyKind::Segment { duration: sec(1), target_duration: sec(1) };
    assert_eq!(c.get(&url(), seg).err().map(|e| e.kind()), Some(io::ErrorKind::TimedOut));
    assert_eq!(s.0.requests.borrow().len(), 4, "the refused one was never written");
}
