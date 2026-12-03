use super::*;
use crate::snow::F_T2M;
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

/// One synthetic assembly over the fixture ground (two shards, three cells each, cj 160), cold from H0 - 240.
struct Run {
    d: Stage,
    sources: Sources,
    ground: Ground,
    h0: u32,
    start: u32,
    result: Result<(), String>,
}

/// The fixture's GFS cell: T2M varies by cell and hour, F_DEPTH is ci (the seeds show it).
fn gfs(ci: u16, cj: u16, valid: u32, hour: u8, month: u8, z_cell: i16, is_sea: bool) -> GfsCell {
    let mut fields = [0; NF];
    fields[F_HOUR] = i32::from(hour);
    fields[F_MONTH] = i32::from(month);
    fields[F_T2M] =
        -500 + i32::from(ci % 10) * 7 + (i32::from(cj) - 160) * 3 + (valid % 24) as i32 * 10;
    fields[F_DEPTH] = i32::from(ci);
    GfsCell {
        forcing: Forcing { z_cell, fields },
        is_sea,
    }
}

fn run(weather: impl Fn(u16, u16, u32, u8, u8) -> Option<GfsCell>) -> Run {
    let d = temp();
    let mut sources = Sources::default();
    let h0 = snowpack::h0_parse("2027010100").unwrap();
    let start = h0 - COLD_CATCH;
    let end = h0 + u32::from(WINDOW_HOURS) + SNOW_LOOKAHEAD as u32;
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
        start,
        end,
    );
    let emit = |cell: &ground::Cell| {
        let today = ground::counts(cell, 20261231, &cell.ims, [2, 1].into_iter())?;
        let before = ground::counts(cell, 20261230, &cell.ims, [1, 1].into_iter())?;
        let clear = ground::counts(cell, 20261231, &cell.gibs, [1, 0].into_iter())?;
        Ok((today, before, clear, 1))
    };
    let reference = h0 + 1;
    let result = (|| {
        for valid in std::iter::once(reference).chain((start..end).filter(|&v| v != reference)) {
            spool.ingest(
                &mut layout,
                reference,
                valid,
                &clock.at(valid),
                |ci, cj, hour, month| Ok(weather(ci, cj, valid, hour, month)),
            )?;
        }
        write_inputs(&d.0, h0, &ground, &layout, spool, emit)
    })();
    Run {
        d,
        sources,
        ground,
        h0,
        start,
        result,
    }
}

fn input(r: &Run, x: u16, y: u16) -> Input {
    crate::decode_input(&fs::read(xy_path(&r.d.0.join("inputs"), x, y, "bsi")).unwrap()).unwrap()
}

fn body(r: &Run, name: &str) -> String {
    let text = fs::read_to_string(r.d.0.join(name)).unwrap();
    text.lines()
        .filter(|l| !l.starts_with('#'))
        .map(|l| format!("{l}\n"))
        .collect()
}

/// Every record but the local clock.
fn weather_of(mut rec: Rec) -> Rec {
    rec[F_HOUR] = 0;
    rec[F_MONTH] = 0;
    rec
}

#[test]
fn j2c_bsni_join_island_and_finish() {
    // (0,160) is an island on sea forcing; (2,160) misses H0's f001 (its reference hour); (1,160) has a changed
    // orography at H0 - 4. All three stay, the two gaps hold the previous hour.
    let mut r = run(|ci, cj, valid, hour, month| {
        let h0 = snowpack::h0_parse("2027010100").unwrap();
        if ci == 2 && valid == h0 + 1 {
            return None;
        }
        let z = if ci == 1 && valid == h0 - 4 { 901 } else { 900 };
        Some(gfs(ci, cj, valid, hour, month, z, ci == 0))
    });
    r.result.clone().unwrap();
    let (h0, start) = (r.h0, r.start);
    let d = &r.d.0;
    let inputs = d.join("inputs");
    r.sources
        .add("https://example.invalid/weather#bytes=0-1", [42; 32])
        .unwrap();
    assert!(r.sources.write(d, Some([0; 32])).is_err());
    assert!(!d.join("source-files.txt").exists());
    r.sources.write(d, None).unwrap();
    let text = fs::read_to_string(d.join("expect.txt")).unwrap();
    assert_eq!(text, "0 10\n89 10\n");
    let starts = fs::read_to_string(d.join("starts.txt")).unwrap();
    assert_eq!(starts, format!("0 10 cold {start}\n89 10 cold {start}\n"));
    assert!(!d.join("rejected-cells.txt").exists());
    let nrec = (COLD_CATCH + u32::from(WINDOW_HOURS)) as usize + SNOW_LOOKAHEAD;
    let n3 = 3 * nrec;
    assert_eq!(
        body(&r, "forcing-stats.txt"),
        format!("0 10 3 {n3} 2 2 1\n89 10 3 {n3} 0 0 0\ntotal - 6 {} 2 2 1\n", 2 * n3)
    );
    assert_eq!(body(&r, "filled-cells.txt"), "1 160 1 0 1 0\n2 160 1 1 0 0\n");
    let bytes = fs::read(xy_path(&inputs, 0, 10, "bsi")).unwrap();
    let input = crate::decode_input(&bytes).unwrap();
    assert_eq!(crate::encode_input(&input).unwrap(), bytes);
    assert_eq!(input.ground, r.ground.id);
    assert_eq!(input.adapter, ADAPTER_VERSION);
    assert_eq!(input.cells.len(), 3);
    assert_eq!(
        input.seeds,
        [(1437, 160, 900, 1437), (1439, 160, 900, 1439)]
    );
    let c = &input.cells[0];
    assert_eq!(
        (c.ci, c.cj, c.z_cell, c.zmin, c.zmax, c.sea, c.filled),
        (0, 160, 900, 850, 1000, true, 0)
    );
    let band = |obs: &Obs| obs.counts[(6 - obs.k0) as usize];
    assert_eq!(band(&c.today), [1, 1, 0, 1]);
    assert_eq!(band(&c.before), [2, 0, 1, 0]);
    assert_eq!(band(&c.clear), [1, 0, 1, 0]);
    assert_eq!(c.clear_layer, 1);
    let rec = &c.forcing[COLD_CATCH as usize];
    assert_eq!((rec[F_HOUR], rec[F_MONTH]), (19, 12));
    assert_eq!(c.forcing[COLD_CATCH as usize + 5][F_MONTH], 1);
    // The orography gap holds H0 - 5's weather on its own clock.
    let c1 = &input.cells[1];
    assert_eq!((c1.ci, c1.z_cell, c1.sea, c1.filled), (1, 900, false, 1));
    let at = |v: u32| (v - start) as usize;
    assert_eq!(weather_of(c1.forcing[at(h0 - 4)]), weather_of(c1.forcing[at(h0 - 5)]));
    assert_ne!(c1.forcing[at(h0 - 4)][F_T2M], c1.forcing[at(h0 - 3)][F_T2M]);
    assert_eq!(c1.forcing[at(h0 - 4)][F_HOUR], c1.forcing[at(h0 - 5)][F_HOUR] + 1);
    // The cell without its reference hour takes the first valid orography and holds H0's record at H0 + 1.
    let c2 = &input.cells[2];
    assert_eq!((c2.ci, c2.z_cell, c2.filled), (2, 900, 1));
    assert_eq!(weather_of(c2.forcing[at(h0 + 1)]), weather_of(c2.forcing[at(h0)]));
    assert_eq!(c2.forcing[at(h0 + 1)][F_HOUR], (c2.forcing[at(h0)][F_HOUR] + 1) % 24);
    assert_eq!(
        input_seeds(&r, 89, 10),
        [(0, 160, 900, 0), (1, 160, 900, 1), (2, 160, 900, 2)]
    );
    let full = fs::read_to_string(d.join("source-files.txt")).unwrap();
    assert!(full.contains("https://example.invalid/weather#bytes=0-1 "));
    let compact = fs::read_to_string(d.join("sources.txt")).unwrap();
    assert!(compact.contains(&format!("source_inventory {}\n", sha(full.as_bytes()))));
    let out = d.join("out");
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
    assert_eq!((report.shards_in, report.cells, report.rebuilt), (2, 6, 6));
    assert_eq!((report.filled, report.filled_cells, report.sea_forcing), (2, 2, 1));
    assert_eq!(report.adapter, Some(ADAPTER_VERSION));

    let next = Previous::open(&out, &mut Sources::default()).unwrap();
    let mut hashes = Sources::default();
    let carry_hour = h0 + CARRY_AFTER;
    let ground = &r.ground;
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

fn input_seeds(r: &Run, x: u16, y: u16) -> Vec<(u16, u16, i16, i32)> {
    input(r, x, y).seeds
}

#[test]
fn j2c_adapter_keys_the_carry() {
    let r = run(|ci, cj, valid, hour, month| Some(gfs(ci, cj, valid, hour, month, 900, false)));
    r.result.clone().unwrap();
    assert_eq!(ADAPTER_VERSION, 5);
    // A previous build made by another adapter: its carry is never continued.
    let mut other = input(&r, 0, 10);
    assert_eq!(other.adapter, ADAPTER_VERSION);
    other.adapter = ADAPTER_VERSION + 1;
    let inputs = r.d.0.join("other-inputs");
    atomic(&xy_path(&inputs, 0, 10, "bsi"), &crate::encode_input(&other).unwrap()).unwrap();
    let out = r.d.0.join("other-out");
    crate::shard_cmd(&xy_path(&inputs, 0, 10, "bsi"), None, &out).unwrap();
    let report = crate::finish(&crate::FinishArgs {
        out: &out,
        h0: r.h0,
        code_ref: "test",
        sources: vec![],
        inputs_dir: &inputs,
        carry_dir: None,
        expect: &[(0, 10)],
        prev: None,
        goldens: false,
    });
    assert!(report.good, "{:?}", report.error);
    assert_eq!(report.adapter, Some(ADAPTER_VERSION + 1));
    let prev = Previous::open(&out, &mut Sources::default()).unwrap();
    let carry_hour = r.h0 + CARRY_AFTER;
    let carry = fs::read(xy_path(&out.join("carry"), 0, 10, "bsc")).unwrap();
    assert_eq!(
        crate::carry_check(&carry, &r.ground.id, ADAPTER_VERSION + 1),
        Ok(carry_hour)
    );
    assert_eq!(
        prev.start(0, 10, carry_hour, &r.ground.id, &mut Sources::default())
            .unwrap(),
        None
    );
}

#[test]
fn j2c_fill_neighbour_mean_and_failures() {
    // No record to hold at the first hour of a cold start (nothing before H0 - 240): the ring-1 mean.
    let r = run(|ci, cj, valid, hour, month| {
        let start = snowpack::h0_parse("2027010100").unwrap() - COLD_CATCH;
        (ci != 1 || valid != start).then(|| gfs(ci, cj, valid, hour, month, 900, false))
    });
    r.result.clone().unwrap();
    let c1 = input(&r, 0, 10).cells[1].clone();
    assert_eq!((c1.ci, c1.filled, c1.z_cell), (1, 1, 900));
    let mut want = [MISSING; NF];
    let ring: Vec<Rec> = [(0, 159), (1, 159), (2, 159), (0, 160), (2, 160), (0, 161), (1, 161), (2, 161)]
        .iter()
        .map(|&(ci, cj)| gfs(ci, cj, r.start, 0, 1, 900, false).forcing.fields)
        .collect();
    for (f, w) in want.iter_mut().enumerate() {
        let sum: i64 = ring.iter().map(|rec| i64::from(rec[f])).sum();
        *w = (2 * sum + 8).div_euclid(16) as i32;
    }
    assert_eq!(weather_of(c1.forcing[0]), weather_of(want));
    assert_eq!(want[F_T2M], -500 + 7 + (r.start % 24) as i32 * 10);
    let c0 = &input(&r, 0, 10).cells[0];
    assert_eq!((c1.forcing[0][F_HOUR], c1.forcing[0][F_MONTH]), (c0.forcing[0][F_HOUR], c0.forcing[0][F_MONTH]));
    assert_eq!(body(&r, "filled-cells.txt"), "1 160 1 1 0 0\n");

    // A regional outage: no record to hold and no valid neighbour fails the assembly, writes no expect.txt.
    let r = run(|ci, cj, valid, hour, month| {
        let start = snowpack::h0_parse("2027010100").unwrap() - COLD_CATCH;
        let out = valid == start && ci <= 2 && (159..=161).contains(&cj);
        (!out).then(|| gfs(ci, cj, valid, hour, month, 900, false))
    });
    let e = r.result.unwrap_err();
    assert!(e.contains("cell (1,160)") && e.contains("no valid ring-1 neighbour"), "{e}");
    assert!(!r.d.0.join("expect.txt").exists());

    // Holds keep every cell, but over J2b's FILL_PERMILLE of the build's cell-records the assembly fails.
    let r = run(|ci, cj, valid, hour, month| {
        let start = snowpack::h0_parse("2027010100").unwrap() - COLD_CATCH;
        (ci != 1 || valid == start || valid % 6 == 0).then(|| gfs(ci, cj, valid, hour, month, 900, false))
    });
    let e = r.result.unwrap_err();
    assert!(e.contains("cell-records filled, over 10 permille"), "{e}");
    assert!(!r.d.0.join("expect.txt").exists());
}

#[test]
fn j2c_orography_upgrade_aborts_while_spooling() {
    let h0 = snowpack::h0_parse("2027010100").unwrap();
    let start = h0 - COLD_CATCH;
    let last_archive = std::cell::Cell::new(start);
    let run = run(|ci, cj, valid, hour, month| {
        if valid <= h0 {
            last_archive.set(valid);
        }
        let z = if valid <= h0 { 899 } else { 900 };
        Some(gfs(ci, cj, valid, hour, month, z, false))
    });
    let n = 6 * (COLD_CATCH + u32::from(WINDOW_HOURS) + SNOW_LOOKAHEAD as u32);
    let over = n / 100 + 1;
    let error = run.result.unwrap_err();
    assert!(
        error.contains(&format!("{over} of {n} cell-records filled")),
        "{error}"
    );
    assert!(error.contains("Orography"), "{error}");
    assert_eq!(last_archive.get(), start + (over - 1) / 6);
    // The reference is spooled out of order, but the failing archive row is never written.
    let mut spool = File::open(run.d.0.join("spool")).unwrap();
    spool
        .seek(SeekFrom::Start(
            u64::from(last_archive.get() - start) * 6 * RECORD_BYTES as u64,
        ))
        .unwrap();
    let mut row = vec![255; 6 * RECORD_BYTES];
    spool.read_exact(&mut row).unwrap();
    assert!(row.iter().all(|&b| b == 0));
    assert!(!run.d.0.join("inputs").exists());
}

#[test]
fn j2c_sea_flag_and_change() {
    // The island keeps its sea forcing; an hour whose sea flag flips is a gap that holds the hour before.
    let r = run(|ci, cj, valid, hour, month| {
        let h0 = snowpack::h0_parse("2027010100").unwrap();
        let sea = (ci == 0) != (ci == 0 && valid == h0 + 10);
        Some(gfs(ci, cj, valid, hour, month, 900, sea))
    });
    r.result.clone().unwrap();
    let c0 = input(&r, 0, 10).cells[0].clone();
    assert_eq!((c0.ci, c0.sea, c0.filled), (0, true, 1));
    let at = |v: u32| (v - r.start) as usize;
    assert_eq!(weather_of(c0.forcing[at(r.h0 + 10)]), weather_of(c0.forcing[at(r.h0 + 9)]));
    assert_eq!(body(&r, "filled-cells.txt"), "0 160 1 0 0 1\n");
    assert!(body(&r, "forcing-stats.txt").contains("total - 6 "));
    assert!(input(&r, 89, 10).cells.iter().all(|c| !c.sea && c.filled == 0));
}

fn plain(z_cell: i16) -> GfsCell {
    let mut fields = [0; NF];
    fields[F_DEPTH] = MISSING;
    fields[F_MONTH] = 1;
    GfsCell {
        forcing: Forcing { z_cell, fields },
        is_sea: false,
    }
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
        sites: vec![Site::new(0, 0, 0), Site::new(1439, 0, 0)],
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
        start,
        h0 + 1,
    );
    for valid in [h0, start, start + 1] {
        spool
            .ingest(&mut layout, h0, valid, &[(0, 1)], |ci, _, _, _| {
                Ok(Some(plain(if ci == 1439 && valid == start { 1001 } else { 1000 })))
            })
            .unwrap();
    }
    assert!(layout.sites.iter().all(|s| s.gaps == [0; 3]));
    assert!(spool.neighbours.is_empty());
    assert!(layout
        .seeds(&layout.plans[0], &spool.depths[&start])
        .is_empty());
    assert_eq!(
        layout.seeds(&layout.plans[1], &spool.depths[&h0]),
        [(0, 0, 1000, MISSING)]
    );
}

#[test]
fn j2c_warm_gap_holds_before_its_start() {
    // A warm shard starting at H0 - 12 misses its first hour: the hold reaches back before the input's start.
    let d = temp();
    let h0 = snowpack::SAMPLE_H0;
    let floor = h0 - COLD_CATCH;
    let begin = h0 - 12;
    let end = begin + 100; // One filled record is exactly the one-percent limit.
    let mut layout = Layout {
        plans: vec![Plan {
            x: 0,
            y: 0,
            sites: 0..1,
            start: begin,
            warm: true,
        }],
        sites: vec![Site::new(0, 0, 0)],
        by_coord: BTreeMap::from([((0, 0), 0)]),
    };
    let mut spool = ForcingSpool::new(
        File::options()
            .read(true)
            .write(true)
            .create_new(true)
            .open(d.0.join("spool"))
            .unwrap(),
        &layout,
        floor,
        end,
    );
    assert_eq!(spool.start, begin - FILL_HOLD_H as u32);
    let reference = h0;
    for valid in std::iter::once(reference).chain((spool.start..end).filter(|&v| v != reference)) {
        let local = [((valid % 24) as u8, 1u8)];
        spool
            .ingest(&mut layout, reference, valid, &local, |_, _, hour, _| {
                Ok((valid != begin).then(|| {
                    let mut c = plain(1000);
                    c.forcing.fields[F_HOUR] = i32::from(hour);
                    c.forcing.fields[F_T2M] = valid as i32 % 1000;
                    c
                }))
            })
            .unwrap();
    }
    assert_eq!(layout.sites[0].gaps, [1, 0, 0]);
    assert!(spool.neighbours.is_empty());
    let plan = &layout.plans[0];
    let series = spool.records(plan).unwrap().remove(0);
    assert_eq!(series.own.len(), (end - spool.start) as usize);
    let lead = FILL_HOLD_H;
    let (forcing, filled) =
        crate::fill_gaps(&series.own, &spool.neighbour_series(0, spool.start), &series.clock, lead).unwrap();
    assert_eq!((forcing.len(), filled), (100, 1));
    assert_eq!(forcing[0][F_T2M], (begin - 1) as i32 % 1000);
    assert_eq!(forcing[0][F_HOUR], (begin % 24) as i32);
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
