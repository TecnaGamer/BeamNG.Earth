#![forbid(unsafe_code)]
use o3e_reader::{container, geo_harness};
use std::io::{self, BufRead, Read, Write};
fn main() -> io::Result<()> {
    let mut r = io::stdin().lock();
    let mut out = io::stdout().lock();
    while !r.fill_buf()?.is_empty() {
        let mut size = [0; 4];
        r.read_exact(&mut size)?;
        let len = u32::from_le_bytes(size) as usize;
        if len > container::MAX_OBJECT {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut data = vec![0; len];
        r.read_exact(&mut data)?;
        match geo_harness::run(&data, true) {
            Ok(bytes) => {
                out.write_all(&(bytes.len() as i32).to_le_bytes())?;
                out.write_all(&bytes)?;
            }
            Err(e) => out.write_all(&(-(e.code as i32)).to_le_bytes())?,
        }
    }
    Ok(())
}
