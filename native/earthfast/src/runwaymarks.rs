//! Runway paint, markings and endpoint projection for the airport grader and preview.
use numpy::{
    ndarray::arr2, IntoPyArray, PyArray2, PyArrayDescrMethods, PyArrayMethods,
    PyUntypedArrayMethods,
};
use pyo3::exceptions::{PyKeyError, PyMemoryError, PyOverflowError, PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use pyo3::IntoPyObjectExt;
use pyo3::{
    exceptions::PyTypeError,
    intern,
    types::{PyFloat, PyString},
};

mod paint;
use paint::EndData;

#[pyfunction]
fn runway_style_for(rw: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    let country = rw.getattr_opt(intern!(rw.py(), "country"))?;
    let code = country
        .as_ref()
        .and_then(|x| x.cast::<PyString>().ok()?.to_str().ok());
    Ok(match code {
        Some("US" | "PR" | "VI" | "GU" | "AS" | "MP" | "UM") => "faa",
        _ => "icao",
    })
}

// Python's ordering for a value that is not a plain float: NumPy scalars, integers and the
// TypeError of an unordered type.
fn at_least(x: &Bound<'_, PyAny>, limit: f64) -> PyResult<bool> {
    match x.cast_exact::<PyFloat>() {
        Ok(v) => Ok(v.value() >= limit),
        Err(_) => x.ge(limit),
    }
}

// Is x this text? Any type but str answers for itself.
fn is_text(x: &Bound<'_, PyAny>, text: &str) -> PyResult<bool> {
    match x.cast_exact::<PyString>() {
        Ok(s) => Ok(s.to_str().is_ok_and(|s| s == text)),
        Err(_) => x.eq(text),
    }
}

#[pyfunction]
fn runway_marking_class(rw: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    let py = rw.py();
    if rw.getattr(intern!(py, "closed"))?.is_truthy()? {
        return Ok("closed");
    }
    if !rw.getattr(intern!(py, "paved"))?.is_truthy()? {
        return Ok("unpaved");
    }
    if rw.getattr(intern!(py, "lighted"))?.is_truthy()? {
        let len = rw.getattr(intern!(py, "length_m"))?;
        if at_least(&len, 1800.0)? {
            let kind = rw.getattr(intern!(py, "airport_type"))?;
            if is_text(&kind, "large_airport")? || is_text(&kind, "medium_airport")? {
                return Ok("precision");
            }
        }
        if at_least(&len, 1200.0)? {
            return Ok("nonprecision");
        }
    }
    Ok("visual")
}

#[pyfunction]
fn runway_designator(
    ident: &Bound<'_, PyAny>,
    heading: &Bound<'_, PyAny>,
) -> PyResult<(u8, String, bool)> {
    if ident.is_truthy()? {
        let py = ident.py();
        let key = ident
            .call_method0(intern!(py, "strip"))?
            .call_method0(intern!(py, "upper"))?;
        if !key.is_instance_of::<PyString>() {
            // re.match on a str pattern
            return Err(PyTypeError::new_err(
                "cannot use a string pattern on a bytes-like object",
            ));
        }
        let key = key.extract::<String>()?;
        let number = key.strip_suffix(['L', 'C', 'R']).unwrap_or(&key);
        if matches!(number.len(), 1 | 2) && number.bytes().all(|b| b.is_ascii_digit()) {
            if let Ok(n @ 1..=36) = number.parse::<u8>() {
                return Ok((n, key[number.len()..].to_owned(), false));
            }
        }
    }
    let h = match heading.cast_exact::<PyFloat>() {
        Ok(h) => h.value() / 10.0 + 0.5,
        Err(_) => heading.div(10.0)?.add(0.5)?.extract::<f64>()?,
    };
    if h.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if h.is_infinite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    let n = h.floor().rem_euclid(36.0) as u8;
    Ok((if n == 0 { 36 } else { n }, String::new(), true))
}

fn text(n: u8, side: &str, leading_zero: bool) -> String {
    if leading_zero {
        format!("{n:02}{side}")
    } else {
        format!("{n}{side}")
    }
}

#[pyfunction]
fn runway_designation_text(
    ident: &Bound<'_, PyAny>,
    heading: &Bound<'_, PyAny>,
    style: &Bound<'_, PyAny>,
) -> PyResult<(String, bool)> {
    let (n, side, guessed) = runway_designator(ident, heading)?;
    let zero = style
        .getattr(intern!(style.py(), "leading_zero"))?
        .is_truthy()?;
    Ok((text(n, &side, zero), guessed))
}

#[pyfunction]
fn runway_thr_stripes(width: &Bound<'_, PyAny>) -> PyResult<usize> {
    if let Ok(w) = width.cast_exact::<PyFloat>() {
        return Ok(paint::stripes(w.value()));
    }
    for (limit, n) in [(23.0, 4), (30.0, 6), (45.0, 8), (60.0, 12)] {
        if width.lt(limit)? {
            return Ok(n);
        }
    }
    Ok(16)
}

/// Is it exactly a np.float64 scalar?
fn is_double(x: &Bound<'_, PyAny>) -> bool {
    x.get_type().is(numpy::dtype::<f64>(x.py()).typeobj())
}

/// A finite Python float or np.float64. Every other value keeps its own arithmetic: its type,
/// NumPy's warnings, the sign of a NaN.
fn plain(x: &Bound<'_, PyAny>) -> Option<f64> {
    let v = match x.cast_exact::<PyFloat>() {
        Ok(v) => v.value(),
        Err(_) if is_double(x) => x.extract::<f64>().ok()?,
        Err(_) => return None,
    };
    v.is_finite().then_some(v)
}

fn hypot_or_one<'py>(a: &Bound<'py, PyAny>, b: &Bound<'py, PyAny>) -> PyResult<f64> {
    let py = a.py();
    let len = py
        .import(intern!(py, "math"))?
        .call_method1(intern!(py, "hypot"), (a, b))?
        .extract::<f64>()?;
    Ok(if len == 0.0 { 1.0 } else { len })
}

/// a + b. Of two NaNs Python's `+` on floats gives the first (once the line has run; a line's very
/// first call gives the second, as the C slot does).
fn plus<'py>(a: &Bound<'py, PyAny>, b: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let (Ok(x), Ok(y)) = (a.cast_exact::<PyFloat>(), b.cast_exact::<PyFloat>()) {
        if x.value().is_nan() && y.value().is_nan() {
            return Ok(a.clone());
        }
    }
    a.add(b)
}

/// The finite value of an exact Python float.
fn finite(x: &Bound<'_, PyAny>) -> Option<f64> {
    let v = x.cast_exact::<PyFloat>().ok()?.value();
    v.is_finite().then_some(v)
}

#[pyfunction]
fn runway_glyph_strokes<'py>(
    ch: &Bound<'py, PyAny>,
    x0: &Bound<'py, PyAny>,
    y0: &Bound<'py, PyAny>,
    w: &Bound<'py, PyAny>,
    h: &Bound<'py, PyAny>,
    sw: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = ch.py();
    let missing = || PyKeyError::new_err((ch.clone().unbind(),));
    if let (Some(x0), Some(y0), Some(w), Some(h), Some(sw)) =
        (finite(x0), finite(y0), finite(w), finite(h), finite(sw))
    {
        ch.hash()?;
        return ch
            .extract::<char>()
            .ok()
            .and_then(|k| paint::glyph(k, x0, y0, w, h, sw))
            .ok_or_else(missing)?
            .into_bound_py_any(py);
    }
    // NumPy scalars and integers keep their own arithmetic and result type.
    let (ix, iy) = (w.sub(sw)?, h.sub(sw)?);
    ch.hash()?;
    let rows = ch
        .extract::<char>()
        .ok()
        .and_then(paint::segments)
        .ok_or_else(missing)?;
    let out = PyList::empty(py);
    for &[ax, ay, bx, by] in rows {
        // The font's zeros and ones are integers, its halves floats: no difference to the products
        // of float inputs, but an integer box stays exact.
        let unit = |v: f64| -> PyResult<Bound<'py, PyAny>> {
            if v.fract() == 0.0 {
                (v as i64).into_bound_py_any(py)
            } else {
                v.into_bound_py_any(py)
            }
        };
        let at = |o: &Bound<'py, PyAny>, u: f64, i: &Bound<'py, PyAny>| {
            plus(&plus(o, &sw.div(2)?)?, &unit(u)?.mul(i)?)
        };
        let p = (at(x0, ax, &ix)?, at(y0, ay, &iy)?);
        let q = (at(x0, bx, &ix)?, at(y0, by, &iy)?);
        let len = hypot_or_one(&q.0.sub(&p.0)?, &q.1.sub(&p.1)?)?;
        let ex = q.0.sub(&p.0)?.div(len)?.mul(sw)?.div(2)?;
        let ey = q.1.sub(&p.1)?.div(len)?.mul(sw)?.div(2)?;
        out.append((
            (p.0.sub(&ex)?, p.1.sub(&ey)?),
            (plus(&q.0, &ex)?, plus(&q.1, &ey)?),
        ))?;
    }
    Ok(out.into_any())
}

#[pyfunction]
fn runway_init_end(
    obj: &Bound<'_, PyAny>,
    name: &Bound<'_, PyAny>,
    length: &Bound<'_, PyAny>,
    s_thr: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = obj.py();
    obj.setattr(intern!(py, "name"), name)?;
    obj.setattr(intern!(py, "length"), length)?;
    obj.setattr(intern!(py, "s_thr"), s_thr)
}

type Point<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>);
#[pyfunction]
fn runway_st<'py>(
    obj: &Bound<'py, PyAny>,
    x: &Bound<'py, PyAny>,
    y: &Bound<'py, PyAny>,
) -> PyResult<Point<'py>> {
    let py = obj.py();
    let low = is_text(&obj.getattr(intern!(py, "name"))?, "le")?;
    let thr = obj.getattr(intern!(py, "s_thr"))?;
    let s = match (finite(&thr), finite(y)) {
        (Some(a), Some(b)) => (if low { a + b } else { a - b }).into_bound_py_any(py)?,
        _ if low => thr.add(y)?,
        _ => thr.sub(y)?,
    };
    let t = match finite(x) {
        _ if !low => x.clone(),
        Some(v) => (-v).into_bound_py_any(py)?,
        None => x.neg()?,
    };
    Ok((s, t))
}

// The standalone helper also accepts NumPy scalars. Preserve their round method and type.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn runway_stroke<'py>(
    obj: &Bound<'py, PyAny>,
    kind: &Bound<'py, PyAny>,
    color: &Bound<'py, PyAny>,
    x0: &Bound<'py, PyAny>,
    y0: &Bound<'py, PyAny>,
    x1: &Bound<'py, PyAny>,
    y1: &Bound<'py, PyAny>,
    width: &Bound<'py, PyAny>,
    stroke: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (s, t) = runway_st(obj, x0, y0)?;
    let (u, v) = runway_st(obj, x1, y1)?;
    let py = obj.py();
    let r = |z: &Bound<'py, PyAny>| match finite(z) {
        Some(v) => paint::round4(v).into_bound_py_any(py),
        None => py
            .import(intern!(py, "builtins"))?
            .call_method1(intern!(py, "round"), (z, 4)),
    };
    stroke.call1((
        kind,
        obj.getattr(intern!(py, "name"))?,
        color,
        r(&s)?,
        r(&t)?,
        r(&u)?,
        r(&v)?,
        r(width)?,
    ))
}

/// The stroke's fields, and their values where every one is plain.
struct Fields<'py> {
    s0: Bound<'py, PyAny>,
    t0: Bound<'py, PyAny>,
    s1: Bound<'py, PyAny>,
    t1: Bound<'py, PyAny>,
}
impl<'py> Fields<'py> {
    fn read(obj: &Bound<'py, PyAny>) -> PyResult<Self> {
        let py = obj.py();
        let (s1, s0) = (
            obj.getattr(intern!(py, "s1"))?,
            obj.getattr(intern!(py, "s0"))?,
        );
        let (t1, t0) = (
            obj.getattr(intern!(py, "t1"))?,
            obj.getattr(intern!(py, "t0"))?,
        );
        Ok(Self { s0, t0, s1, t1 })
    }
    fn plain(&self) -> Option<[f64; 4]> {
        Some([
            plain(&self.s0)?,
            plain(&self.t0)?,
            plain(&self.s1)?,
            plain(&self.t1)?,
        ])
    }
    fn deltas(&self) -> PyResult<Point<'py>> {
        Ok((self.s1.sub(&self.s0)?, self.t1.sub(&self.t0)?))
    }
}

#[pyfunction]
fn runway_length<'py>(obj: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = obj.py();
    let f = Fields::read(obj)?;
    if let Some([s, t, u, v]) = f.plain() {
        return crate::py_hypot(u - s, v - t).into_bound_py_any(py);
    }
    py.import(intern!(py, "math"))?
        .call_method1(intern!(py, "hypot"), f.deltas()?)
}

#[pyfunction]
fn runway_polygon<'py>(obj: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = obj.py();
    let f = Fields::read(obj)?;
    let width = obj.getattr(intern!(py, "width"))?;
    if let (Some([s, t, u, v]), Some(w)) = (f.plain(), plain(&width)) {
        let (ds, dt) = (u - s, v - t);
        let len = crate::py_hypot(ds, dt);
        let len = if len == 0.0 { 1.0 } else { len };
        let (a, b) = (-dt / len * w / 2.0, ds / len * w / 2.0);
        return Ok(arr2(&[
            [s + a, t + b],
            [u + a, v + b],
            [u - a, v - b],
            [s - a, t - b],
        ])
        .into_pyarray(py)
        .into_any());
    }
    let (ds, dt) = f.deltas()?;
    let len = hypot_or_one(&ds, &dt)?;
    let a = dt.neg()?.div(len)?.mul(&width)?.div(2)?;
    let b = ds.div(len)?.mul(&width)?.div(2)?;
    let corners = PyList::new(
        py,
        [
            (plus(&f.s0, &a)?, plus(&f.t0, &b)?),
            (plus(&f.s1, &a)?, plus(&f.t1, &b)?),
            (f.s1.sub(&a)?, f.t1.sub(&b)?),
            (f.s0.sub(&a)?, f.t0.sub(&b)?),
        ],
    )?;
    py.import("numpy")?.call_method1("array", (corners,))
}

#[pyfunction]
fn runway_by_kind<'py>(obj: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let py = obj.py();
    let counts = PyDict::new(py);
    let add = |kind: &Bound<'py, PyAny>, n: usize| -> PyResult<()> {
        let count = match counts.get_item(kind)? {
            Some(v) => v.extract::<usize>()?,
            None => 0,
        };
        counts.set_item(kind, count + n)
    };
    // Strokes of one kind follow each other: a run of the same text is counted once.
    let mut run: Option<(Bound<'py, PyAny>, usize)> = None;
    for item in obj.getattr(intern!(py, "strokes"))?.try_iter()? {
        let kind = item?.getattr(intern!(py, "kind"))?;
        if let Some((_, n)) = run.as_mut().filter(|(last, _)| last.is(&kind)) {
            *n += 1;
            continue;
        }
        if let Some((last, n)) = run.take() {
            add(&last, n)?;
        }
        if kind.is_exact_instance_of::<PyString>() {
            run = Some((kind, 1));
        } else {
            add(&kind, 1)?;
        }
    }
    if let Some((last, n)) = run {
        add(&last, n)?;
    }
    Ok(counts)
}

// The displaced threshold as Python compares it: its value, whether it is a NumPy double (the
// coordinates taken from it are then NumPy's too), and the note where it is ignored.
fn displaced(end: &Bound<'_, PyAny>, l: f64) -> PyResult<(f64, bool, bool)> {
    let d = end.getattr(intern!(end.py(), "displaced_m"))?;
    let ignored = d.gt(0.4 * l)?;
    let numpy = !ignored && is_double(&d);
    Ok((d.extract::<f64>()?, numpy, ignored))
}

fn designator(end: &Bound<'_, PyAny>, faa: bool) -> PyResult<(String, Option<String>)> {
    let py = end.py();
    let ident = end.getattr(intern!(py, "ident"))?;
    let heading = end.getattr(intern!(py, "heading"))?;
    let (n, side, guessed) = runway_designator(&ident, &heading)?;
    let repr = guessed
        .then(|| ident.repr()?.extract::<String>())
        .transpose()?;
    Ok((text(n, &side, !faa), repr))
}

fn as_double(x: &Bound<'_, PyAny>) -> PyResult<f64> {
    if let Ok(v) = x.cast_exact::<PyFloat>() {
        return Ok(v.value());
    }
    x.py().get_type::<PyFloat>().call1((x,))?.extract()
}

#[pyfunction]
fn runway_markings<'py>(
    rw: &Bound<'py, PyAny>,
    style: &Bound<'py, PyAny>,
    markings: &Bound<'py, PyAny>,
    stroke: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = rw.py();
    let selected = if !style.is_truthy()? {
        runway_style_for(rw)?
    } else if style.eq("faa")? {
        "faa"
    } else if style.eq("icao")? {
        "icao"
    } else {
        style.hash()?;
        return Err(PyKeyError::new_err((style.clone().unbind(),)));
    };
    let faa = selected == "faa";
    let class = runway_marking_class(rw)?;
    let l = as_double(&rw.getattr(intern!(py, "length_m"))?)?;
    let w = as_double(&rw.getattr(intern!(py, "width_m"))?)?;
    // An error in the first end's paint comes before one in the second end's designation.
    let mut refused = [None, None];
    let ends = if matches!(class, "closed" | "unpaved") {
        [EndData::default(), EndData::default()]
    } else {
        let sides = [
            rw.getattr(intern!(py, "le"))?,
            rw.getattr(intern!(py, "he"))?,
        ];
        let disp = [displaced(&sides[0], l)?, displaced(&sides[1], l)?];
        let [a, b] = [0, 1].map(|i| match designator(&sides[i], faa) {
            Ok((text, ident)) => (Some(text), ident),
            Err(why) => {
                refused[i] = Some(why);
                (None, None)
            }
        });
        [(disp[0], a), (disp[1], b)].map(|((disp, numpy, ignored), (text, guessed_ident))| {
            EndData {
                disp,
                numpy,
                ignored,
                text,
                guessed_ident,
            }
        })
    };
    let names = if matches!(class, "closed" | "unpaved") {
        PyTuple::empty(py)
    } else {
        PyTuple::new(py, ends.iter().map(|e| e.text.as_deref()))?
    };
    use paint::PaintError;
    let (rows, notes) = paint::paint(faa, class, l, w, ends).map_err(|why| match why {
        PaintError::Overflow(msg) => PyOverflowError::new_err(msg),
        PaintError::Value(msg) => PyValueError::new_err(msg),
        PaintError::Memory => PyMemoryError::new_err(()),
        PaintError::NoBand => PyStopIteration::new_err(()),
        PaintError::Designation(i) => refused[i].take().expect("kept above"),
    })?;
    let mut items = Vec::new();
    items
        .try_reserve_exact(rows.len())
        .map_err(|_| PyMemoryError::new_err(()))?;
    let np = if rows.iter().any(|r| r.np_s[0] || r.np_s[1]) {
        Some(py.import("numpy")?.getattr("float64")?)
    } else {
        None
    };
    let number = |v: f64, scalar: bool| -> PyResult<Bound<'py, PyAny>> {
        if let Some(ctor) = np.as_ref().filter(|_| scalar) {
            ctor.call1((v,))
        } else {
            Ok(v.into_pyobject(py)?.into_any())
        }
    };
    // One shared text object per kind, end and colour, as Python's constants are.
    let mut texts: Vec<(&'static str, Bound<'py, PyString>)> = Vec::new();
    let mut shared = |s: &'static str| match texts.iter().find(|(k, _)| *k == s) {
        Some((_, text)) => text.clone(),
        None => {
            let text = PyString::intern(py, s);
            texts.push((s, text.clone()));
            text
        }
    };
    for r in rows {
        let [s, t, u, v, width] = r.coords;
        items.push(stroke.call1((
            shared(r.kind),
            r.end.map(&mut shared),
            shared(r.color),
            number(s, r.np_s[0])?,
            t,
            number(u, r.np_s[1])?,
            v,
            width,
        ))?);
    }
    markings.call1((
        selected,
        class,
        PyTuple::new(py, items)?,
        names,
        PyTuple::new(py, notes)?,
    ))
}

// Geometry.latlon accepts consecutive endpoint pairs. NumPy keeps its dtype
// inference for unusual input types, but ordinary paint needs no per-row tuples.
fn axis<'py>(
    strokes: &Bound<'py, PyAny>,
    a: &Bound<'py, PyString>,
    b: &Bound<'py, PyString>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = strokes.py();
    let np = py.import("numpy")?;
    let double = np.getattr(intern!(py, "float64"))?;
    let is_double =
        |x: &Bound<'py, PyAny>| x.is_exact_instance_of::<PyFloat>() || x.get_type().is(&double);
    let mut pairs = Vec::new();
    let mut floats = true;
    for row in strokes.try_iter()? {
        let row = row?;
        let (x, y) = (row.getattr(a)?, row.getattr(b)?);
        floats = floats && is_double(&x) && is_double(&y);
        pairs.push((x, y));
    }
    if !floats || pairs.is_empty() {
        return np
            .getattr(intern!(py, "array"))?
            .call1((pairs,))?
            .call_method0("ravel");
    }
    let array = PyArray2::<f64>::zeros(py, [pairs.len(), 2], false);
    {
        let mut writable = array.readwrite();
        let dest = writable.as_slice_mut()?;
        for ((x, y), pair) in pairs.into_iter().zip(dest.chunks_exact_mut(2)) {
            pair[0] = x.extract()?;
            pair[1] = y.extract()?;
        }
    }
    array.call_method0(intern!(py, "ravel"))
}

// Preserve Python sequence unpacking, including two-item lists and generators.
fn unpack_projection<'py>(value: &Bound<'py, PyAny>) -> PyResult<Point<'py>> {
    let mut iter = value.try_iter().map_err(|err| {
        if err.is_instance_of::<PyTypeError>(value.py())
            && !value.hasattr("__iter__").unwrap_or(false)
        {
            if let Ok(name) = value.get_type().name() {
                return PyTypeError::new_err(format!("cannot unpack non-iterable {name} object"));
            }
        }
        err
    })?;
    let mut next = |i| {
        iter.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 2, got {i})"))
        })
    };
    let (a, b) = (next(0)?, next(1)?);
    if iter.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((a, b))
}

// Copy compact numeric rows before invoking any Python property or iterator.
// Sliced or differently typed projection results take the ordinary array path.
fn paired_coords(lat: &Bound<'_, PyAny>, lon: &Bound<'_, PyAny>) -> Option<Vec<[f64; 4]>> {
    let a = lat.cast_exact::<PyArray2<f64>>().ok()?;
    let b = lon.cast_exact::<PyArray2<f64>>().ok()?;
    if !a.is_aligned()
        || !b.is_aligned()
        || !a.is_c_contiguous()
        || !b.is_c_contiguous()
        || a.shape()[1] != 2
        || b.shape()[1] != 2
    {
        return None;
    }
    let a = a.try_readonly().ok()?;
    let b = b.try_readonly().ok()?;
    Some(
        a.as_slice()
            .ok()?
            .chunks_exact(2)
            .zip(b.as_slice().ok()?.chunks_exact(2))
            .map(|(lat, lon)| [lat[0], lon[0], lat[1], lon[1]])
            .collect(),
    )
}

#[pyfunction]
fn runway_to_world<'py>(
    geom: &Bound<'py, PyAny>,
    strokes: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = geom.py();
    let result = PyList::empty(py);
    if !strokes.is_truthy()? {
        return Ok(result);
    }
    let s = axis(strokes, intern!(py, "s0"), intern!(py, "s1"))?;
    let t = axis(strokes, intern!(py, "t0"), intern!(py, "t1"))?;
    let geo = geom.call_method1(intern!(py, "latlon"), (s, t))?;
    let (lat, lon) = unpack_projection(&geo)?;
    let lat = lat.call_method1(intern!(py, "reshape"), (-1, 2))?;
    let lon = lon.call_method1(intern!(py, "reshape"), (-1, 2))?;
    let emit = |[a, b, c, d]: [f64; 4], st: Bound<'py, PyAny>| -> PyResult<()> {
        result.append((
            a,
            b,
            c,
            d,
            st.getattr(intern!(py, "width"))?,
            st.getattr(intern!(py, "kind"))?,
            st.getattr(intern!(py, "color"))?,
        ))
    };
    if let Some(points) = paired_coords(&lat, &lon) {
        for (p, st) in points.into_iter().zip(strokes.try_iter()?) {
            emit(p, st?)?;
        }
    } else {
        for ((a, b), st) in lat
            .try_iter()?
            .zip(lon.try_iter()?)
            .zip(strokes.try_iter()?)
        {
            let (a, b, st) = (a?, b?, st?);
            emit(
                [
                    a.get_item(0)?.extract()?,
                    b.get_item(0)?.extract()?,
                    a.get_item(1)?.extract()?,
                    b.get_item(1)?.extract()?,
                ],
                st,
            )?;
        }
    }
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RUNWAY_MARKS_ABI", 1)?;
    m.add("RUNWAY_CLOSED_EVERY_M", paint::CLOSED_EVERY)?;
    m.add_function(wrap_pyfunction!(runway_style_for, m)?)?;
    m.add_function(wrap_pyfunction!(runway_marking_class, m)?)?;
    m.add_function(wrap_pyfunction!(runway_designator, m)?)?;
    m.add_function(wrap_pyfunction!(runway_designation_text, m)?)?;
    m.add_function(wrap_pyfunction!(runway_thr_stripes, m)?)?;
    m.add_function(wrap_pyfunction!(runway_glyph_strokes, m)?)?;
    m.add_function(wrap_pyfunction!(runway_init_end, m)?)?;
    m.add_function(wrap_pyfunction!(runway_st, m)?)?;
    m.add_function(wrap_pyfunction!(runway_stroke, m)?)?;
    m.add_function(wrap_pyfunction!(runway_length, m)?)?;
    m.add_function(wrap_pyfunction!(runway_polygon, m)?)?;
    m.add_function(wrap_pyfunction!(runway_by_kind, m)?)?;
    m.add_function(wrap_pyfunction!(runway_markings, m)?)?;
    m.add_function(wrap_pyfunction!(runway_to_world, m)?)?;
    Ok(())
}
