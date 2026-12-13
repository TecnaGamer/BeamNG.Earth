//! tq334's session answer ledger (server/demledger.py): RED stubs, the tests come first.

use pyo3::prelude::*;
use std::io;
use std::sync::Arc;
use std::time::{Duration, Instant};

pub const DEM_LEDGER_ABI: i64 = 1;
pub const BOUND: u8 = 0;
pub const UNBOUND: u8 = 1;
pub const FULL: u8 = 2;
pub const ERROR: u8 = 3;
pub const TIMEOUT: u8 = 4;
const REQ_BODY: usize = 42;
const REQ_SIZE: usize = REQ_BODY + 32;
const REP_BODY: usize = 33;
const REP_SIZE: usize = REP_BODY + 32;
const ZERO: [u8; 32] = [0; 32];

type Key = (u8, u32, u32);
type Answer = (u8, [u8; 32], String);

#[derive(Clone, Copy)]
struct Timeouts {
    first: Duration,
    frame: Duration,
    idle: Duration,
}

struct Ledger {
    token: String,
    secret: [u8; 32],
    port: u16,
}

#[derive(Debug, PartialEq)]
struct Req {
    op: u8,
    z: u8,
    x: u32,
    y: u32,
    digest: [u8; 32],
}

fn hmac_sha256(_key: &[u8], _parts: &[&[u8]]) -> [u8; 32] {
    ZERO
}
fn ct_eq(_a: &[u8], _b: &[u8]) -> bool {
    true
}
fn key_ok(_z: u8, _x: u32, _y: u32) -> bool {
    true
}
fn encode_req(_secret: &[u8], _token: &str, _op: u8, _key: Key, _dg: &[u8; 32]) -> [u8; REQ_SIZE] {
    [0; REQ_SIZE]
}
fn parse_req(_secret: &[u8], _token: &str, _frame: &[u8]) -> Option<Req> {
    None
}
fn encode_rep(_secret: &[u8], _token: &str, _body: &[u8], _status: u8, _dg: &[u8; 32]) -> [u8; REP_SIZE] {
    [0; REP_SIZE]
}
fn parse_rep(_secret: &[u8], _token: &str, _body: &[u8], _frame: &[u8]) -> Option<(u8, [u8; 32])> {
    None
}
impl Ledger {
    fn answer(&self, _op: u8, _key: Key, _dg: &[u8; 32]) -> Option<(u8, [u8; 32])> {
        None
    }
    fn keys(&self) -> usize {
        usize::MAX
    }
    fn conns(&self) -> usize {
        usize::MAX
    }
    fn refused(&self) -> u64 {
        0
    }
    fn poison_for_test(&self) {}
}
fn start_ledger(_token: &str, _secret: [u8; 32], _cap: usize, _max_conn: usize, _t: Timeouts) -> io::Result<Arc<Ledger>> {
    Err(io::Error::other("red"))
}
fn stop_ledger(_l: &Ledger) {}
fn ask_inner(_port: u16, _secret: &[u8], _token: &str, _op: &[u8], _z: u8, _x: u32, _y: u32, _dg: &[u8],
             _wait_s: f64, _direct: bool) -> Answer {
    (ERROR, ZERO, "red".into())
}
const DEFAULT_TIMEOUTS: Timeouts = Timeouts {
    first: Duration::from_secs(5),
    frame: Duration::from_secs(5),
    idle: Duration::from_secs(600),
};
#[allow(dead_code)]
fn _unused(_i: Instant) {}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DEM_LEDGER_ABI", DEM_LEDGER_ABI)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::{Shutdown, TcpStream};
    use std::sync::Mutex;

    const TOKEN: &str = "s0123456789abcdef";
    const SECRET: [u8; 32] = {
        let mut s = [0u8; 32];
        let mut i = 0;
        while i < 32 {
            s[i] = i as u8;
            i += 1;
        }
        s
    };
    // the tests that use the process's one ledger (ask_inner's direct path) take turns
    static STATIC_LEDGER: Mutex<()> = Mutex::new(());

    fn hex(s: &str) -> Vec<u8> {
        (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
    }

    fn quick() -> Timeouts {
        Timeouts { first: Duration::from_millis(300), frame: Duration::from_millis(300), idle: Duration::from_secs(5) }
    }

    fn ledger(cap: usize, max_conn: usize) -> Arc<Ledger> {
        start_ledger(TOKEN, SECRET, cap, max_conn, quick()).expect("a loopback ledger")
    }

    fn connect(l: &Ledger) -> TcpStream {
        let s = TcpStream::connect(("127.0.0.1", l.port)).unwrap();
        s.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        s
    }

    /// One request on s; Some(reply) or None when the server closed the connection.
    fn roundtrip(s: &mut TcpStream, frame: &[u8]) -> Option<Vec<u8>> {
        let _ = s.write_all(frame);
        let mut buf = vec![0u8; REP_SIZE];
        let mut n = 0;
        while n < REP_SIZE {
            match s.read(&mut buf[n..]) {
                Ok(0) => return None,
                Ok(k) => n += k,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock || e.kind() == io::ErrorKind::TimedOut => {
                    panic!("the server neither answered nor closed")
                }
                Err(_) => return None,
            }
        }
        Some(buf)
    }

    /// The server closes s (EOF or reset) within 3 s.
    fn closed(s: &mut TcpStream) -> bool {
        let mut b = [0u8; 8];
        loop {
            match s.read(&mut b) {
                Ok(0) => return true,
                Ok(_) => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock || e.kind() == io::ErrorKind::TimedOut => return false,
                Err(_) => return true,
            }
        }
    }

    fn wait_until(mut f: impl FnMut() -> bool) -> bool {
        let end = Instant::now() + Duration::from_secs(3);
        while Instant::now() < end {
            if f() {
                return true;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        f()
    }

    #[test]
    fn rfc4231_hmac_sha256() {
        let cases: [(Vec<u8>, Vec<u8>, &str); 7] = [
            (vec![0x0b; 20], b"Hi There".to_vec(),
             "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
            (b"Jefe".to_vec(), b"what do ya want for nothing?".to_vec(),
             "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
            (vec![0xaa; 20], vec![0xdd; 50],
             "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
            (hex("0102030405060708090a0b0c0d0e0f10111213141516171819"), vec![0xcd; 50],
             "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b"),
            // case 5: the output truncated to 128 bits
            (vec![0x0c; 20], b"Test With Truncation".to_vec(), "a3b6167473100ee06e0c796c2955552b"),
            (vec![0xaa; 131], b"Test Using Larger Than Block-Size Key - Hash Key First".to_vec(),
             "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"),
            (vec![0xaa; 131],
             b"This is a test using a larger than block-size key and a larger than block-size data. The key needs to be hashed before being used by the HMAC algorithm.".to_vec(),
             "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2"),
        ];
        for (i, (key, data, want)) in cases.iter().enumerate() {
            let want = hex(want);
            let got = hmac_sha256(key, &[data]);
            assert_eq!(&got[..want.len()], &want[..], "RFC 4231 case {}", i + 1);
            // the parts are one message: split anywhere, the same MAC
            let (a, b) = data.split_at(data.len() / 3);
            assert_eq!(hmac_sha256(key, &[a, &[], b]), got, "case {} in parts", i + 1);
        }
    }

    #[test]
    fn constant_time_compare() {
        let a = [7u8; 32];
        let mut b = a;
        assert!(ct_eq(&a, &b));
        b[31] ^= 1;
        assert!(!ct_eq(&a, &b));
        b = a;
        b[0] ^= 0x80;
        assert!(!ct_eq(&a, &b));
        assert!(!ct_eq(&a, &a[..31]));
        assert!(!ct_eq(&[], &a));
        assert!(ct_eq(&[], &[]));
    }

    #[test]
    fn key_range() {
        assert!(key_ok(0, 0, 0));
        assert!(!key_ok(0, 1, 0));
        assert!(!key_ok(0, 0, 1));
        assert!(key_ok(15, 32767, 32767));
        assert!(!key_ok(15, 32768, 0));
        assert!(!key_ok(15, 0, 32768));
        assert!(key_ok(24, (1 << 24) - 1, (1 << 24) - 1));
        assert!(!key_ok(24, 1 << 24, 0));
        assert!(!key_ok(25, 0, 0));
        assert!(!key_ok(255, u32::MAX, u32::MAX));
    }

    #[test]
    fn frames_match_the_python_prototype() {
        // struct ">cBII32s" + HMAC-SHA256(secret, b"req" + token + b"\0" + body), from the prototype's own _mac
        let dg = [0xab; 32];
        let req = encode_req(&SECRET, TOKEN, b'B', (15, 9001, 12345), &dg);
        assert_eq!(req.len(), 74);
        assert_eq!(req.to_vec(), hex("420f0000232900003039abababababababababababababababababababababababababababababababab\
            5dc71629547f5d7b48a5359381cda5bed63cb2e717c9f327e70d2569d3220e8d"));
        let rep = encode_rep(&SECRET, TOKEN, &req[..REQ_BODY], BOUND, &dg);
        assert_eq!(rep.len(), 65);
        assert_eq!(rep.to_vec(), hex("00abababababababababababababababababababababababababababababababab\
            3967e6150e7459b978321e3ef0d473bfaad4f388f5c77c90aad508519e916c47"));
        assert_eq!(parse_req(&SECRET, TOKEN, &req),
                   Some(Req { op: b'B', z: 15, x: 9001, y: 12345, digest: dg }));
        assert_eq!(parse_rep(&SECRET, TOKEN, &req[..REQ_BODY], &rep), Some((BOUND, dg)));
    }

    #[test]
    fn frame_parse_refuses() {
        let dg = [0x11; 32];
        let q = encode_req(&SECRET, TOKEN, b'Q', (12, 1194, 1550), &ZERO);
        assert!(parse_req(&SECRET, TOKEN, &q).is_some());
        // wrong size either way
        assert!(parse_req(&SECRET, TOKEN, &q[..73]).is_none());
        let mut long = q.to_vec();
        long.push(0);
        assert!(parse_req(&SECRET, TOKEN, &long).is_none());
        // another secret, another token, any flipped bit
        assert!(parse_req(&[9; 32], TOKEN, &q).is_none());
        assert!(parse_req(&SECRET, "s0123456789abcdee", &q).is_none());
        for i in 0..REQ_SIZE {
            let mut f = q;
            f[i] ^= 0x04;
            assert!(parse_req(&SECRET, TOKEN, &f).is_none(), "bit flip at {i}");
        }
        // MACed but meaningless: an unknown op, Q with a digest, a key out of range
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'X', (12, 1, 1), &ZERO)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'Q', (12, 1, 1), &dg)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'B', (25, 0, 0), &dg)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'B', (12, 4096, 0), &dg)).is_none());
        // a reply: its MAC covers the request it answers, and only the three statuses are replies
        let rep = encode_rep(&SECRET, TOKEN, &q[..REQ_BODY], UNBOUND, &ZERO);
        assert_eq!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &rep), Some((UNBOUND, ZERO)));
        let other = encode_req(&SECRET, TOKEN, b'Q', (12, 1194, 1551), &ZERO);
        assert!(parse_rep(&SECRET, TOKEN, &other[..REQ_BODY], &rep).is_none());
        assert!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &rep[..64]).is_none());
        assert!(parse_rep(&[9; 32], TOKEN, &q[..REQ_BODY], &rep).is_none());
        for st in [ERROR, TIMEOUT, 255] {
            let bad = encode_rep(&SECRET, TOKEN, &q[..REQ_BODY], st, &ZERO);
            assert!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &bad).is_none(), "status {st}");
        }
    }

    #[test]
    fn first_writer_wins() {
        let l = ledger(16, 8);
        let k = (12, 1194, 1550);
        let (a, b) = ([1u8; 32], [2u8; 32]);
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((UNBOUND, ZERO)));
        assert_eq!(l.answer(b'B', k, &a), Some((BOUND, a)));
        assert_eq!(l.answer(b'B', k, &b), Some((BOUND, a)));
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((BOUND, a)));
        // ABSENT (zeros) is an answer like any other
        assert_eq!(l.answer(b'B', (12, 0, 0), &ZERO), Some((BOUND, ZERO)));
        assert_eq!(l.answer(b'B', (12, 0, 0), &b), Some((BOUND, ZERO)));
        assert_eq!(l.keys(), 2);
        // and over the socket, two connections racing on one key: one answer for both
        let k2 = (14, 100, 200);
        let mut s1 = connect(&l);
        let mut s2 = connect(&l);
        let r1 = roundtrip(&mut s1, &encode_req(&SECRET, TOKEN, b'B', k2, &a)).unwrap();
        let req2 = encode_req(&SECRET, TOKEN, b'B', k2, &b);
        let r2 = roundtrip(&mut s2, &req2).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &req2[..REQ_BODY], &r2), Some((BOUND, a)));
        assert_eq!(&r1[1..33], &a);
        stop_ledger(&l);
    }

    #[test]
    fn cap_answers_full() {
        let l = ledger(2, 8);
        let d = [5u8; 32];
        assert_eq!(l.answer(b'B', (10, 1, 1), &d), Some((BOUND, d)));
        assert_eq!(l.answer(b'B', (10, 1, 2), &d), Some((BOUND, d)));
        assert_eq!(l.answer(b'B', (10, 1, 3), &d), Some((FULL, ZERO)));
        assert_eq!(l.answer(b'Q', (10, 1, 3), &ZERO), Some((UNBOUND, ZERO)));
        // a key bound already still answers at the cap
        assert_eq!(l.answer(b'B', (10, 1, 1), &[6; 32]), Some((BOUND, d)));
        let mut s = connect(&l);
        let req = encode_req(&SECRET, TOKEN, b'B', (10, 1, 4), &d);
        let r = roundtrip(&mut s, &req).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &req[..REQ_BODY], &r), Some((FULL, ZERO)));
        assert_eq!(l.keys(), 2);
        stop_ledger(&l);
    }

    #[test]
    fn hostile_input_closes_and_changes_nothing() {
        let l = ledger(16, 32);
        let k = (12, 7, 9);
        let d = [3u8; 32];
        let good = encode_req(&SECRET, TOKEN, b'B', k, &d);
        let mut bad_mac = good;
        bad_mac[60] ^= 1;
        let mut wrong_secret = encode_req(&[1; 32], TOKEN, b'B', k, &d).to_vec();
        wrong_secret.truncate(REQ_SIZE);
        // a 43-byte body MACed as such: 75 bytes, the server reads 74 and their MAC is wrong
        let mut over = good[..REQ_BODY].to_vec();
        over.push(0);
        over.extend_from_slice(&hmac_sha256(&SECRET, &[b"req", TOKEN.as_bytes(), b"\0", &over]));
        let frames: Vec<Vec<u8>> = vec![
            bad_mac.to_vec(),
            wrong_secret,
            over,
            vec![0u8; REQ_SIZE],
            vec![0xff; 4096],
            encode_req(&SECRET, TOKEN, b'X', k, &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'Q', k, &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'B', (30, 0, 0), &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'B', (12, 0, 5000), &d).to_vec(),
        ];
        for (i, f) in frames.iter().enumerate() {
            let mut s = connect(&l);
            assert!(roundtrip(&mut s, f).is_none(), "frame {i} got a reply");
            assert_eq!(l.keys(), 0, "frame {i} bound something");
        }
        // short: half a frame, then the client stops writing
        let mut s = connect(&l);
        s.write_all(&good[..50]).unwrap();
        s.shutdown(Shutdown::Write).unwrap();
        assert!(closed(&mut s), "a short frame left open");
        // short: half a frame, then silence past the frame timeout
        let mut s = connect(&l);
        s.write_all(&good[..50]).unwrap();
        assert!(closed(&mut s), "a stalled frame left open");
        assert_eq!(l.keys(), 0);
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((UNBOUND, ZERO)));
        // a good frame after a bad one on the same connection is never read
        let mut s = connect(&l);
        let mut two = bad_mac.to_vec();
        two.extend_from_slice(&good);
        assert!(roundtrip(&mut s, &two).is_none());
        assert_eq!(l.keys(), 0);
        // the server still serves
        let mut s = connect(&l);
        let r = roundtrip(&mut s, &good).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &good[..REQ_BODY], &r), Some((BOUND, d)));
        assert!(wait_until(|| l.conns() == 1), "connection threads left behind: {}", l.conns());
        stop_ledger(&l);
    }

    #[test]
    fn silent_client_times_out() {
        let l = ledger(16, 8);
        let t0 = Instant::now();
        let mut s = connect(&l);
        assert!(closed(&mut s), "a silent client kept its connection");
        let took = t0.elapsed();
        assert!(took >= Duration::from_millis(250) && took < Duration::from_secs(2), "{took:?}");
        assert!(wait_until(|| l.conns() == 0));
        stop_ledger(&l);
    }

    #[test]
    fn connection_cap() {
        let l = ledger(16, 2);
        let q = encode_req(&SECRET, TOKEN, b'Q', (3, 1, 1), &ZERO);
        let mut a = connect(&l);
        let mut b = connect(&l);
        assert!(roundtrip(&mut a, &q).is_some());
        assert!(roundtrip(&mut b, &q).is_some());
        let mut c = connect(&l);
        assert!(roundtrip(&mut c, &q).is_none(), "a third connection was served at cap 2");
        assert_eq!(l.refused(), 1);
        drop(a);
        assert!(wait_until(|| l.conns() == 1));
        let mut d = connect(&l);
        assert!(roundtrip(&mut d, &q).is_some(), "a freed slot was not reused");
        assert!(roundtrip(&mut b, &q).is_some());
        stop_ledger(&l);
    }

    #[test]
    fn poisoned_lock_closes() {
        let l = ledger(16, 8);
        l.poison_for_test();
        assert_eq!(l.answer(b'Q', (3, 1, 1), &ZERO), None);
        let mut s = connect(&l);
        assert!(roundtrip(&mut s, &encode_req(&SECRET, TOKEN, b'Q', (3, 1, 1), &ZERO)).is_none());
        stop_ledger(&l);
    }

    #[test]
    fn client_socket_path() {
        let l = ledger(16, 8);
        let k = (12, 1194, 1550);
        let (a, b) = ([1u8; 32], [2u8; 32]);
        let ask = |op: &[u8], dg: &[u8]| ask_inner(l.port, &SECRET, TOKEN, op, k.0, k.1, k.2, dg, 2.0, false);
        assert_eq!(ask(b"Q", &ZERO).0, UNBOUND);
        let r = ask(b"B", &a);
        assert_eq!((r.0, r.1), (BOUND, a));
        let r = ask(b"B", &b);
        assert_eq!((r.0, r.1), (BOUND, a));
        assert_eq!((ask(b"Q", &ZERO).0, ask(b"Q", &ZERO).1), (BOUND, a));
        // a wrong secret or token: the server closes, the client faults (never an answer)
        let r = ask_inner(l.port, &[9; 32], TOKEN, b"Q", 12, 1194, 1550, &ZERO, 2.0, false);
        assert_eq!(r.0, ERROR, "{}", r.2);
        let r = ask_inner(l.port, &SECRET, "s0000000000000000", b"Q", 12, 1194, 1550, &ZERO, 2.0, false);
        assert_eq!(r.0, ERROR, "{}", r.2);
        // refused at the client: bad op, Q with a digest, a key out of range, a short digest, no time
        for (op, dg, z, x) in [(&b"X"[..], &ZERO[..], 12u8, 1u32), (b"Q", &a[..], 12, 1), (b"B", &a[..], 25, 1),
                               (b"B", &a[..], 12, 4096), (b"B", &a[..16], 12, 1), (b"QQ", &ZERO[..], 12, 1)] {
            assert_eq!(ask_inner(l.port, &SECRET, TOKEN, op, z, x, 1, dg, 2.0, false).0, ERROR);
        }
        assert_eq!(ask_inner(l.port, &SECRET, TOKEN, b"Q", 12, 1, 1, &ZERO, 0.0, false).0, TIMEOUT);
        assert_eq!(ask_inner(l.port, &SECRET, TOKEN, b"Q", 12, 1, 1, &ZERO, f64::NAN, false).0, TIMEOUT);
        // the server gone: the reused stream fails, the one reconnect is refused, the read faults
        stop_ledger(&l);
        assert_eq!(ask(b"Q", &ZERO).0, ERROR);
    }

    #[test]
    fn client_reconnects_once() {
        let l = start_ledger(TOKEN, SECRET, 16, 8,
                             Timeouts { first: Duration::from_millis(300), frame: Duration::from_millis(300),
                                        idle: Duration::from_millis(200) }).unwrap();
        let ask = || ask_inner(l.port, &SECRET, TOKEN, b"Q", 5, 1, 1, &ZERO, 2.0, false);
        assert_eq!(ask().0, UNBOUND);
        std::thread::sleep(Duration::from_millis(500)); // past idle: the server closed the client's connection
        let r = ask();
        assert_eq!(r.0, UNBOUND, "{}", r.2);
        stop_ledger(&l);
    }

    #[test]
    fn client_times_out_on_a_silent_server() {
        // a listener that accepts and never answers
        let silent = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = silent.local_addr().unwrap().port();
        let t0 = Instant::now();
        let r = ask_inner(port, &SECRET, TOKEN, b"Q", 5, 1, 1, &ZERO, 0.3, false);
        let took = t0.elapsed();
        assert_eq!(r.0, TIMEOUT, "{}", r.2);
        assert!(took >= Duration::from_millis(250) && took < Duration::from_secs(2), "{took:?}");
        drop(silent);
    }

    #[test]
    fn direct_path_and_stop() {
        let _g = STATIC_LEDGER.lock().unwrap_or_else(|e| e.into_inner());
        let port = start_static(TOKEN, SECRET, 4, 8, quick()).unwrap();
        let d = [8u8; 32];
        // the starter's process and token: the map itself, port and secret unused
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"B", 9, 1, 1, &d, 1.0, true).0, BOUND);
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"Q", 9, 1, 1, &ZERO, 1.0, true).1, d);
        // another token is never the starter's: the socket, where this port is wrong
        assert_eq!(ask_inner(0, &SECRET, "s1111111111111111", b"Q", 9, 1, 1, &ZERO, 0.5, true).0, ERROR);
        // the socket path sees the same map
        let r = ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 1.0, false);
        assert_eq!((r.0, r.1), (BOUND, d));
        // accept side stopped, map kept: socket clients fault, the direct caller still binds
        stop_static(true);
        assert_eq!(ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 0.5, false).0, ERROR);
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"B", 9, 1, 2, &d, 1.0, true).0, BOUND);
        stop_static(false);
        assert_eq!(ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 0.5, true).0, ERROR);
    }
}

fn start_static(_token: &str, _secret: [u8; 32], _cap: usize, _max_conn: usize, _t: Timeouts) -> io::Result<u16> {
    Err(io::Error::other("red"))
}
fn stop_static(_keep_map: bool) {}
