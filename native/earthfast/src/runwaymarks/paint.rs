//! Airport paint in runway-local coordinates. One row per two-node DecalRoad.
//! Keep arithmetic and emission order stable for tile and preview consumers.
use crate::dm::Dm;
use crate::py_hypot;

#[derive(Debug, PartialEq, Eq)]
pub(super) enum PaintError {
    Memory,
    Overflow(&'static str),
    Value(&'static str),
    NoBand,
    /// This end's identifier or heading gives no designation.
    Designation(usize),
}

impl From<std::collections::TryReserveError> for PaintError {
    fn from(_: std::collections::TryReserveError) -> Self {
        Self::Memory
    }
}

// Each count is already integral. A saturating cast would silently turn
// infinity into usize::MAX and NaN into zero.
fn count(n: f64) -> Result<usize, PaintError> {
    if n.is_nan() {
        return Err(PaintError::Value("cannot convert float NaN to integer"));
    }
    if n.is_infinite() {
        return Err(PaintError::Overflow(
            "cannot convert float infinity to integer",
        ));
    }
    if n >= usize::MAX as f64 {
        return Err(PaintError::Memory);
    }
    Ok(n as usize)
}

pub(super) struct Row {
    pub kind: &'static str,
    pub end: Option<&'static str>,
    pub color: &'static str,
    pub coords: [f64; 5],
    // The displaced-threshold arrows inherited NumPy scalars from arange.
    pub np_s: [bool; 2],
}

#[derive(Default)]
pub(super) struct EndData {
    pub disp: f64,
    // A np.float64 displacement makes every coordinate taken from this threshold one too.
    pub numpy: bool,
    pub ignored: bool,
    /// None where the identifier or heading was refused.
    pub text: Option<String>,
    pub guessed_ident: Option<String>,
}

// Python rounds the exact binary input to the nearest decimal. Scaling can
// manufacture a tie, so use the multiplication residual only on a half step.
pub(super) fn round4(x: f64) -> f64 {
    let scaled = x * 10_000.0;
    if scaled.abs() >= (1u64 << 52) as f64 {
        // Scaling can round straight to an integer here. Once one ulp is
        // wider than a decimal step, rounding cannot change the input.
        return if x.abs() < (1u64 << 39) as f64 {
            format!("{x:.4}").parse().unwrap_or(x)
        } else {
            x
        };
    }
    let rounded = if scaled.fract().abs() == 0.5 {
        let err = x.dmul_add(10_000.0, -scaled);
        if err > 0.0 {
            scaled.ceil()
        } else if err < 0.0 {
            scaled.floor()
        } else {
            scaled.round_ties_even()
        }
    } else {
        scaled.round_ties_even()
    };
    rounded / 10_000.0
}

pub(super) fn np_round4(x: f64) -> f64 {
    (x * 10_000.0).round_ties_even() / 10_000.0
}

pub(super) fn stripes(w: f64) -> usize {
    if w < 23.0 {
        4
    } else if w < 30.0 {
        6
    } else if w < 45.0 {
        8
    } else if w < 60.0 {
        12
    } else {
        16
    }
}

type Point = (f64, f64);
type Segment = (Point, Point);

// Seven-segment digits, followed by the L/C/R side letters.
// Coordinates are in a unit box as seen from the approach.
pub(super) fn segments(ch: char) -> Option<&'static [[f64; 4]]> {
    const A: [f64; 4] = [0., 1., 1., 1.];
    const B: [f64; 4] = [1., 1., 1., 0.5];
    const C: [f64; 4] = [1., 0.5, 1., 0.];
    const D: [f64; 4] = [0., 0., 1., 0.];
    const E: [f64; 4] = [0., 0., 0., 0.5];
    const F: [f64; 4] = [0., 0.5, 0., 1.];
    const G: [f64; 4] = [0., 0.5, 1., 0.5];
    Some(match ch {
        '0' => &[A, B, C, D, E, F],
        '1' => &[B, C],
        '2' => &[A, B, G, E, D],
        '3' => &[A, B, G, C, D],
        '4' => &[F, G, B, C],
        '5' => &[A, F, G, C, D],
        '6' => &[A, F, G, E, D, C],
        '7' => &[A, B, C],
        '8' => &[A, B, C, D, E, F, G],
        '9' => &[A, B, C, D, F, G],
        'L' => &[[0., 1., 0., 0.], D],
        'C' => &[[1., 1., 0., 1.], [0., 1., 0., 0.], D],
        'R' => &[
            [0., 0., 0., 1.],
            A,
            B,
            [1., 0.5, 0., 0.5],
            [0.3, 0.5, 1., 0.],
        ],
        _ => return None,
    })
}

fn draw(
    ch: char,
    x0: f64,
    y0: f64,
    w: f64,
    h: f64,
    sw: f64,
) -> Option<impl Iterator<Item = Segment>> {
    let (ix, iy) = (w - sw, h - sw);
    let (x, y) = (x0 + sw / 2., y0 + sw / 2.);
    Some(segments(ch)?.iter().map(move |&[ax, ay, bx, by]| {
        let (px, py) = (x + ax * ix, y + ay * iy);
        let (qx, qy) = (x + bx * ix, y + by * iy);
        let (dx, dy) = (qx - px, qy - py);
        let len = py_hypot(dx, dy);
        let len = if len == 0.0 { 1.0 } else { len };
        // Extend to square ends so adjacent segments meet at the corners.
        let (ex, ey) = (dx / len * sw / 2., dy / len * sw / 2.);
        ((px - ex, py - ey), (qx + ex, qy + ey))
    }))
}

pub(super) fn glyph(ch: char, x0: f64, y0: f64, w: f64, h: f64, sw: f64) -> Option<Vec<Segment>> {
    Some(draw(ch, x0, y0, w, h, sw)?.collect())
}

// Distances in metres.
struct Style {
    // Threshold stripes: start after the threshold, length, width (= gap; the centre gap is double).
    threshold: (f64, f64, f64),
    // The designation starts this far after the threshold stripes.
    desig_gap: f64,
    // Character height on runways at least 30 m wide, and on narrower ones.
    height: [f64; 2],
    // Centreline: stripe, gap, start after the designation.
    centreline: (f64, f64, f64),
    // Touchdown zone: a group every, length, width, space between the stripes of a group.
    touchdown: (f64, f64, f64, f64),
    // Displaced-threshold bar.
    bar_width: f64,
}

// FAA AC 150/5340-1M: threshold 150 ft x 5.75 ft from 20 ft; numbers 60 ft high
// 40 ft past the threshold bars; centreline 120 ft stripes / 80 ft gaps; touchdown
// zone 75 ft x 6 ft bars, 5 ft apart, every 500 ft; displaced threshold bar 10 ft.
const FAA: Style = Style {
    threshold: (6.1, 45.7, 1.75),
    desig_gap: 12.2,
    height: [18.3, 12.2],
    centreline: (36.6, 24.4, 12.2),
    touchdown: (152.4, 22.9, 1.83, 1.52),
    bar_width: 3.05,
};
// ICAO Annex 14 Vol I, 5.2.4-5.2.6: threshold stripes at least 30 m long, about
// 1.8 m wide, from 6 m; numbers 9 m high 12 m past them; centreline 30 m / 20 m;
// touchdown zone pairs every 150 m, at least 22.5 m x 3 m.
const ICAO: Style = Style {
    threshold: (6., 30., 1.8),
    desig_gap: 12.,
    height: [9., 9.],
    centreline: (30., 20., 12.),
    touchdown: (150., 22.5, 3., 1.5),
    bar_width: 3.,
};

// Between the crosses of a closed runway. Also runwaymarks.CLOSED_EVERY.
pub(super) const CLOSED_EVERY: f64 = 300.;

struct End<'a> {
    low: bool,
    threshold: f64,
    numpy: bool,
    rows: &'a mut Vec<Row>,
}

impl End<'_> {
    fn name(&self) -> &'static str {
        if self.low {
            "le"
        } else {
            "he"
        }
    }

    // Pilot coordinates are right and forward from this end's threshold.
    fn stroke(
        &mut self,
        kind: &'static str,
        a: Point,
        b: Point,
        width: f64,
        np_s: [bool; 2],
    ) -> Result<(), PaintError> {
        let np_s = np_s.map(|v| v || self.numpy);
        let transform = |(x, y): Point, numpy| {
            let (s, t) = if self.low {
                (self.threshold + y, -x)
            } else {
                (self.threshold - y, x)
            };
            // The first NaN of a sum or difference keeps its sign, as in Python.
            let s = [self.threshold, y]
                .into_iter()
                .find(|v| v.is_nan())
                .unwrap_or(s);
            (if numpy { np_round4(s) } else { round4(s) }, round4(t))
        };
        let (s0, t0) = transform(a, np_s[0]);
        let (s1, t1) = transform(b, np_s[1]);
        self.rows.try_reserve(1)?;
        self.rows.push(Row {
            kind,
            end: Some(self.name()),
            color: "white",
            coords: [s0, t0, s1, t1, round4(width)],
            np_s,
        });
        Ok(())
    }

    fn displaced(&mut self, disp: f64, w: f64, bar: f64, cl_w: f64) -> Result<(), PaintError> {
        self.stroke(
            "bar",
            (if w.is_nan() { -w } else { -w / 2. + 1. }, -bar / 2.),
            (w / 2. - 1., -bar / 2.),
            bar,
            [false; 2],
        )?;
        // np.arange stores the first two values and uses their actual
        // difference as the step for every subsequent sample.
        let start = -disp + 10.;
        let second = start + 50.;
        let steps = ((-15. - start) / 50.).ceil();
        if steps >= isize::MAX as f64 {
            return Err(PaintError::Value("Maximum allowed size exceeded"));
        }
        let n = count(steps)?;
        self.rows
            .try_reserve_exact(n.checked_mul(3).ok_or(PaintError::Memory)?)?;
        for i in 0..n {
            let y0 = match i {
                0 => start,
                1 => second,
                _ => start + i as f64 * (second - start),
            };
            // min(scalar, -8.) retains the NumPy type on equal arguments.
            let numpy = y0 + 30. <= -8.;
            let y1 = if numpy { y0 + 30. } else { -8. };
            if y1 - y0 < 10. {
                continue;
            }
            self.stroke("arrow", (0., y0), (0., y1 - 4.), cl_w, [true, numpy])?;
            for sign in [-1., 1.] {
                self.stroke("arrow", (sign * 2.5, y1 - 6.), (0., y1), 0.6, [numpy; 2])?;
            }
        }
        Ok(())
    }

    fn threshold_stripes(&mut self, st: &Style, l: f64, w: f64) -> Result<f64, PaintError> {
        let (y, len, width) = st.threshold;
        let n = stripes(w);
        let sw = width.min((w - 6.) / (2 * n) as f64);
        let len = len.min(0.1 * l);
        let x = -(n as f64) * sw;
        for i in 0..n {
            let xc = x + sw / 2. + (2 * i) as f64 * sw + if i >= n / 2 { sw } else { 0. };
            self.stroke("threshold", (xc, y), (xc, y + len), sw, [false; 2])?;
        }
        Ok(y + (len + st.desig_gap))
    }

    fn designation(
        &mut self,
        st: &Style,
        w: f64,
        mut y: f64,
        text: &str,
    ) -> Result<f64, PaintError> {
        let number = text.trim_end_matches(['L', 'C', 'R']);
        let side = &text[number.len()..];
        let mut h = if w >= 30. { st.height[0] } else { st.height[1] };
        let (mut cw, mut gap) = (h / 3., h / 6.);
        let available = w - 4.;
        let need = number.len() as f64 * cw + (number.len() as f64 - 1.) * gap;
        if need > available {
            let k = available / need;
            h *= k;
            cw *= k;
            gap *= k;
        }
        let sw = h / 12.;
        for row in [side, number] {
            if row.is_empty() {
                continue;
            }
            let row_w = row.len() as f64 * cw + (row.len() - 1) as f64 * gap;
            let mut x = if row_w.is_nan() { -row_w } else { -row_w / 2. };
            for ch in row.chars() {
                // Only validated ASCII designators reach this path.
                for (a, b) in draw(ch, x, y, cw, h, sw).into_iter().flatten() {
                    // With an indeterminate origin, each x coordinate
                    // propagates the origin's NaN, including its sign.
                    let (a, b) = if x.is_nan() {
                        ((x, a.1), (x, b.1))
                    } else {
                        (a, b)
                    };
                    self.stroke("designation", a, b, sw, [false; 2])?;
                }
                x += cw + gap;
            }
            y += h + gap * 2.;
        }
        Ok(y - gap * 2. + st.centreline.2)
    }

    fn aiming(&mut self, faa: bool, lda: f64, w: f64) -> Result<Option<(f64, f64)>, PaintError> {
        // ICAO table 5-1, selected by landing distance available (LDA).
        let (distance, len, width, gap): (f64, f64, f64, f64) = if faa {
            (310.9, 45.7, 9.1, 21.9)
        } else if lda < 800. {
            (150., 30., 4., 6.)
        } else if lda < 1200. {
            (250., 30., 6., 9.)
        } else if lda < 2400. {
            (300., 45., 6., 18.)
        } else {
            // The final band in the reference table also has a strict
            // upper bound. The caller sees an exhausted iterator otherwise.
            if lda.is_nan() || lda == f64::INFINITY {
                return Err(PaintError::NoBand);
            }
            (400., 45., 6., 18.)
        };
        let gap = gap.min(0.45 * w);
        let width = width.min(w / 2. - gap / 2. - 1.5);
        if width >= 1. && distance + len < lda / 2. {
            for sign in [-1., 1.] {
                let x = sign * (gap / 2. + width / 2.);
                self.stroke(
                    "aiming",
                    (x, distance),
                    (x, distance + len),
                    width,
                    [false; 2],
                )?;
            }
            Ok(Some((distance, distance + len)))
        } else {
            Ok(None)
        }
    }

    fn touchdown(
        &mut self,
        st: &Style,
        faa: bool,
        lda: f64,
        w: f64,
        aim: Option<(f64, f64)>,
    ) -> Result<(), PaintError> {
        let pairs = if lda < 900. {
            1
        } else if lda < 1200. {
            2
        } else if lda < 1500. {
            3
        } else if lda < 2400. {
            4
        } else {
            if lda.is_nan() || lda == f64::INFINITY {
                return Err(PaintError::NoBand);
            }
            6
        };
        let gap = (if faa { 21.9_f64 } else { 18. }).min(0.45 * w);
        let (step, len, width, spacing) = st.touchdown;
        for (k, n) in [3, 3, 2, 2, 1, 1].into_iter().take(pairs).enumerate() {
            let y0 = step * (k + 1) as f64;
            let y1 = y0 + len;
            if aim.is_some_and(|(a, b)| y1 > a && y0 < b) {
                continue;
            }
            if y1 > lda / 2. - 30. {
                break;
            }
            for sign in [-1., 1.] {
                for j in 0..n {
                    let x = sign * (gap / 2. + width / 2. + j as f64 * (width + spacing));
                    if x.abs() + width / 2. > w / 2. - 1. {
                        continue;
                    }
                    self.stroke("tdz", (x, y0), (x, y1), width, [false; 2])?;
                }
            }
        }
        Ok(())
    }
}

fn closed(faa: bool, l: f64, w: f64) -> Result<Vec<Row>, PaintError> {
    let arm = 36.0_f64.min(0.4 * l);
    let span = if w.is_nan() {
        w
    } else {
        (w - 4.).min(arm * 0.5)
    };
    let steps = count(((l - arm) / CLOSED_EVERY).ceil())?;
    let n = steps.checked_add(1).ok_or(PaintError::Memory)?.max(2);
    let mut rows = Vec::new();
    rows.try_reserve_exact(n.checked_mul(2).ok_or(PaintError::Memory)?)?;
    for i in 0..n {
        let centre = arm / 2. + 2. + (l - arm - 4.) * i as f64 / (n - 1) as f64;
        for sign in [-1., 1.] {
            rows.push(Row {
                kind: "closed",
                end: None,
                color: if faa { "yellow" } else { "white" },
                coords: [
                    round4(centre - arm / 2.),
                    round4(-sign * span / 2.),
                    round4(centre + arm / 2.),
                    round4(sign * span / 2.),
                    1.8,
                ],
                np_s: [false; 2],
            });
        }
    }
    Ok(rows)
}

// Check expansions against the actual stroke count. The distance between
// thresholds can exceed the runway length when a source displacement is negative.
pub(super) fn paint(
    faa: bool,
    class: &str,
    l: f64,
    w: f64,
    mut ends: [EndData; 2],
) -> Result<(Vec<Row>, Vec<String>), PaintError> {
    if class == "closed" {
        return Ok((closed(faa, l, w)?, Vec::new()));
    }
    if class == "unpaved" {
        return Ok((Vec::new(), vec!["unpaved: no painted markings".into()]));
    }
    let st = if faa { &FAA } else { &ICAO };
    let mut notes = Vec::new();
    for (name, data) in ["le", "he"].into_iter().zip(&mut ends) {
        let d = data.disp;
        if data.ignored {
            notes.push(format!(
                "{name} displaced threshold {d:.0} m ignored (> 40 % of the runway)"
            ));
            data.disp = 0.;
        }
    }
    let precision = class == "precision";
    let instrument = precision || class == "nonprecision";
    let cl_w = if precision {
        0.9
    } else if instrument {
        0.45
    } else {
        0.3
    };
    let thresholds = [ends[0].disp, l - ends[1].disp];
    let mut cl_from = [0.; 2];
    let mut rows = Vec::new();
    rows.try_reserve(64)?;
    for (i, data) in ends.iter().enumerate() {
        let mut end = End {
            low: i == 0,
            threshold: thresholds[i],
            numpy: data.numpy,
            rows: &mut rows,
        };
        let name = end.name();
        if data.disp > 0. {
            end.displaced(data.disp, w, st.bar_width, cl_w)?;
        }
        // ICAO code 3 and above starts at 1200 m.
        // Unordered lengths fall through runway_code to code 4.
        let y = if instrument || l >= 1200. || l.is_nan() {
            end.threshold_stripes(st, l, w)?
        } else {
            st.threshold.0 + 6.
        };
        let text = data.text.as_ref().ok_or(PaintError::Designation(i))?;
        if let Some(ident) = &data.guessed_ident {
            notes.push(format!(
                "{name} designator {text} from the true heading (ident {ident})"
            ));
        }
        cl_from[i] = end.designation(st, w, y, text)?;
        if instrument || l >= 1200. {
            let lda = l - data.disp;
            let aim = end.aiming(faa, lda, w)?;
            if aim.is_none() {
                notes.push(format!(
                    "{name} aiming point left out (runway too short or narrow)"
                ));
            }
            if precision {
                end.touchdown(st, faa, lda, w, aim)?;
            }
        }
    }
    // Centre the dash run in the space between the two designations.
    let start = thresholds[0] + cl_from[0];
    let stop = thresholds[1] - cl_from[1];
    let (stripe, gap, _) = st.centreline;
    let pitch = stripe + gap;
    if stop - start >= stripe {
        // Both pitches are exact integers. Remove the remainder before
        // division as in Python's float floor division near a multiple.
        let span = stop - start + gap;
        let n = count(((span - span % pitch) / pitch).round())?;
        rows.try_reserve_exact(
            n.checked_add(if precision { 2 } else { 0 })
                .ok_or(PaintError::Memory)?,
        )?;
        let used = n as f64 * stripe + (n as f64 - 1.) * gap;
        let mut s = start + (stop - start - used) / 2.;
        let numpy = ends.iter().any(|e| e.numpy);
        let round = if numpy { np_round4 } else { round4 };
        for _ in 0..n {
            rows.push(Row {
                kind: "centreline",
                end: None,
                color: "white",
                coords: [round(s), 0., round(s + stripe), 0., cl_w],
                np_s: [numpy; 2],
            });
            s += pitch;
        }
    } else {
        notes.push("no room for centreline dashes".into());
    }
    if precision {
        rows.try_reserve(2)?;
        let ew = if w >= 30. { 0.9 } else { 0.45 };
        let tt = if w.is_nan() {
            w
        } else {
            (w / 2.).min(30.) - ew / 2.
        };
        for sign in [-1., 1.] {
            let t = if tt.is_nan() { tt } else { round4(sign * tt) };
            rows.push(Row {
                kind: "edge",
                end: None,
                color: "white",
                coords: [0.5, t, round4(l - 0.5), t, ew],
                np_s: [false; 2],
            });
        }
    }
    Ok((rows, notes))
}
