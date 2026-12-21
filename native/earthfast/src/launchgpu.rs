//! Graphics planning for the launcher. Keep the OS and Steam environment
//! outside this module, including the order of environment variable lookups.
mod core;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::path::PathBuf;

#[pyfunction]
fn launch_gpu_scan(py: Python<'_>, root: PathBuf) -> Vec<(String, bool, i128, String)> {
    py.detach(|| core::scan(&root))
        .into_iter()
        .map(|c| (c.vendor, c.boot, c.vram, c.driver))
        .collect()
}

type Output<'py> = (Option<Bound<'py, PyDict>>, String);

fn render(py: Python<'_>, (vars, note): core::Plan) -> PyResult<Output<'_>> {
    if vars.is_empty() {
        return Ok((None, note));
    }
    let env = PyDict::new(py);
    for &(key, value) in vars {
        env.set_item(key, value)?
    }
    Ok((Some(env), note))
}

#[pyfunction]
fn launch_gpu_plan<'py>(
    py: Python<'py>,
    mode: &str,
    environ: &Bound<'py, PyAny>,
    keys: Vec<String>,
    scan: &Bound<'py, PyAny>,
    probe: &Bound<'py, PyAny>,
) -> PyResult<Output<'py>> {
    let mut existing = None;
    for key in &keys {
        if environ.call_method1("get", (key,))?.is_truthy()? {
            existing = Some(key.as_str());
            break;
        }
    }
    if let Some(plan) = core::preflight(mode, existing) {
        return render(py, plan);
    }
    let rows = if scan.is_none() {
        probe.call0()?
    } else {
        scan.clone()
    };
    let count = rows.len()?;
    let mut cards = Vec::with_capacity(count);
    for row in rows.try_iter()? {
        let row = row?;
        let vendor: String = row.get_item(0)?.extract()?;
        // Legacy non-NVIDIA scan tuples omit the driver, which is only
        // consulted on machines with multiple cards and an NVIDIA device.
        let driver = if count > 1 && vendor == "nvidia" {
            row.get_item(3)?.extract()?
        } else {
            String::new()
        };
        cards.push(core::Card {
            vendor,
            boot: row.get_item(1)?.is_truthy()?,
            vram: row.get_item(2)?.extract()?,
            driver,
        });
    }
    render(py, core::choose(mode, &cards))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_GPU_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_gpu_scan, m)?)?;
    m.add_function(wrap_pyfunction!(launch_gpu_plan, m)?)?;
    Ok(())
}
