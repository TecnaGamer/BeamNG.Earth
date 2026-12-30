//! The frames between the host and a job worker (server/jobworker.py): BNJ1, the length of the JSON
//! part (u32) and of a body (u64), little end first, then one JSON object. No job has a body yet.
use super::Message;
use serde_json::Value;
use std::io::{self, Read};

const MAGIC: &[u8; 4] = b"BNJ1";
pub const MAX_JSON: usize = 1 << 20;
const NOISE: usize = 200;

pub fn pack(head: &Value) -> io::Result<Vec<u8>> {
    let mut data = [&MAGIC[..], &[0; 12]].concat();
    serde_json::to_writer(&mut data, head)?;
    let size = data.len() - 16;
    if size > MAX_JSON {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("a frame of {size} bytes"),
        ));
    }
    data[4..8].copy_from_slice(&(size as u32).to_le_bytes());
    Ok(data)
}

#[derive(Debug, PartialEq)]
pub enum End {
    /// The other side is gone. A cut frame counts as its death, too.
    Closed,
    /// Not a frame. There is no search for the next one.
    Broken(String),
}

impl From<io::Error> for End {
    fn from(_: io::Error) -> Self {
        Self::Closed
    }
}

/// Check the lengths before taking memory for them.
pub fn read(from: &mut io::BufReader<impl Read>) -> Result<Message, End> {
    let broken = |text: String| Err(End::Broken(text));
    let mut head = [0; 16];
    from.read_exact(&mut head[..4])?;
    if head[..4] != *MAGIC {
        // Output from before the worker moved its standard output. Show what is here, wait for nothing.
        let mut noise = head[..4].to_vec();
        noise.extend(from.buffer().iter().take(NOISE - 4));
        return broken(format!("not a frame: \"{}\"", noise.escape_ascii()));
    }
    from.read_exact(&mut head[4..])?;
    let size = u32::from_le_bytes(head[4..8].try_into().unwrap()) as usize;
    let body = u64::from_le_bytes(head[8..].try_into().unwrap());
    if size > MAX_JSON || body != 0 {
        return broken(format!("a frame of {size} and {body} bytes"));
    }
    let mut data = vec![0; size];
    from.read_exact(&mut data)?;
    match serde_json::from_slice(&data) {
        Ok(Value::Object(head)) => Ok(head),
        Ok(_) => broken("a frame without an object".into()),
        Err(e) => broken(format!("a frame that is not JSON: {e}")),
    }
}

#[cfg(test)]
fn frames(mut from: impl Read) -> (Vec<Message>, End) {
    let mut from = io::BufReader::new(&mut from);
    let mut out = vec![];
    loop {
        match read(&mut from) {
            Ok(head) => out.push(head),
            Err(end) => return (out, end),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// One byte per read, as a pipe may deliver them.
    struct Drip<'a>(&'a [u8]);
    impl Read for Drip<'_> {
        fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
            let n = self.0.len().min(out.len()).min(1);
            out[..n].copy_from_slice(&self.0[..n]);
            self.0 = &self.0[n..];
            Ok(n)
        }
    }

    fn raw(size: u32, body: u64, data: &[u8]) -> Vec<u8> {
        [&MAGIC[..], &size.to_le_bytes(), &body.to_le_bytes(), data].concat()
    }

    #[test]
    fn split_frames_arrive_whole_with_the_same_numbers() {
        // The worker's cache keys hold the shortest text of each float.
        let heads = [
            json!({"n": 1, "args": {"lon": 36.900000000000006, "q": 1. / 1024., "x": 0.0, "text": "\u{e9}\u{0}"}}),
            json!({"n": 2, "kind": "bye"}),
        ];
        let data: Vec<u8> = heads.iter().flat_map(|h| pack(h).unwrap()).collect();
        assert!(
            data[16..].starts_with(b"{\"args\":{\"lon\":36.900000000000006,\"q\":0.0009765625,")
        );
        let (got, end) = frames(Drip(&data));
        assert_eq!(
            got.into_iter().map(Value::Object).collect::<Vec<_>>(),
            heads
        );
        assert_eq!(end, End::Closed);
        for cut in [1, 5, 16, data.len() - 1] {
            assert_eq!(frames(&data[..cut]).1, End::Closed, "{cut}");
        }
    }

    #[test]
    fn broken_frames_end_the_channel_before_memory_is_taken() {
        for (data, text) in [
            (raw(u32::MAX, 0, b""), "a frame of 4294967295 and 0 bytes"),
            (
                raw(MAX_JSON as u32 + 1, 0, b""),
                "a frame of 1048577 and 0 bytes",
            ),
            (
                raw(2, u64::MAX, b"{}"),
                "a frame of 2 and 18446744073709551615 bytes",
            ),
            (raw(2, 1, b"{}x"), "a frame of 2 and 1 bytes"),
            (raw(2, 0, b"[]"), "a frame without an object"),
            (raw(9, 0, b"{\"x\":NaN}"), "a frame that is not JSON"),
            (raw(9, 0, b"{\"x\":1e9}"), ""),
            (raw(11, 0, b"{\"x\":1e999}"), "a frame that is not JSON"),
            (raw(9, 0, b"{\"\xff\":123}"), "a frame that is not JSON"),
            (raw(1000, 0, &[b'['; 1000]), "a frame that is not JSON"),
        ] {
            match frames(&data[..]).1 {
                End::Broken(got) => assert!(!text.is_empty() && got.starts_with(text), "{got}"),
                End::Closed => assert_eq!(text, ""),
            }
        }
        let (_, end) = frames(&b"Hello\n\x1b[1m"[..]);
        assert_eq!(end, End::Broken("not a frame: \"Hello\\n\\x1b[1m\"".into()));
        let End::Broken(long) = frames(&[b'a'; 5000][..]).1 else {
            panic!()
        };
        assert_eq!(long.len(), NOISE + "not a frame: \"\"".len());
        assert!(pack(&json!("x".repeat(MAX_JSON))).is_err());
        assert!(pack(&json!("x".repeat(MAX_JSON - 2))).is_ok());
    }
}
