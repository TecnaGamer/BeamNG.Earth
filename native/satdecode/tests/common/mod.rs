//! Minimal test-only HDF5 writer. The fixture has a flat root, two scan axes,
//! and one 3×5 cloud variable in four 2×3 chunks under a two-level TREE.

use miniz_oxide::deflate::compress_to_vec_zlib;

const UNDEFINED: u64 = u64::MAX;
const SIGNATURE: &[u8] = b"\x89HDF\r\n\x1a\n";
pub const KEY_BYTES: usize = 32;
pub const NODE_HEADER: usize = 24;

#[derive(Clone, Copy, Debug)]
pub enum Format {
    Legacy,
    Compact,
}

pub struct Fixture {
    pub bytes: Vec<u8>,
    pub root: usize,
    pub root_link: usize,
    pub variable: usize,
    pub dims: usize,
    pub layout: usize,
    pub filters: usize,
    pub first_chunk: usize,
    pub chunk_ranges: [(usize, usize); 4],
    pub index: usize,
    pub leaf: usize,
    pub x: usize,
    pub extra: usize,
    pub continuation: usize,
}

struct Writer {
    data: Vec<u8>,
    format: Format,
}

pub fn fixture(format: Format, width: usize) -> Fixture {
    let legacy = matches!(format, Format::Legacy);
    let mut w = Writer {
        data: vec![0; if legacy { 96 } else { 48 }],
        format,
    };

    let mut chunk_ranges = [(0, 0); 4];
    for (index, (row, col)) in [(0, 0), (0, 3), (2, 0), (2, 3)].into_iter().enumerate() {
        let mut shuffled = Vec::new();
        for lane in 0..width {
            for dy in 0..2 {
                for dx in 0..3 {
                    shuffled.push(sample(row + dy, col + dx, lane));
                }
            }
        }
        let stored = compress_to_vec_zlib(&shuffled, 1);
        chunk_ranges[index] = (w.add(&stored), stored.len());
    }

    let left_key = chunk_key(chunk_ranges[0].1, [0, 0, 0]);
    let split_key = chunk_key(chunk_ranges[2].1, [2, 0, 0]);
    let last_key = chunk_key(0, [4, 6, width as u64]);
    let leaf = w.tree(
        1,
        0,
        &[
            (left_key.clone(), chunk_ranges[0].0),
            (chunk_key(chunk_ranges[1].1, [0, 3, 0]), chunk_ranges[1].0),
        ],
        &split_key,
    );
    let leaf2 = w.tree(
        1,
        0,
        &[
            (split_key.clone(), chunk_ranges[2].0),
            (chunk_key(chunk_ranges[3].1, [2, 3, 0]), chunk_ranges[3].0),
        ],
        &last_key,
    );
    w.patch64(leaf + 16, leaf2 as u64);
    w.patch64(leaf2 + 8, leaf as u64);
    let index = w.tree(1, 1, &[(left_key, leaf), (split_key, leaf2)], &last_key);

    let datatype = match width {
        1 => integer(1, true),
        2 => integer(2, false),
        4 => float(4),
        _ => panic!("fixture width"),
    };
    let mut layout = vec![3, 2, 3];
    append64(&mut layout, index as u64);
    for dim in [2, 3, width as u32] {
        layout.extend(dim.to_le_bytes());
    }
    // Put an attribute in a continuation block in both formats.
    let attribute = w.attribute("test_scale", float(8), &1.25f64.to_le_bytes());
    let extra_messages = [(12, attribute)];
    let (extra, extra_len) = w.continuation(&extra_messages);
    let [extra_pos, extra_len] = [extra as u64, extra_len as u64];
    let variable_messages = [
        (1, w.space(&[3, 5])),
        (3, datatype),
        (8, layout),
        (11, filters(format, width as u32)),
        (
            16,
            [extra_pos.to_le_bytes(), extra_len.to_le_bytes()].concat(),
        ),
    ];
    let (variable, messages) = w.object(&variable_messages, extra_messages.len());

    let (x_obj, x) = w.axis(&[-10, -5, 0, 5, 10], 0.000_056);
    let (y_obj, _) = w.axis(&[-5, 0, 5], -0.000_056);

    let (root, root_link, root_symbols) = if legacy {
        let heap_data =
            w.add(b"\0\0\0\0\0\0\0\0CloudMask\0\0\0\0\0\0\0x\0\0\0\0\0\0\0y\0\0\0\0\0\0\0");
        let mut heap = b"HEAP\0\0\0\0".to_vec();
        for entry in [40, 1, heap_data as u64] {
            append64(&mut heap, entry);
        }
        let heap = w.add(&heap);
        let mut snod = b"SNOD\x01\0\x03\0".to_vec();
        for (offset, address) in [(8, variable), (24, x_obj), (32, y_obj)] {
            snod.extend(symbol(offset, address, None));
        }
        let snod = w.add(&snod);
        let tree = w.tree(
            0,
            0,
            &[(0u64.to_le_bytes().to_vec(), snod)],
            &32u64.to_le_bytes(),
        );
        let (root, _) = w.object(
            &[(
                17,
                [(tree as u64).to_le_bytes(), (heap as u64).to_le_bytes()].concat(),
            )],
            0,
        );
        (root, snod + 16, Some((tree, heap)))
    } else {
        let mut info = vec![0, 0];
        append64(&mut info, UNDEFINED);
        append64(&mut info, UNDEFINED);
        let (root, links) = w.object(
            &[
                (2, info),
                (6, hard_link("CloudMask", variable)),
                (6, hard_link("x", x_obj)),
                (6, hard_link("y", y_obj)),
            ],
            0,
        );
        (root, links[1] + 3 + "CloudMask".len(), None)
    };
    w.superblock(root, root_symbols);
    Fixture {
        bytes: w.data,
        root,
        root_link,
        variable,
        dims: messages[0],
        layout: messages[2],
        filters: messages[3],
        first_chunk: chunk_ranges[0].0,
        chunk_ranges,
        index,
        leaf,
        x,
        extra,
        continuation: messages[4],
    }
}

pub fn sample(row: usize, col: usize, lane: usize) -> u8 {
    if lane == 0 {
        ((row * 5 + col) % 4) as u8
    } else {
        (row * 5 + col + lane * 37) as u8
    }
}

pub fn expected(
    width: usize,
    rows: std::ops::Range<usize>,
    cols: std::ops::Range<usize>,
) -> Vec<u8> {
    let mut out = Vec::new();
    for row in rows {
        for col in cols.clone() {
            for lane in 0..width {
                out.push(sample(row, col, lane));
            }
        }
    }
    out
}

impl Writer {
    fn add(&mut self, bytes: &[u8]) -> usize {
        let start = self.data.len();
        self.data.extend_from_slice(bytes);
        start
    }

    fn patch64(&mut self, offset: usize, value: u64) {
        self.data[offset..offset + 8].copy_from_slice(&value.to_le_bytes());
    }

    fn superblock(&mut self, root: usize, symbols: Option<(usize, usize)>) {
        let mut superblock = SIGNATURE.to_vec();
        if let Some(symbols) = symbols {
            superblock.extend([0, 0, 0, 0, 0, 8, 8, 0]);
            superblock.extend(4u16.to_le_bytes());
            superblock.extend(16u16.to_le_bytes());
            superblock.extend([0; 4]);
            for field in [0, UNDEFINED, self.data.len() as u64, UNDEFINED] {
                append64(&mut superblock, field);
            }
            superblock.extend(symbol(0, root, Some(symbols)));
        } else {
            superblock.extend([3, 8, 8, 0]);
            for field in [0, UNDEFINED, self.data.len() as u64, root as u64] {
                append64(&mut superblock, field);
            }
            seal(&mut superblock);
        }
        self.data[..superblock.len()].copy_from_slice(&superblock);
    }

    fn message_block(&self, messages: &[(u8, Vec<u8>)]) -> (Vec<u8>, Vec<usize>) {
        let mut block = Vec::new();
        let mut positions = Vec::new();
        for (order, (tag, payload)) in messages.iter().enumerate() {
            let legacy = matches!(self.format, Format::Legacy);
            let size = if legacy {
                payload.len().next_multiple_of(8)
            } else {
                payload.len()
            };
            if legacy {
                block.extend(u16::from(*tag).to_le_bytes());
            } else {
                block.push(*tag);
            }
            block.extend((size as u16).to_le_bytes());
            block.push(0);
            if legacy {
                block.extend([0; 3]);
            } else {
                block.extend((order as u16).to_le_bytes());
            }
            positions.push(block.len());
            block.extend(payload);
            block.resize(block.len() + size - payload.len(), 0);
        }
        (block, positions)
    }

    fn object(&mut self, messages: &[(u8, Vec<u8>)], extra_count: usize) -> (usize, Vec<usize>) {
        let (block, positions) = self.message_block(messages);
        let mut object = match self.format {
            Format::Legacy => {
                let mut head = vec![1, 0];
                head.extend(((messages.len() + extra_count) as u16).to_le_bytes());
                head.extend(1u32.to_le_bytes());
                head.extend((block.len() as u32).to_le_bytes());
                head.extend([0; 4]);
                head
            }
            Format::Compact => {
                let mut head = b"OHDR\x02\x05".to_vec(); // 2-byte chunk length, creation order
                head.extend((block.len() as u16).to_le_bytes());
                head
            }
        };
        let start = self.data.len() + object.len();
        object.extend(block);
        if matches!(self.format, Format::Compact) {
            seal(&mut object);
        }
        (
            self.add(&object),
            positions.into_iter().map(|pos| start + pos).collect(),
        )
    }

    fn continuation(&mut self, messages: &[(u8, Vec<u8>)]) -> (usize, usize) {
        let (block, _) = self.message_block(messages);
        let body = match self.format {
            Format::Legacy => block,
            Format::Compact => {
                let mut body = b"OCHK".to_vec();
                body.extend(block);
                seal(&mut body);
                body
            }
        };
        (self.add(&body), body.len())
    }

    fn tree(&mut self, kind: u8, level: u8, children: &[(Vec<u8>, usize)], end: &[u8]) -> usize {
        let mut node = b"TREE".to_vec();
        node.extend([kind, level]);
        node.extend((children.len() as u16).to_le_bytes());
        append64(&mut node, UNDEFINED);
        append64(&mut node, UNDEFINED);
        for (key, address) in children {
            node.extend(key);
            append64(&mut node, *address as u64);
        }
        node.extend(end);
        self.add(&node)
    }

    fn space(&self, dims: &[u64]) -> Vec<u8> {
        let mut out = match self.format {
            Format::Legacy => vec![1, dims.len() as u8, 0, 0, 0, 0, 0, 0],
            Format::Compact => vec![2, dims.len() as u8, 0, u8::from(!dims.is_empty())],
        };
        for &dim in dims {
            append64(&mut out, dim);
        }
        out
    }

    fn attribute(&self, name: &str, datatype: Vec<u8>, value: &[u8]) -> Vec<u8> {
        let version = if matches!(self.format, Format::Legacy) {
            1
        } else {
            3
        };
        let name = [name.as_bytes(), &[0]].concat();
        let space = self.space(&[1]);
        let mut attr = vec![version, 0];
        for bytes in [&name, &datatype, &space] {
            attr.extend((bytes.len() as u16).to_le_bytes());
        }
        if version == 3 {
            attr.push(0);
        }
        for bytes in [name, datatype, space] {
            attr.extend(&bytes);
            if version == 1 {
                attr.resize(
                    attr.len() + bytes.len().next_multiple_of(8) - bytes.len(),
                    0,
                );
            }
        }
        attr.extend(value);
        attr
    }

    fn axis(&mut self, values: &[i16], scale: f32) -> (usize, usize) {
        let data: Vec<u8> = values
            .iter()
            .flat_map(|value| value.to_le_bytes())
            .collect();
        let address = self.add(&data);
        let mut layout = vec![3, 1];
        append64(&mut layout, address as u64);
        append64(&mut layout, data.len() as u64);
        let messages = [
            (1, self.space(&[values.len() as u64])),
            (3, integer(2, true)),
            (8, layout),
            (
                12,
                self.attribute("scale_factor", float(4), &scale.to_le_bytes()),
            ),
            (
                12,
                self.attribute("add_offset", float(8), &0.0f64.to_le_bytes()),
            ),
        ];
        (self.object(&messages, 0).0, address)
    }
}

fn append64(bytes: &mut Vec<u8>, value: u64) {
    bytes.extend(value.to_le_bytes());
}

fn symbol(name: u64, address: usize, group: Option<(usize, usize)>) -> Vec<u8> {
    let mut entry = Vec::new();
    append64(&mut entry, name);
    append64(&mut entry, address as u64);
    entry.extend(u32::from(group.is_some()).to_le_bytes());
    entry.extend([0; 4]);
    let (tree, heap) = group.unwrap_or((0, 0));
    append64(&mut entry, tree as u64);
    append64(&mut entry, heap as u64);
    entry
}

fn hard_link(name: &str, address: usize) -> Vec<u8> {
    let mut link = vec![1, 0, name.len() as u8];
    link.extend(name.as_bytes());
    append64(&mut link, address as u64);
    link
}

fn chunk_key(stored: usize, origin: [u64; 3]) -> Vec<u8> {
    let mut key = (stored as u32).to_le_bytes().to_vec();
    key.extend([0; 4]);
    for coord in origin {
        append64(&mut key, coord);
    }
    key
}

fn integer(width: u8, signed: bool) -> Vec<u8> {
    vec![
        0x10,
        u8::from(signed) << 3,
        0,
        0,
        width,
        0,
        0,
        0,
        0,
        0,
        8 * width,
        0,
    ]
}

fn float(width: u8) -> Vec<u8> {
    let mut dt = vec![
        0x11,
        32,
        8 * width - 1,
        0,
        width,
        0,
        0,
        0,
        0,
        0,
        8 * width,
        0,
    ];
    dt.extend(if width == 4 {
        [23, 8, 0, 23, 127, 0, 0, 0]
    } else {
        [52, 11, 0, 52, 255, 3, 0, 0]
    });
    dt
}

fn filters(format: Format, width: u32) -> Vec<u8> {
    let legacy = matches!(format, Format::Legacy);
    let mut out = vec![if legacy { 1 } else { 2 }, 2];
    if legacy {
        out.extend([0; 6]);
    }
    for (id, name, client) in [(2u16, b"shuffle\0", width), (1, b"deflate\0", 1)] {
        out.extend(id.to_le_bytes());
        if legacy {
            out.extend(8u16.to_le_bytes());
        }
        out.extend([1, 0, 1, 0]);
        if legacy {
            out.extend(name);
        }
        out.extend(client.to_le_bytes());
        if legacy {
            out.extend([0; 4]);
        }
    }
    out
}

fn seal(bytes: &mut Vec<u8>) {
    let initial = 0xdead_beefu32.wrapping_add(bytes.len() as u32);
    let mut accum = [initial; 3];
    let count = bytes.len().saturating_sub(1) / 12;
    for block in bytes.chunks(12).take(count) {
        for (sum, word) in accum.iter_mut().zip(block.chunks_exact(4)) {
            *sum = sum.wrapping_add(u32::from_le_bytes(word.try_into().unwrap()));
        }
        for (i, rotate) in [4, 6, 8, 16, 19, 4].into_iter().enumerate() {
            let (a, b, c) = (i % 3, (i + 1) % 3, (i + 2) % 3);
            accum[a] = accum[a].wrapping_sub(accum[c]) ^ accum[c].rotate_left(rotate);
            accum[c] = accum[c].wrapping_add(accum[b]);
        }
    }
    let last = &bytes[count * 12..];
    for (i, byte) in last.iter().enumerate() {
        accum[i / 4] = accum[i / 4].wrapping_add(u32::from(*byte) << ((i % 4) * 8));
    }
    if !last.is_empty() {
        for (i, rotate) in [14, 11, 25, 16, 4, 14, 24].into_iter().enumerate() {
            let index = (i + 2) % 3;
            let preceding = (i + 1) % 3;
            accum[index] = (accum[index] ^ accum[preceding])
                .wrapping_sub(accum[preceding].rotate_left(rotate));
        }
    }
    bytes.extend(accum[2].to_le_bytes());
}
