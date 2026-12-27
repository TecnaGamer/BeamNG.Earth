#![forbid(unsafe_code)]
use o3e_reader::{container, fmath};
use std::io::{self, BufRead, Read};
fn hex(data: &[u8]) {
    for b in data {
        print!("{b:02x}")
    }
    println!();
}
fn main() -> io::Result<()> {
    hex(&fmath::smoke());
    let mut input = io::stdin().lock();
    while !input.fill_buf()?.is_empty() {
        let mut len = [0; 4];
        input.read_exact(&mut len)?;
        let n = u32::from_le_bytes(len) as usize;
        if n > container::MAX_OBJECT {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut root = [0; 32];
        input.read_exact(&mut root)?;
        let mut data = vec![0; n];
        input.read_exact(&mut data)?;
        match container::fingerprint(&data, &root) {
            Ok(record) => hex(&record),
            Err(e) => println!("{}", e.code as u16),
        }
    }
    Ok(())
}
