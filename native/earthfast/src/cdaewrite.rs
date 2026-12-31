//! Shared engine MessagePack scalar and raw vector headers.
pub(crate) fn uint(out: &mut Vec<u8>, x: u32) {
    match x {
        0..=127 => out.push(x as u8),
        128..=255 => out.extend([0xcc, x as u8]),
        256..=65535 => {
            out.push(0xcd);
            out.extend((x as u16).to_be_bytes());
        }
        _ => {
            out.push(0xce);
            out.extend(x.to_be_bytes());
        }
    }
}

pub(crate) fn number(out: &mut Vec<u8>, x: f32) -> Result<(), &'static str> {
    if !x.is_finite() {
        return Err("non-finite mesh bounds");
    }
    // The engine encodes integral float32s in the open signed 32-bit range as integers.
    if x.abs() >= 2147483648.0 || x.trunc() != x {
        out.push(0xca);
        out.extend(x.to_be_bytes());
    } else {
        let n = x as i32;
        match n {
            0.. => uint(out, n as u32),
            -32..=-1 => out.push(n as u8),
            -128..=-33 => out.extend([0xd0, n as u8]),
            -32768..=-129 => {
                out.push(0xd1);
                out.extend((n as i16).to_be_bytes());
            }
            _ => {
                out.push(0xd2);
                out.extend(n.to_be_bytes());
            }
        }
    }
    Ok(())
}

pub(crate) fn vector(out: &mut Vec<u8>, count: usize, size: u8) {
    // Counts are bounded by the writer before emitting a vector.
    uint(out, count as u32);
    out.push(size);
    let len = count as u32 * size as u32;
    match len {
        0..=255 => out.extend([0xc4, len as u8]),
        256..=65535 => {
            out.push(0xc5);
            out.extend((len as u16).to_be_bytes());
        }
        _ => {
            out.push(0xc6);
            out.extend(len.to_be_bytes());
        }
    }
}
