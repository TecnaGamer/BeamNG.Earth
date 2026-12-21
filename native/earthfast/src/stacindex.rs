//! STAC collection planning. Cache the numeric boxes alongside the original
//! collection view so a cell query only touches Python rows for matching files.
mod core;
use self::core::Bounds;
use pyo3::{
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySlice},
};
use std::collections::BTreeSet;

type Object<'py> = Bound<'py, PyAny>;
type Pair = (String, String);

#[pyfunction]
fn stac_intersects(b: &Object<'_>, bounds: Bounds) -> PyResult<bool> {
    Ok(core::intersects(bbox(b)?, bounds))
}

fn bbox(value: &Object<'_>) -> PyResult<Bounds> {
    Ok([
        value.get_item(0)?.extract()?,
        value.get_item(1)?.extract()?,
        value.get_item(2)?.extract()?,
        value.get_item(3)?.extract()?,
    ])
}

#[pyfunction]
fn stac_pairs(layers: &Bound<PyDict>) -> PyResult<Vec<Pair>> {
    let mut pairs = BTreeSet::new();
    for (_, spec) in layers.iter() {
        pairs.insert((
            spec.get_item("theme")?.extract::<String>()?,
            spec.get_item("type")?.extract::<String>()?,
        ));
    }
    Ok(pairs.into_iter().collect())
}

#[pyfunction]
fn stac_complete(collections: &Object<'_>, pairs: Vec<Pair>) -> PyResult<bool> {
    if !collections.is_truthy()? {
        return Ok(false);
    }
    for (theme, typ) in pairs {
        if !collections.contains(format!("{theme}/{typ}"))? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn stac_bundle<'py>(
    index: &Object<'py>,
    pairs: Vec<Pair>,
    kind: &Object<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = index.py();
    let kwargs = PyDict::new(py);
    kwargs.set_item("kind", kind)?;
    let out = PyDict::new(py);
    let float = py.get_type::<PyFloat>();
    for (theme, kind) in pairs {
        let c = index.call_method("collection", (&theme, &kind), Some(&kwargs))?;
        let files = index.call_method(
            "files",
            (&theme, &kind, (-180., -90., 180., 90.)),
            Some(&kwargs),
        )?;
        let boxes = c.get_item("bboxes")?;
        let rows = PyList::empty(py);
        for (file, bb) in files.try_iter()?.zip(boxes.try_iter()?) {
            let file = file?;
            let coords = PyList::empty(py);
            for x in bb?.try_iter()? {
                let x = x?;
                if x.is_exact_instance_of::<PyFloat>() {
                    coords.append(x)?;
                } else {
                    coords.append(float.call1((x,))?)?;
                }
            }
            let row = PyList::empty(py);
            row.append(file.get_item(0)?)?;
            row.append(coords)?;
            row.append(file.get_item(1)?)?;
            row.append(file.get_item(2)?)?;
            rows.append(row)?;
        }
        let entry = PyDict::new(py);
        entry.set_item("license", c.call_method1("get", ("license",))?)?;
        entry.set_item("files", rows)?;
        out.set_item(format!("{theme}/{kind}"), entry)?;
    }
    Ok(out)
}

#[pyclass(frozen, module = "earthfast")]
struct StacBounds {
    boxes: Vec<Bounds>,
}

#[pyfunction]
fn stac_collection<'py>(
    source: &Object<'py>,
    bundled: bool,
    theme: &str,
    typ: &str,
    error: &Object<'py>,
) -> PyResult<(Bound<'py, PyDict>, StacBounds)> {
    let py = source.py();
    let items = PyList::empty(py);
    let (boxes, rows) = if bundled {
        let rows = source.get_item("files")?;
        let boxes = PyList::empty(py);
        for row in rows.try_iter()? {
            let row = row?;
            items.append(row.get_item(0)?)?;
            boxes.append(row.get_item(1)?)?;
        }
        (boxes.into_any(), Some(rows))
    } else {
        for link in source.get_item("links")?.try_iter()? {
            let link = link?;
            if link.call_method1("get", ("rel",))?.eq("item")? {
                items.append(link.get_item("href")?)?;
            }
        }
        let extent = source
            .get_item("extent")?
            .get_item("spatial")?
            .get_item("bbox")?;
        let mut boxes = extent.get_item(PySlice::new(py, 1, isize::MAX, 1))?;
        // A one-item collection may give only the overall collection extent.
        if items.len() == 1 && boxes.len()? == 0 {
            boxes = extent.get_item(PySlice::new(py, 0, 1, 1))?;
        }
        if items.len() != boxes.len()? {
            let message = format!(
                "STAC {theme}/{typ}: {} items but {} file boxes",
                items.len(),
                boxes.len()?
            );
            return Err(PyErr::from_value(error.call1((message,))?));
        }
        (boxes, None)
    };
    let mut packed = Vec::with_capacity(items.len());
    for b in boxes.try_iter()? {
        packed.push(bbox(&b?)?);
    }
    let view = PyDict::new(py);
    view.set_item("items", items)?;
    view.set_item("bboxes", boxes)?;
    view.set_item("license", source.call_method1("get", ("license",))?)?;
    if let Some(rows) = rows {
        view.set_item("rows", rows)?;
    }
    Ok((view, StacBounds { boxes: packed }))
}

#[pymethods]
impl StacBounds {
    fn files<'py>(
        &self,
        collection: &Bound<'py, PyDict>,
        bounds: Bounds,
        index: &Object<'py>,
        theme: &str,
        typ: &str,
        kind: &Object<'py>,
    ) -> PyResult<Bound<'py, PyList>> {
        let py = collection.py();
        let out = PyList::empty(py);
        let int = py.get_type::<PyInt>();
        let hits = core::hits(&self.boxes, bounds);
        if let Some(rows) = collection.get_item(pyo3::intern!(py, "rows"))? {
            let list = py.get_type::<PyList>();
            for i in hits {
                let row = rows.get_item(i)?;
                // Each caller owns a fresh mirror list, including repeat queries.
                let urls = list.call1((row.get_item(2)?,))?;
                let size = int.call1((row.get_item(3)?,))?;
                out.append((row.get_item(0)?, urls, size))?;
            }
        } else {
            let items = collection.as_any().get_item("items")?;
            let boxes = collection.as_any().get_item("bboxes")?;
            for i in hits {
                let href = items.get_item(i)?;
                let name = core::item_name(href.extract()?);
                let item = index.call_method1("_item", (theme, typ, &href, name, kind))?;
                let assets = item.get_item("assets")?;
                let aws = assets.get_item("aws")?;
                let url = aws.get_item("href")?;
                let name = core::filename(url.extract()?);
                let urls = PyList::empty(py);
                urls.append(&url)?;
                if assets.contains("azure")? {
                    urls.append(assets.get_item("azure")?.get_item("href")?)?;
                }
                // The STAC file's own bbox belongs to the actual parquet name,
                // not the numbered item JSON. Preserve publication before size parsing.
                index.call_method1("_record_box", (collection, name, boxes.get_item(i)?))?;
                let size = int.call1((aws.get_item("file:size")?,))?;
                out.append((name, urls, size))?;
            }
        }
        Ok(out)
    }
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("STAC_INDEX_ABI", 1)?;
    m.add_class::<StacBounds>()?;
    m.add_function(wrap_pyfunction!(stac_intersects, m)?)?;
    m.add_function(wrap_pyfunction!(stac_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(stac_complete, m)?)?;
    m.add_function(wrap_pyfunction!(stac_bundle, m)?)?;
    m.add_function(wrap_pyfunction!(stac_collection, m)?)?;
    Ok(())
}
