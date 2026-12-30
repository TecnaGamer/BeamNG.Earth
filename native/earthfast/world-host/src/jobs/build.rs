//! The jobs a worker is asked with, and the checks of what it answers. The host names the files.
use super::{Fault, Kind, Message};
use crate::world::revision::Session;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

/// The options of the session, as the worker's start needs them. Offline only so far.
#[derive(Clone, Debug)]
pub struct Options {
    /// VERSION of this program. Both halves come from one package.
    pub app: String,
    pub user_dir: PathBuf,
    pub cache_dir: PathBuf,
    /// The session's folder, in <user_dir>/temp/beamngEarth.
    pub out_dir: PathBuf,
    pub roads: bool,
    /// These three count only with roads.
    pub grading: bool,
    pub road_widths: bool,
    pub gas_stations: bool,
    pub surface: bool,
    pub sea: bool,
    pub regional_poles: String,
    pub bridge_profile: String,
    /// A level of Python's logging module.
    pub log_level: u8,
    pub blockcache_mb: u32,
}

impl Options {
    pub(super) fn init(&self, run: &Value) -> Result<Value, String> {
        let text = |p: &Path| {
            let text = p.to_str().filter(|_| p.is_absolute());
            text.map(str::to_owned)
                .ok_or(format!("not an absolute UTF-8 path: {}", p.display()))
        };
        Ok(json!({
            "v": 1, "app": self.app, "host_pid": std::process::id(), "offline": true,
            "user_dir": text(&self.user_dir)?, "cache_dir": text(&self.cache_dir)?,
            "out_dir": text(&self.out_dir)?, "roads": self.roads,
            "grading": self.roads && self.grading, "road_widths": self.roads && self.road_widths,
            "gas_stations": self.roads && self.gas_stations, "surface": self.surface, "sea": self.sea,
            "regional_poles": self.regional_poles, "bridge_profile": self.bridge_profile,
            "log_level": self.log_level, "blockcache_mb": self.blockcache_mb, "run": run,
        }))
    }
}

/// The height step and elevation zoom of an anchor, chosen as the Python server does.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Survey {
    pub q: f64,
    pub hm_zoom: u8,
}

/// Take the place as prepare::parse gives it: with the longitude wrapped there, the heights are those
/// of the Python server to the last step.
pub(super) fn survey_args((lat, lon): (f64, f64), size: usize) -> Value {
    json!({"lat": lat, "lon": lon, "size": size})
}

pub(super) fn survey(ok: &Message) -> Result<Survey, Fault> {
    let zoom = ok.get("hm_zoom").and_then(Value::as_u64);
    match (number(ok, "q")?, zoom) {
        (q, Some(zoom @ 10..=16)) if step(q) => Ok(Survey {
            q,
            hm_zoom: zoom as u8,
        }),
        (_, zoom) => Err(wrong(format!("survey: {ok:?}, zoom {zoom:?}"))),
    }
}

/// One terrain block of a session.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Block {
    /// One place for ever: the workers keep frames by it.
    pub anchor: u64,
    pub place: (f64, f64),
    pub survey: Survey,
    pub center: (f64, f64),
    pub size: usize,
    pub provisional: bool,
    /// Where the car stands in the anchor's frame.
    pub ground_at: (f64, f64),
}

/// A checked block. The game may read these files, the host owns all of paths.
#[derive(Debug, PartialEq)]
pub struct Built {
    pub heightmap: String,
    pub ter: String,
    /// One file name per material index, empty without surface.
    pub layers: Vec<String>,
    /// The indices into layers this block's .ter uses, in its order.
    pub materials: Vec<usize>,
    /// Can be coarser than the anchor's: a block with more relief than its step can hold.
    pub q: f64,
    pub z_base: f64,
    pub max_height: f64,
    /// None: the car stands outside this block.
    pub ground_z: Option<f64>,
    /// False: map data or land cover was missing.
    pub complete: bool,
    pub paths: Vec<PathBuf>,
}

/// The names of one attempt. A repeated job gets new ones.
pub(super) struct Names {
    stem: String,
    pub paths: Vec<PathBuf>,
}

impl Names {
    pub fn new(block: &Block, dir: &Path, serial: u64) -> Self {
        let (x, y) = (block.center.0 as i64, block.center.1 as i64);
        let stem = format!("hm_{}_{x}_{y}_{serial}", block.anchor);
        let masks = (0..Session::MAX_PATHS - 2).map(|i| format!("{stem}_m{i}.png"));
        let paths = [format!("{stem}.png"), format!("{stem}.ter")]
            .into_iter()
            .chain(masks)
            .map(|name| dir.join(name))
            .collect();
        Self { stem, paths }
    }

    pub fn args(&self, b: &Block) -> Value {
        json!({
            "aid": b.anchor, "lat": b.place.0, "lon": b.place.1, "hm_zoom": b.survey.hm_zoom,
            "q": b.survey.q, "cx": b.center.0, "cy": b.center.1, "size": b.size,
            "name": format!("{}.png", self.stem), "ter_name": format!("{}.ter", self.stem),
            "provisional": b.provisional, "ground_at": [b.ground_at.0, b.ground_at.1],
        })
    }

    /// Take nothing from the record that was not asked for.
    pub fn check(&self, b: &Block, ok: &Message) -> Result<Built, Fault> {
        let heightmap = format!("{}.png", self.stem);
        let ter = format!("{}.ter", self.stem);
        if text(ok, "heightmap")? != heightmap || text(ok, "ter")? != ter {
            return Err(wrong("other file names than asked for"));
        }
        if (number(ok, "cx")?, number(ok, "cy")?) != b.center || ok.contains_key("stale") {
            return Err(wrong("another block than asked for"));
        }
        let (q, z_base) = (number(ok, "q")?, number(ok, "zBase")?);
        let max_height = number(ok, "maxHeight")?;
        if !step(q) || q < b.survey.q || max_height != q * 65536. {
            return Err(wrong(format!("height step {q}, range {max_height}")));
        }
        let ground_z = match ok.get("groundZ") {
            Some(Value::Null) => None,
            _ => Some(number(ok, "groundZ")?),
        };
        for name in ["minU", "maxU"] {
            number(ok, name)?;
        }
        let flag = |name, missing| match ok.get(name) {
            None => Ok(missing),
            Some(Value::Bool(v)) => Ok(*v),
            Some(_) => Err(wrong(format!("{name} is not a flag"))),
        };
        // The surface's fields come together or not at all.
        let surface = ok.contains_key("layers");
        let layers = list(ok, "layers")?;
        let materials = list(ok, "mats")?;
        if surface
            && (!(20..=Session::MAX_PATHS - 2).contains(&layers.len())
                || !["mats", "surfaceComplete", "roadsComplete"]
                    .iter()
                    .all(|name| ok.contains_key(*name)))
        {
            return Err(wrong("surface fields are missing"));
        }
        let layers: Vec<String> = layers
            .iter()
            .enumerate()
            .map(|(i, name)| {
                Some(name.as_str()?.to_owned()).filter(|n| *n == format!("{}_m{i}.png", self.stem))
            })
            .collect::<Option<_>>()
            .ok_or_else(|| wrong("other layers than asked for"))?;
        let mut used = vec![false; layers.len()];
        let materials = materials
            .iter()
            .map(|v| {
                let i = usize::try_from(v.as_u64()?).ok()?;
                let used = used.get_mut(i)?;
                (!std::mem::replace(used, true)).then_some(i)
            })
            .collect::<Option<Vec<_>>>()
            .ok_or_else(|| wrong("material numbers"))?;
        for path in &self.paths[..2 + layers.len()] {
            // Not a link or a folder: the game reads it, and the host will delete it.
            if !path.symlink_metadata().is_ok_and(|m| m.is_file()) {
                return Err(wrong(format!("no file {}", path.display())));
            }
        }
        Ok(Built {
            heightmap,
            ter,
            layers,
            materials,
            q,
            z_base,
            max_height,
            ground_z,
            complete: flag("surfaceComplete", true)?
                & flag("roadsComplete", true)?
                & flag("seatComplete", true)?,
            paths: self.paths.clone(),
        })
    }
}

/// Fields of a block's record that this version knows. Others are logged once and ignored.
pub(super) const KNOWN: [&str; 21] = [
    "heightmap",
    "ter",
    "cx",
    "cy",
    "q",
    "zBase",
    "maxHeight",
    "groundZ",
    "minU",
    "maxU",
    "layers",
    "mats",
    "surfaceComplete",
    "roadsComplete",
    "seatComplete",
    "tunnelHoles",
    "provisional",
    "heightsMissed",
    "stages",
    "started",
    "finished",
];

/// The steps of heightmap.Q_LADDER.
fn step(q: f64) -> bool {
    (4..=10).any(|k| q * f64::from(1 << k) == 1.)
}

fn wrong(text: impl Into<String>) -> Fault {
    Fault::new(Kind::Answer, text)
}

fn number(ok: &Message, name: &str) -> Result<f64, Fault> {
    let got = ok.get(name).and_then(Value::as_f64);
    got.ok_or_else(|| wrong(format!("{name} is not a number")))
}

fn text<'a>(ok: &'a Message, name: &str) -> Result<&'a str, Fault> {
    let got = ok.get(name).and_then(Value::as_str);
    got.ok_or_else(|| wrong(format!("{name} is not a text")))
}

fn list<'a>(ok: &'a Message, name: &str) -> Result<&'a [Value], Fault> {
    match ok.get(name) {
        None => Ok(&[]),
        Some(Value::Array(v)) => Ok(v),
        Some(_) => Err(wrong(format!("{name} is not a list"))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    const BLOCK: Block = Block {
        anchor: 3,
        place: (1., 2.),
        survey: Survey {
            q: 1. / 512.,
            hm_zoom: 14,
        },
        center: (512., -512.),
        size: 1024,
        provisional: false,
        ground_at: (0., 0.),
    };

    fn record(names: &Names, layers: usize) -> Value {
        let layers: Vec<_> = (0..layers)
            .map(|i| format!("{}_m{i}.png", names.stem))
            .collect();
        json!({
            "heightmap": format!("{}.png", names.stem), "ter": format!("{}.ter", names.stem),
            "cx": 512, "cy": -512.0, "q": 0.0078125, "zBase": -8.0, "maxHeight": 512.0,
            "groundZ": null, "minU": 0.5, "maxU": 1.5, "layers": layers, "mats": [20, 0],
            "surfaceComplete": true, "roadsComplete": true, "tunnelHoles": 4, "new": 1,
        })
    }

    #[test]
    fn a_record_gives_only_what_was_asked_for() {
        let dir = std::env::temp_dir().join(format!("earth-record-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let names = Names::new(&BLOCK, &dir, 5);
        assert_eq!(names.stem, "hm_3_512_-512_5");
        assert_eq!(names.paths.len(), Session::MAX_PATHS);
        for path in &names.paths {
            fs::write(path, b"x").unwrap();
        }
        let good = record(&names, 21);
        let check = |record: &Value| names.check(&BLOCK, record.as_object().unwrap());
        let built = check(&good).unwrap();
        // A block with more relief than the anchor's step can hold has a coarser one.
        assert_eq!(
            (built.q, built.ground_z, built.complete),
            (1. / 128., None, true)
        );
        assert_eq!(
            (built.layers.len(), &built.materials[..]),
            (21, &[20, 0][..])
        );
        let with = |name: &str, value: Value| {
            let mut record = good.clone();
            record[name] = value;
            check(&record)
        };
        let layers = |change: &dyn Fn(&mut Vec<Value>)| {
            let mut list = good["layers"].as_array().unwrap().clone();
            change(&mut list);
            Value::Array(list)
        };
        for (name, value) in [
            ("heightmap", json!("hm_3_512_-512_6.png")),
            ("ter", json!("../hm_3_512_-512_5.ter")),
            ("cx", json!(513.)),
            ("cy", json!("-512")),
            ("q", json!(1. / 1024.)),
            ("q", json!(0.3)),
            ("q", json!(true)),
            ("maxHeight", json!(256.)),
            ("zBase", Value::Null),
            ("minU", json!([1])),
            ("groundZ", json!("9")),
            ("layers", json!("x")),
            ("layers", json!([])),
            ("layers", layers(&|l| l.truncate(19))),
            ("layers", layers(&|l| l.swap(0, 1))),
            (
                "layers",
                layers(&|l| l.push(json!("hm_3_512_-512_5_m21.png"))),
            ),
            ("layers", layers(&|l| l[4] = json!(4))),
            ("mats", json!([0, 21])),
            ("mats", json!([0, 0])),
            ("mats", json!([0.0])),
            ("mats", json!([-1])),
            ("roadsComplete", json!(1)),
            ("stale", json!("old")),
        ] {
            let got = with(name, value.clone()).map_err(|e| e.kind);
            assert_eq!(got, Err(Kind::Answer), "{name} {value}");
        }
        // Finer than the anchor's step, and no step of the ladder, each with its own range.
        for q in [1. / 1024., 3. / 512.] {
            let mut record = good.clone();
            record["q"] = json!(q);
            record["maxHeight"] = json!(q * 65536.);
            assert!(check(&record).is_err(), "{q}");
        }
        for name in good.as_object().unwrap().keys() {
            let mut record = good.clone();
            record.as_object_mut().unwrap().remove(name);
            let may = ["tunnelHoles", "new"].contains(&&**name);
            assert_eq!(check(&record).is_ok(), may, "{name}");
        }
        assert_eq!(
            with("q", json!(1. / 512.)).map_err(|e| e.kind),
            Err(Kind::Answer)
        );
        assert_eq!(with("groundZ", json!(7)).unwrap().ground_z, Some(7.));
        assert!(!with("roadsComplete", json!(false)).unwrap().complete);
        assert!(!with("seatComplete", json!(false)).unwrap().complete);

        // A block without surface, a missing file, and a folder in a file's place.
        let mut plain = good.clone();
        for name in ["layers", "mats", "surfaceComplete", "roadsComplete"] {
            plain.as_object_mut().unwrap().remove(name);
        }
        fs::remove_file(&names.paths[3]).unwrap();
        assert!(check(&good).is_err());
        assert_eq!(check(&plain).unwrap().layers, [""; 0]);
        fs::create_dir(&names.paths[3]).unwrap();
        assert!(check(&good).is_err());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_survey_gives_a_step_and_a_zoom() {
        let read = |q, zoom| {
            let ok = json!({"q": q, "hm_zoom": zoom});
            survey(ok.as_object().unwrap()).map_err(|e| e.kind)
        };
        for k in 4..=10 {
            let q = 1. / f64::from(1 << k);
            assert_eq!(read(json!(q), json!(15)), Ok(Survey { q, hm_zoom: 15 }));
        }
        for (q, zoom) in [
            (json!(0.125), json!(14)),
            (json!(1. / 2048.), json!(14)),
            (json!(0.), json!(14)),
            (json!(-0.0625), json!(14)),
            (json!(0.0625), json!(9)),
            (json!(0.0625), json!(17)),
            (json!(0.0625), json!(14.)),
            (Value::Null, json!(14)),
        ] {
            assert_eq!(read(q, zoom), Err(Kind::Answer));
        }
    }
}
