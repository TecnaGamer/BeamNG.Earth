//! BNJ1 offline jobs. The wire decoder must distinguish integers, floats,
//! booleans and arrays. The active grid supplies the allowed block sizes.
pub const SURVEY: [&str; 3] = ["lat", "lon", "size"];
pub const BUILD: [&str; 12] = [
    SURVEY[0],
    SURVEY[1],
    SURVEY[2],
    "aid",
    "hm_zoom",
    "q",
    "cx",
    "cy",
    "name",
    "ter_name",
    "provisional",
    "ground_at",
];

#[derive(Debug, Clone)]
pub enum Value {
    Whole(i64),
    Number(f64),
    Text(String),
    Flag(bool),
    Pair(f64, f64),
    Invalid,
}

#[derive(Debug, PartialEq)]
pub enum Refusal {
    Field(&'static str),
    Size(i64),
    Step(f64),
    Names,
    Place(i64),
}

impl Value {
    fn number(self, key: &'static str, limit: f64) -> Result<f64, Refusal> {
        let v = match self {
            Self::Whole(i) => i as f64,
            Self::Number(x) => x,
            _ => return Err(Refusal::Field(key)),
        };
        if v.abs() <= limit {
            Ok(v)
        } else {
            Err(Refusal::Field(key))
        }
    }

    fn integer(self, key: &'static str, low: i64, high: i64) -> Result<i64, Refusal> {
        match self {
            Self::Whole(i) if (low..=high).contains(&i) => Ok(i),
            _ => Err(Refusal::Field(key)),
        }
    }

    fn filename(self, key: &'static str) -> Result<String, Refusal> {
        match self {
            Self::Text(s)
                if (1..=120).contains(&s.len())
                    && s.bytes().all(|b| {
                        b.is_ascii_lowercase()
                            || b.is_ascii_digit()
                            || matches!(b, b'_' | b'.' | b'-')
                    }) =>
            {
                Ok(s)
            }
            _ => Err(Refusal::Field(key)),
        }
    }
}

#[derive(Debug)]
pub struct Survey {
    pub lat: f64,
    pub lon: f64,
    pub size: i64,
}

impl Survey {
    fn fields([lat, lon, size]: [Value; 3]) -> Result<Self, Refusal> {
        // Longitude was wrapped by the host. Rounding or wrapping it again
        // can shift a single elevation sample by a height step.
        Ok(Self {
            lat: lat.number("lat", 90.)?,
            lon: lon.number("lon", 180.)?,
            size: size.integer("size", 1, 4096)?,
        })
    }

    fn check_grid(&self, sizes: &[i64]) -> Result<(), Refusal> {
        if sizes.contains(&self.size) {
            Ok(())
        } else {
            Err(Refusal::Size(self.size))
        }
    }

    pub fn parse(values: [Value; 3], sizes: &[i64]) -> Result<Self, Refusal> {
        let survey = Self::fields(values)?;
        survey.check_grid(sizes)?;
        Ok(survey)
    }
}

#[derive(Debug)]
pub struct Build {
    pub survey: Survey,
    pub aid: i64,
    pub hm_zoom: i64,
    pub q: f64,
    pub cx: f64,
    pub cy: f64,
    pub name: String,
    pub ter_name: String,
    pub provisional: bool,
    pub ground_at: (f64, f64),
}

impl Build {
    pub fn parse(values: [Value; 12], sizes: &[i64], steps: &[f64]) -> Result<Self, Refusal> {
        let [lat, lon, size, aid, zoom, q, cx, cy, name, ter_name, provisional, ground_at] = values;
        // All individual fields precede any cross-field refusal.
        let survey = Survey::fields([lat, lon, size])?;
        let aid = aid.integer("aid", 1, (1 << 53) - 1)?;
        let hm_zoom = zoom.integer("hm_zoom", 10, 16)?;
        let q = q.number("q", 1.)?;
        let cx = cx.number("cx", 1e6)?;
        let cy = cy.number("cy", 1e6)?;
        let name = name.filename("name")?;
        let ter_name = ter_name.filename("ter_name")?;
        let Value::Flag(provisional) = provisional else {
            return Err(Refusal::Field("provisional"));
        };
        let ground_at = match ground_at {
            Value::Pair(x, y) if x.is_finite() && y.is_finite() => (x, y),
            _ => return Err(Refusal::Field("ground_at")),
        };
        survey.check_grid(sizes)?;
        if !steps.contains(&q) {
            return Err(Refusal::Step(q));
        }
        let prefix = format!("hm_{aid}_{}_{}_", cx as i64, cy as i64);
        let stem = name.strip_suffix(".png").ok_or(Refusal::Names)?;
        let serial = stem.strip_prefix(&prefix).ok_or(Refusal::Names)?;
        if !(1..=19).contains(&serial.len())
            || !serial.bytes().all(|b| b.is_ascii_digit())
            || ter_name.strip_suffix(".ter") != Some(stem)
        {
            return Err(Refusal::Names);
        }
        Ok(Self {
            survey,
            aid,
            hm_zoom,
            q,
            cx,
            cy,
            name,
            ter_name,
            provisional,
            ground_at,
        })
    }

    // A worker caches frames and graders by anchor ID alone.
    pub fn check_place(&self, previous: Option<(f64, f64)>) -> Result<(f64, f64), Refusal> {
        let place = (self.survey.lat, self.survey.lon);
        if previous.is_some_and(|p| p != place) {
            Err(Refusal::Place(self.aid))
        } else {
            Ok(place)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        Build, Refusal, Survey,
        Value::{self, *},
    };

    fn job() -> [Value; 12] {
        [
            Whole(0),
            Number(36.900000000000006),
            Whole(512),
            Whole(7),
            Whole(16),
            Number(1. / 128.),
            Number(-0.5),
            Number(-9.9),
            Text("hm_7_0_-9_009.png".into()),
            Text("hm_7_0_-9_009.ter".into()),
            Flag(true),
            Pair(-0., f64::MAX),
        ]
    }

    #[test]
    fn host_longitude_and_truncated_centres() {
        let b = Build::parse(job(), &[512, 1024], &[1. / 128.]).unwrap();
        assert_eq!(b.check_place(None), Ok((0., 36.900000000000006)));
        assert_eq!(b.check_place(Some((-0., 36.9))), Err(Refusal::Place(7)));
        assert!(b.ground_at.0.is_sign_negative());
        assert_eq!(b.ground_at.1, f64::MAX);
    }

    #[test]
    fn individual_fields_before_grid_step_and_names() {
        let mut v = job();
        v[8] = Text("wrong.png".into());
        for (sizes, steps, error) in [
            (&[1024][..], &[][..], Refusal::Size(512)),
            (&[512], &[], Refusal::Step(1. / 128.)),
            (&[512], &[1. / 128.], Refusal::Names),
        ] {
            assert_eq!(Build::parse(v.clone(), sizes, steps).unwrap_err(), error);
        }
        v[11] = Pair(f64::NAN, 0.);
        assert_eq!(
            Build::parse(v, &[], &[]).unwrap_err(),
            Refusal::Field("ground_at")
        );
    }

    #[test]
    fn reject_float_size_and_nonfinite_coordinates() {
        for (lat, size, name) in [
            (Whole(1), Number(1024.), "size"),
            (Number(f64::INFINITY), Whole(512), "lat"),
            (Flag(true), Whole(512), "lat"),
        ] {
            assert_eq!(
                Survey::parse([lat, Whole(0), size], &[512, 1024]).unwrap_err(),
                Refusal::Field(name)
            );
        }
    }
}
