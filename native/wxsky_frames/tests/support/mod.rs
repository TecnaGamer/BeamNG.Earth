use wxsky_frames::{
    classification, model_flags, quantize_fraction, quantize_top, satellite_quality, CldPixel,
    Frame, Grid, Header, ModPixel, Phase, Pixel, SourceInput, Tile, Vector, MISSING,
};

pub const MOD: &[u8] = include_bytes!("../data/synthetic.mod1");
pub const CLD: &[u8] = include_bytes!("../data/synthetic.cld1");

fn inputs(sources: &[(u8, u32)]) -> Vec<SourceInput> {
    sources
        .iter()
        .map(|&(source_id, valid_unix)| SourceInput {
            source_id,
            valid_unix,
            sha256: [source_id + (valid_unix % 11) as u8; 32],
        })
        .collect()
}

fn tiles<P: Pixel>(sample: impl Fn(usize, usize, usize) -> P) -> Vec<Tile<P>> {
    (0..6)
        .map(|tile| {
            Tile::from_fn(|row, col| {
                let x = (tile % 3) * 64 + col;
                let y = (tile / 3) * 64 + row;
                if tile % 2 == 0 && x < 130 && y < 65 {
                    sample(tile, row, col)
                } else {
                    P::NO_COVERAGE
                }
            })
        })
        .collect()
}

pub fn model() -> Frame<ModPixel> {
    let header = Header {
        domain: 250,
        bucket: 500_000,
        run_init_unix: 1_799_978_400,
        grid: Grid {
            lat0: 70_000_000,
            lon0: 179_750_000,
            dlat: 250_000,
            dlon: 250_000,
            nx: 130,
            ny: 65,
        },
    };
    let (x, y) = header.auxiliary_dimensions::<ModPixel>().unwrap();
    Frame {
        header,
        inputs: inputs(&[
            (11, 1_799_996_400),
            (11, 1_800_000_000),
            (12, 1_800_000_000),
        ]),
        tiles: tiles(|tile, row, col| {
            let k = ((row * 17 + col * 13 + tile * 23) % 251) as u32;
            let tot = ((3 * k + 1) % 251) as u8;
            ModPixel {
                low: quantize_fraction(k, 250).unwrap(),
                mid: if k % 7 == 0 {
                    255
                } else {
                    ((k + 80) % 251) as u8
                },
                high: ((2 * k) % 251) as u8,
                tot,
                top: if tot == 0 {
                    MISSING
                } else {
                    quantize_top(Some((k * 100 + 49) as i32))
                },
                cv: model_flags((k % 4) as u8, k % 3 == 0, ((k / 4) % 4) as u8).unwrap(),
            }
        }),
        vectors: (0..x * y)
            .map(|i| {
                if i % 31 == 0 {
                    Vector::MISSING
                } else {
                    Vector {
                        x: (i % 37) as i8 - 18,
                        y: (i % 27) as i8 - 13,
                    }
                }
            })
            .collect(),
    }
}

pub fn satellite() -> Frame<CldPixel> {
    Frame {
        header: Header {
            domain: 251,
            bucket: 2_000_000,
            run_init_unix: 0,
            grid: Grid {
                lat0: 69_975_000,
                lon0: 173_525_000,
                dlat: 50_000,
                dlon: 50_000,
                nx: 130,
                ny: 65,
            },
        },
        inputs: inputs(&[(1, 1_800_000_020), (5, 1_800_000_107)]),
        tiles: tiles(|tile, row, col| {
            let k = (row * 17 + col * 13 + tile * 23) % 251;
            if k % 11 == 0 {
                return CldPixel::NO_COVERAGE;
            }
            let phase = [Phase::Liquid, Phase::Ice, Phase::Mixed, Phase::Unknown][k % 4];
            CldPixel {
                tcf: quantize_fraction((k * 3 % 161) as u32, 160).unwrap(),
                top: quantize_top((k % 5 != 0).then_some((k * 100 + 50) as i32)),
                cls: classification(phase, (k % 8) as u8, k % 3 == 0).unwrap(),
                sq: satellite_quality((1 + (col + tile) % 5) as u8, (k % 32) as u8).unwrap(),
            }
        }),
        vectors: vec![
            Vector { x: 4, y: -8 },
            Vector::MISSING,
            Vector { x: 48, y: -48 },
            Vector::MISSING,
            Vector { x: 0, y: 0 },
            Vector::MISSING,
        ],
    }
}
