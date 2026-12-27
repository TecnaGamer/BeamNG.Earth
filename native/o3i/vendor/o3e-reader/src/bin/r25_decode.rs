//! Batched diagnostic frames on stdin. Never persist payloads or decoded text.
use o3e_reader::{abi::r25_live, bytes::Reader, decode_harness};
use std::io::{self, Read, Write};

fn main() -> io::Result<()> {
    let mut length = [0; 4];
    io::stdin().read_exact(&mut length)?;
    let mut data = vec![0; u32::from_le_bytes(length) as usize];
    io::stdin().read_exact(&mut data)?;
    let mut r = Reader::new(&data);
    let mut out = io::stdout().lock();
    while r.remaining() != 0 {
        let n = r.u32().expect("frame length") as usize;
        let input = r.take(n).expect("frame body");
        let before = r25_live();
        match decode_harness::run(input) {
            Ok(v) => {
                out.write_all(&(v.len() as i32).to_le_bytes())?;
                out.write_all(&v)?;
            }
            Err(e) => out.write_all(&(-(e.code as i32)).to_le_bytes())?,
        }
        assert_eq!(before, r25_live(), "allocation imbalance");
    }
    Ok(())
}
