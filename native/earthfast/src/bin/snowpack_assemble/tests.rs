use super::*;
use crate::snow::{F_HOUR, F_MONTH, F_T2M, MISSING};
use crate::snowpack_inputs::{Forcing, GfsCell};
use std::sync::atomic::{AtomicUsize, Ordering};

pub fn temp() -> Stage {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    loop {
        let path = std::env::temp_dir().join(format!(
            "j2c-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        if fs::create_dir(&path).is_ok() {
            return Stage(path);
        }
    }
}

fn fixture_ground(dir: &Path, sources: &mut Sources) -> Ground {
    let mut index = serde_json::Map::new();
    let id = [33; 32];
    for (x, y, keys) in [
        (0u8, 10u8, &[(0u16, 160u16), (1, 160), (2, 160)][..]),
        (89, 10, &[(1436, 160), (1437, 160), (1439, 160)][..]),
    ] {
        let mut wr = Wr(b"BSGR".to_vec());
        wr.0.extend_from_slice(&[2, x, y]);
        wr.u16(keys.len() as u16);
        wr.0.extend_from_slice(&id);
        for &(ci, cj) in keys {
            wr.u16(ci);
            wr.u16(cj);
            wr.i16(850);
            wr.i16(1000);
            for _ in 0..2 {
                wr.u16(1); // one two-pixel run, the same elevation band
                wr.u16(2);
                wr.u32(3);
                wr.u16(2);
                wr.0.extend_from_slice(&[6, 0, 6, 255]); // flat, pole-facing
            }
        }
        let key = format!("{x}/{y}.bsg");
        index.insert(key.clone(), sha(&wr.0).into());
        atomic(&dir.join(key), &crate::deflate(&wr.0).unwrap()).unwrap();
    }
    let manifest = serde_json::to_vec(&serde_json::json!({
        "format": "BSGR-v2", "ground_id": snowpack::hex(&id), "inflated_sha256": index,
    }))
    .unwrap();
    atomic(&dir.join("manifest.json"), &manifest).unwrap();
    Ground::open(dir, &sha(&manifest), sources).unwrap()
}

fn fixture_clock(dir: &Path, start: u32, end: u32, sources: &mut Sources) -> Clock {
    let grid = vec![0u8; usize::from(CELLS_X) * usize::from(CELLS_Y) * 2];
    let json = serde_json::to_vec(&serde_json::json!({
        "format": "BSTZ-v1",
        "first": start, "last": end,
        "tzdata": "synthetic", "tzif_sha256": "1".repeat(64), "raster_sha256": sha(&grid),
        "zones": [["Fixture", [[start, -18_000]]]],
    }))
    .unwrap();
    let path = dir.join("clock.json");
    atomic(&path, &json).unwrap();
    atomic(&path.with_extension("u16"), &grid).unwrap();
    Clock::open(&path, &sha(&json), start, end, sources).unwrap()
}

#[test]
fn j2c_bsni_join_and_finish() {
    let d = temp();
    let mut sources = Sources::default();
    let h0 = snowpack::h0_parse("2027010100").unwrap();
    let start = h0 - COLD_CATCH;
    let end = h0 + 42;
    let ground = fixture_ground(&d.0.join("ground"), &mut sources);
    let clock = fixture_clock(&d.0, start, end - 1, &mut sources);
    let mut layout = Layout::new(h0, &ground, &clock, None, &mut sources).unwrap();
    let mut spool = ForcingSpool::new(
        File::options()
            .read(true)
            .write(true)
            .create_new(true)
            .open(d.0.join("spool"))
            .unwrap(),
        &layout,
        end,
    );
    let reference = h0 + 1;
    for valid in std::iter::once(reference).chain((start..end).filter(|&v| v != reference)) {
        spool
            .ingest(
                &mut layout,
                reference,
                valid,
                &clock.at(valid),
                |ci, _, hour, month| {
                    let mut fields = [0; NF];
                    fields[F_HOUR] = i32::from(hour);
                    fields[F_MONTH] = i32::from(month);
                    fields[F_T2M] = -500;
                    fields[F_DEPTH] = i32::from(ci);
                    if ci == 2 && valid == h0 + 1 {
                        return Ok(None);
                    }
                    Ok(Some(GfsCell {
                        forcing: Forcing {
                            z_cell: if ci == 1 && valid == h0 - 4 { 901 } else { 900 },
                            fields,
                        },
                        is_sea: ci == 0,
                    }))
                },
            )
            .unwrap();
    }
    let emit = |cell: &ground::Cell| {
        let today = ground::counts(cell, 20261231, &cell.ims, [2, 1].into_iter())?;
        let before = ground::counts(cell, 20261230, &cell.ims, [1, 1].into_iter())?;
        let clear = ground::counts(cell, 20261231, &cell.gibs, [1, 0].into_iter())?;
        Ok((today, before, clear, 1))
    };
    let inputs = d.0.join("inputs");
    write_inputs(&d.0, h0, &ground, &layout, spool, emit).unwrap();
    sources
        .add("https://example.invalid/weather#bytes=0-1", [42; 32])
        .unwrap();
    assert!(sources.write(&d.0, Some([0; 32])).is_err());
    assert!(!d.0.join("source-files.txt").exists());
    sources.write(&d.0, None).unwrap();
    let text = fs::read_to_string(d.0.join("expect.txt")).unwrap();
    assert_eq!(text, "0 10\n89 10\n");
    let starts = fs::read_to_string(d.0.join("starts.txt")).unwrap();
    assert_eq!(starts, format!("0 10 cold {start}\n89 10 cold {start}\n"));
    let rejected = fs::read_to_string(d.0.join("rejected-cells.txt")).unwrap();
    assert_eq!(
        rejected,
        "1 160 2026123120 orography_differs_from_h0\n2 160 2027010101 missing_gfs_cell\n"
    );
    let file = xy_path(&inputs, 0, 10, "bsi");
    let bytes = fs::read(&file).unwrap();
    let input = crate::decode_input(&bytes).unwrap();
    assert_eq!(crate::encode_input(&input).unwrap(), bytes);
    assert_eq!(input.ground, ground.id);
    assert_eq!(input.cells.len(), 1);
    assert_eq!(
        input.seeds,
        [(1437, 160, 900, 1437), (1439, 160, 900, 1439)]
    );
    let c = &input.cells[0];
    assert_eq!(
        (c.ci, c.cj, c.z_cell, c.zmin, c.zmax),
        (0, 160, 900, 850, 1000)
    );
    let band = |obs: &Obs| obs.counts[(6 - obs.k0) as usize];
    assert_eq!(band(&c.today), [1, 1, 0, 1]);
    assert_eq!(band(&c.before), [2, 0, 1, 0]);
    assert_eq!(band(&c.clear), [1, 0, 1, 0]);
    assert_eq!(c.clear_layer, 1);
    let rec = &c.forcing[COLD_CATCH as usize];
    assert_eq!((rec[F_HOUR], rec[F_MONTH]), (19, 12));
    assert_eq!(c.forcing[COLD_CATCH as usize + 5][F_MONTH], 1);
    let full = fs::read_to_string(d.0.join("source-files.txt")).unwrap();
    assert!(full.contains("https://example.invalid/weather#bytes=0-1 "));
    let compact = fs::read_to_string(d.0.join("sources.txt")).unwrap();
    assert!(compact.contains(&format!("source_inventory {}\n", sha(full.as_bytes()))));
    let out = d.0.join("out");
    for (x, y) in crate::parse_expect(&text).unwrap() {
        crate::shard_cmd(&xy_path(&inputs, x, y, "bsi"), None, &out).unwrap();
    }
    let report = crate::finish(&crate::FinishArgs {
        out: &out,
        h0,
        code_ref: "9b620b135",
        sources: crate::parse_sources(&compact).unwrap(),
        inputs_dir: &inputs,
        carry_dir: None,
        expect: &[(0, 10), (89, 10)],
        prev: None,
        goldens: false,
    });
    assert!(report.good, "{:?}", report.error);
    assert_eq!((report.shards_in, report.cells, report.rebuilt), (2, 4, 4));

    let next = Previous::open(&out, &mut Sources::default()).unwrap();
    let mut hashes = Sources::default();
    let carry_hour = h0 + CARRY_AFTER;
    assert_eq!(
        next.start(0, 10, carry_hour + CATCH_MAX, &ground.id, &mut hashes)
            .unwrap(),
        Some(carry_hour)
    );
    assert_eq!(
        next.start(0, 10, carry_hour + CATCH_MAX + 6, &ground.id, &mut hashes)
            .unwrap(),
        None
    );
    assert_eq!(
        next.start(0, 10, carry_hour, "changed-ground-id", &mut hashes)
            .unwrap(),
        None
    );
    assert_eq!(
        next.start(0, 11, carry_hour, &ground.id, &mut hashes)
            .unwrap(),
        None
    );
    assert!(next.start(0, 10, h0, &ground.id, &mut hashes).is_err());
}

#[test]
fn j2c_warm_cells_only_need_their_own_window() {
    let d = temp();
    let h0 = snowpack::SAMPLE_H0;
    let start = h0 - COLD_CATCH;
    let mut layout = Layout {
        plans: vec![
            Plan {
                x: 0,
                y: 0,
                sites: 0..1,
                start,
                warm: false,
            },
            Plan {
                x: 89,
                y: 0,
                sites: 1..2,
                start: h0,
                warm: true,
            },
        ],
        sites: vec![
            Site {
                ci: 0,
                cj: 0,
                zone: 0,
                z: None,
                rejected: None,
            },
            Site {
                ci: 1439,
                cj: 0,
                zone: 0,
                z: None,
                rejected: None,
            },
        ],
        by_coord: BTreeMap::from([((0, 0), 0), ((0, 1439), 1)]),
    };
    let mut spool = ForcingSpool::new(
        File::options()
            .read(true)
            .write(true)
            .create_new(true)
            .open(d.0.join("spool"))
            .unwrap(),
        &layout,
        h0 + 1,
    );
    for valid in [h0, start, start + 1] {
        spool
            .ingest(&mut layout, h0, valid, &[(0, 1)], |ci, _, _, _| {
                Ok(Some(GfsCell {
                    forcing: Forcing {
                        z_cell: if ci == 1439 && valid == start {
                            1001
                        } else {
                            1000
                        },
                        fields: [MISSING; NF],
                    },
                    is_sea: false,
                }))
            })
            .unwrap();
    }
    assert!(layout.sites.iter().all(|s| s.rejected.is_none()));
    assert!(layout
        .seeds(&layout.plans[0], &spool.depths[&start])
        .is_empty());
    assert_eq!(
        layout.seeds(&layout.plans[1], &spool.depths[&h0]),
        [(0, 0, 1000, MISSING)]
    );
}

#[test]
fn j2c_global_ims_retains_band_inputs() {
    let gz = include_bytes!("../../snowpack_inputs/fixtures/ims2026060_1km_GIS_v1.3.tif.gz");
    let mut log = Vec::new();
    let raster =
        crate::snowpack_inputs::read_ims_raster(20260301, gz, &mut |source| log.push(source))
            .unwrap();
    let side = crate::snowobs::IMS_N;
    assert_eq!((raster.rows, raster.cols), (side, side));
    assert_eq!((raster.at(0, 2), raster.at(1, 1)), (Some(2), Some(3)));
    assert_eq!(log.len(), 1);
    assert_eq!(log[0].sha256, snowpack::sha256(gz));
}
