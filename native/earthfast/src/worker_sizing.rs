//! Worker sizing adapter. Apply changes in startup order so every tier,
//! CPU and memory probe sees the same settings as the caller.
mod core;
use core::{Changes, Counts, Defaults, InvalidMemory, Pool};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt},
};

type Obj<'py> = Bound<'py, PyAny>;

// argparse integers and environment overrides need not fit in i64.
// Saturation is only for comparisons; keep the actual requested objects.
fn count(value: &Obj<'_>) -> PyResult<i64> {
    match value.extract::<i64>() {
        Err(e) if e.is_instance_of::<PyOverflowError>(value.py()) => {
            Ok(if value.lt(0)? { i64::MIN } else { i64::MAX })
        }
        n => n,
    }
}
fn counts(args: &Obj<'_>) -> PyResult<Counts> {
    Ok(Counts {
        roads: count(&args.getattr("road_processes")?)?,
        workers: count(&args.getattr("workers")?)?,
    })
}
fn update(args: &Obj<'_>, change: Changes) -> PyResult<()> {
    if let Some(n) = change.roads {
        args.setattr("road_processes", n)?;
    }
    if let Some(n) = change.workers {
        args.setattr("workers", n)?;
    }
    Ok(())
}
fn sample<'py>(obj: &Obj<'py>, key: &str, default: i64) -> PyResult<Obj<'py>> {
    let value = obj.call_method0(key)?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(default.into_pyobject(obj.py())?.into_any())
    }
}
fn numeric_override<'py>(value: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = value.py();
    match py.get_type::<PyInt>().call1((value,)) {
        Ok(n) => Ok(Some(n)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}
fn optional_flag(obj: &Obj<'_>, key: &Bound<'_, pyo3::types::PyString>) -> PyResult<bool> {
    Ok(obj
        .getattr_opt(key)?
        .map(|v| v.is_truthy())
        .transpose()?
        .unwrap_or(false))
}

fn small_profile(args: &Obj<'_>, g: &Obj<'_>, budget: &Obj<'_>, log: &Obj<'_>) -> PyResult<()> {
    g.set_item("FAST_BASE_V", g.get_item("SMALL_FAST_BASE_V")?)?;
    let rules = Defaults {
        normal: Counts {
            roads: g.get_item("ROAD_PROCESSES")?.extract()?,
            workers: g.get_item("WORKERS")?.extract()?,
        },
        small: Counts {
            roads: budget.getattr("SMALL_ROAD_PROCESSES")?.extract()?,
            workers: budget.getattr("SMALL_FAR_WORKERS")?.extract()?,
        },
        lean: Counts {
            roads: budget.getattr("LEAN_ROAD_PROCESSES")?.extract()?,
            workers: budget.getattr("LEAN_FAR_WORKERS")?.extract()?,
        },
    };
    update(args, rules.small_changes(counts(args)?))?;
    if budget.getattr("SMALL_ANALYSES_OFF")?.is_truthy()? {
        args.setattr("deshadow", "off")?;
        args.setattr("colormatch", "off")?;
    }
    let tier = budget.call_method0("tier")?;
    args.setattr("tier", &tier)?;
    let name = tier.extract::<String>()?;
    update(
        args,
        rules.tier_changes(
            counts(args)?,
            &name,
            g.get_item("SMALL_COMPACT")?.is_truthy()?,
        ),
    )?;
    if core::trim(&name, g.get_item("EMERGENCY_TRIM")?.is_truthy()?) {
        let mut off = Vec::new();
        for n in g.get_item("EMERGENCY_OFF")?.extract::<Vec<String>>()? {
            if args
                .getattr_opt(n.as_str())?
                .map(|value| value.eq("on"))
                .transpose()?
                .unwrap_or(false)
            {
                off.push(n);
            }
        }
        for n in &off {
            args.setattr(n.as_str(), "off")?;
        }
        if !off.is_empty() {
            log.call_method1(
                "info",
                (
                    "very low memory: %s off (BNGE_EMERGENCY_TRIM=off keeps them)",
                    off.join(", ").replace('_', " "),
                ),
            )?;
        }
    }
    let message = concat!(
        "%s machine (%.1f GB): %d far-tile and %d road-tile processes, smaller caches, imagery analyses ",
        "off (budget.py; BNGE_BUDGET=desktop for the desktop sizes)"
    );
    log.call_method1(
        "info",
        (
            message,
            core::label(&name),
            sample(budget, "total_gb", 0)?,
            args.getattr("workers")?,
            args.getattr("road_processes")?,
        ),
    )?;
    Ok(())
}

fn cap(sizes: &Obj<'_>, index: usize) -> PyResult<Option<i64>> {
    if sizes.is_truthy()? {
        Ok(Some(count(&sizes.get_item(index)?)?))
    } else {
        Ok(None)
    }
}

#[pyclass(frozen, module = "earthfast")]
struct WorkerSizing;

#[pymethods]
impl WorkerSizing {
    #[staticmethod]
    fn profile(args: &Obj<'_>, small: bool, g: &Obj<'_>, budget: &Obj<'_>) -> PyResult<()> {
        let log = g.get_item("log")?;
        let os = g.get_item("os")?;
        if small {
            small_profile(args, g, budget, &log)?;
        } else if args
            .getattr("road_processes")?
            .eq(g.get_item("ROAD_PROCESSES")?)?
        {
            let sizes = budget.call_method0("desktop_sizes")?;
            let roads = core::desktop_roads(
                count(&budget.call_method0("road_processes")?)?,
                cap(&sizes, 4)?,
            );
            args.setattr("road_processes", roads)?;
            let message =
                "road-tile processes: %d (%d threads, %.0f GB of RAM, the server's limit %.1f GB)";
            log.call_method1(
                "info",
                (
                    message,
                    roads,
                    sample(&os, "cpu_count", 0)?,
                    sample(budget, "total_gb", 0)?,
                    budget.getattr("LIMIT_MB")?.extract::<f64>()? / 1024.,
                ),
            )?;
        }
        let workers = args.getattr("workers")?;
        args.setattr("far_max", &workers)?;
        if !small && core::expand(sample(budget, "total_gb", 0)?.extract()?) {
            let sizes = budget.call_method0("desktop_sizes")?;
            let capacity = core::desktop_capacity(
                count(&sample(&os, "cpu_count", 4)?)?,
                g.get_item("FAR_MAX_DESKTOP")?.extract()?,
                cap(&sizes, 5)?,
                count(&g.get_item("_chosen_cores")?.call0()?)?,
                g.get_item("FAR_PER_CORE")?.extract()?,
            );
            if workers.lt(capacity)? {
                args.setattr("far_max", capacity)?;
            } else {
                args.setattr("far_max", &workers)?;
            }
            let drive = g.get_item("FAR_DRIVE")?;
            log.call_method1(
                "info",
                (
                    "far-tile processes: %d (%d at once while driving)",
                    args.getattr("far_max")?,
                    if workers.le(&drive)? { workers } else { drive },
                ),
            )?;
        }
        Ok(())
    }
    #[staticmethod]
    fn chosen_cores<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
        if let Some(n) = numeric_override(text)? {
            if n.gt(0)? {
                return Ok(n);
            }
        }
        Ok(0_i32.into_pyobject(text.py())?.into_any())
    }
    #[staticmethod]
    fn fast_pool(
        cpus: &Obj<'_>,
        gb: f64,
        free: Option<f64>,
        limits: (i64, i64, f64, f64),
    ) -> PyResult<i64> {
        let (keep, maximum, per_total, per_free) = limits;
        Pool {
            keep,
            maximum,
            per_total,
            per_free,
        }
        .size(count(cpus)?, gb, free)
        .map_err(|err| match err {
            InvalidMemory::Infinite => {
                PyOverflowError::new_err("cannot convert float infinity to integer")
            }
            InvalidMemory::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        })
    }
    #[staticmethod]
    fn lean(text: &Obj<'_>, tier: &Obj<'_>, fallback: &Bound<'_, PyDict>) -> PyResult<i64> {
        if let Some(n) = core::lean(&text.str()?.to_string_lossy()) {
            return Ok(n);
        }
        Ok(fallback
            .get_item(tier)?
            .map(|n| n.extract())
            .transpose()?
            .unwrap_or(4))
    }
    #[staticmethod]
    fn threads(cpus: i64, affinity: Option<i64>) -> i64 {
        core::threads(cpus, affinity)
    }
    #[staticmethod]
    fn sharing(stage: &Obj<'_>, fanout: &Obj<'_>) -> bool {
        core::sharing(stage.extract::<&str>().ok(), fanout.extract::<&str>().ok())
    }
    #[staticmethod]
    fn photo(
        setting: &Obj<'_>,
        cpus: &Obj<'_>,
        small: &Obj<'_>,
        threshold: i64,
        os: &Obj<'_>,
        budget: &Obj<'_>,
    ) -> PyResult<bool> {
        if let Some(value) = core::photo_override(&setting.str()?.to_string_lossy()) {
            return Ok(value);
        }
        let n = if cpus.is_none() {
            count(&sample(os, "cpu_count", 0)?)?
        } else {
            count(cpus)?
        };
        let small = if small.is_none() {
            budget.call_method0("small")?.is_truthy()?
        } else {
            small.is_truthy()?
        };
        Ok(core::photo(n, threshold, small))
    }
    #[staticmethod]
    fn prefetch(
        setting: &Obj<'_>,
        min_cpus: i64,
        min_gb: f64,
        os: &Obj<'_>,
        budget: &Obj<'_>,
    ) -> PyResult<i64> {
        if setting.is_truthy()? {
            if let Some(n) = numeric_override(setting)? {
                return Ok(core::prefetch_override(count(&n)?));
            }
        }
        let gb = sample(budget, "total_gb", 0)?.extract()?;
        let cpus = count(&sample(os, "cpu_count", 0)?)?;
        core::prefetch(cpus, gb, min_cpus, min_gb, || {
            budget.call_method0("small")?.is_truthy()
        })
    }
    #[staticmethod]
    fn far_limit<'py>(server: &Obj<'py>) -> PyResult<Obj<'py>> {
        // Called for every far-tile gate acquisition. Reuse attribute names
        // instead of allocating five or more Python strings per lookup.
        let py = server.py();
        let views = server
            .getattr(pyo3::intern!(py, "connections"))?
            .try_iter()?
            .map(|item| {
                let c = item?;
                Ok(optional_flag(&c, pyo3::intern!(py, "map_view"))?
                    || optional_flag(&c, pyo3::intern!(py, "map_open"))?)
            });
        let expanded = core::expanded(views, || {
            optional_flag(server, pyo3::intern!(py, "boost_on"))
        })?;
        server.getattr(if expanded {
            pyo3::intern!(py, "far_max")
        } else {
            pyo3::intern!(py, "far_drive")
        })
    }
    #[staticmethod]
    fn lend<'py>(
        mode: &Obj<'py>,
        server: &Obj<'py>,
        game: &Obj<'py>,
        boosted: &Obj<'py>,
        share: f64,
    ) -> PyResult<(Obj<'py>, Obj<'py>)> {
        let boost = if mode.eq("on")? {
            boosted.call1((server, game))?
        } else {
            mode.py().None().into_bound(mode.py())
        };
        if boost.is_truthy()? {
            let catchup = boosted.call1((server, game, share))?;
            if catchup.is_truthy()? {
                return Ok((boost, catchup));
            }
        }
        Ok((boost.clone(), boost))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORKER_SIZING_ABI", 1)?;
    m.add_class::<WorkerSizing>()
}
