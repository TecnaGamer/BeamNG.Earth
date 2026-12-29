//! Convert GeographicLib coefficient columns directly into the final triangle.
//! No degree/order vectors, boolean masks or gathered index arrays.
use numpy::{PyArray1, PyArrayMethods, PyReadonlyArray1};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;

// Read in output order. A truncated block must report the first missing
// *gathered* index, which need not equal the length of the input.
fn unpack(
    input: &[f64],
    degree: usize,
    order: usize,
    first: usize,
    output: &mut [f64],
) -> Result<(), usize> {
    let mut start = first; // skip degree zero for sine
    for n in first..=degree {
        let end = n.min(order);
        // Column m starts at n=m. In the next column the same degree
        // lies one element closer to the start of that column.
        let mut index = n - first;
        for m in first..=end {
            output[start + m] = *input.get(index).ok_or(index)?;
            index += degree - m;
        }
        start += n + 1;
    }
    Ok(())
}

#[pyfunction]
pub fn gravity_columns<'py>(
    py: Python<'py>,
    cf: PyReadonlyArray1<'py, f64>,
    nmax: i32,
    mmax: i32,
    sine: bool,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    // File headers are signed 32-bit pairs. The empty correction is
    // (-1, -1). Retain NumPy's behavior for malformed negative degrees.
    let n = i64::from(nmax);
    let len = (n + 1) * (n + 2) / 2;
    if n < 0 && len > 1 {
        return Err(PyValueError::new_err(format!(
            "operands could not be broadcast together with shapes ({len},) (0,) "
        )));
    }
    // A fallible allocation preserves NumPy's exception for impossible
    // dimensions and gives the caller a writable, owning ndarray.
    let result = py
        .import("numpy")?
        .call_method1("zeros", (len,))?
        .cast_into::<PyArray1<f64>>()?;
    if nmax >= 0 && mmax >= 0 {
        let input = cf.as_slice()?;
        let mut writable = result.readwrite();
        let out = writable.as_slice_mut()?;
        py.detach(|| unpack(input, nmax as usize, mmax as usize, usize::from(sine), out))
            .map_err(|index| {
                PyIndexError::new_err(format!(
                    "index {index} is out of bounds for axis 0 with size {}",
                    input.len()
                ))
            })?;
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn omitted_orders_stay_zero_and_short_input_reports_first_gather() {
        let mut row = [0.; 10];
        unpack(&[11., 21., 31., 22., 32.], 3, 2, 1, &mut row).unwrap();
        assert_eq!(row, [0., 0., 11., 0., 21., 22., 0., 31., 32., 0.]);
        assert_eq!(unpack(&[0.; 3], 3, 2, 0, &mut row), Err(4));
    }
}
