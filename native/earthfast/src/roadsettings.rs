//! Road and sign settings, including the server's gas station restriction.
mod core;
use core::Setting::{self, *};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};

type Obj<'a> = Bound<'a, PyAny>;

#[pyfunction]
fn road_setting(
    server: &Obj<'_>,
    kind: &str,
    value: &Obj<'_>,
    tier: &Obj<'_>,
    info: &Obj<'_>,
) -> PyResult<bool> {
    let invalid = || PyValueError::new_err("unknown road setting");
    let choice = Setting::parse(kind).ok_or_else(invalid)?;
    if choice == Wear {
        let before = tier.call1((server,))?;
        server.setattr("road_wear", value)?;
        let after = tier.call1((server,))?;
        let changed = after.ne(before)?;
        if changed {
            info.call1(("road wear tier %d (settings)", after))?;
        }
        return Ok(changed);
    }
    let field = choice.field().ok_or_else(invalid)?;
    let enabled =
        value.is_truthy()? && (choice != Gas || server.getattr("gas_allowed")?.is_truthy()?);
    let changed = server.getattr(field)?.ne(enabled)?;
    if !changed && choice == Gas {
        return Ok(false);
    }
    server.setattr(field, enabled)?;
    if !changed {
        return Ok(false);
    }
    let message = match choice {
        Gas => {
            let surface = server.getattr("surface")?;
            if !surface.is_none() && surface.hasattr("gas_pads")? {
                surface.setattr("gas_pads", enabled)?;
                surface.call_method0("clear_fuel_pads")?;
            }
            server.call_method0("pads_stale")?;
            "gas stations %s (settings)"
        }
        Junctions => "German junction signs %s (settings)",
        Towns => "town signs %s (settings)",
        _ => return Ok(true),
    };
    info.call1((message, if enabled { "on" } else { "off" }))?;
    Ok(true)
}

#[pyfunction]
fn road_display(
    conn: &Obj<'_>,
    kind: &Obj<'_>,
    msg: &Bound<'_, PyDict>,
    roads: &Obj<'_>,
    signs: &Obj<'_>,
) -> PyResult<bool> {
    // The dispatcher also sends unrecognized message types here. Match the
    // original string comparisons for non-string JSON values.
    let Ok(kind) = kind.extract::<&str>() else {
        return Ok(false);
    };
    let Some(choice) = Setting::parse(kind) else {
        return Ok(false);
    };
    if choice == Highways {
        let on = match msg.get_item("on")? {
            Some(v) => v.is_truthy()?,
            None => true,
        };
        conn.setattr("signs_on", on)?;
        return Ok(true);
    }
    if let Some(setter) = choice.setter() {
        let value = msg.get_item(if choice == Wear { "value" } else { "on" })?;
        if !conn
            .getattr("s")?
            .call_method1(setter, (value,))?
            .is_truthy()?
        {
            return Ok(true);
        }
    }
    if choice.roads() {
        conn.getattr("roads")?.call_method0("close")?;
        conn.setattr("roads", roads.call1((conn,))?)?;
    }
    if choice == Reset {
        conn.getattr("signs")?.call_method0("close")?;
        conn.setattr("signs", signs.call0()?)?;
    } else if choice.refresh_signs() {
        conn.getattr("signs")?.call_method0("refresh")?;
    }
    if choice == Junctions {
        conn.getattr("nav")?.call_method0("refresh")?;
    }
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_SETTINGS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_setting, m)?)?;
    m.add_function(wrap_pyfunction!(road_display, m)?)
}
