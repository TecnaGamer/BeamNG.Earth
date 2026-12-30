//! Deterministic dense solvers shared by the array adapter and road geometry.

/// The least-squares x of a x = b (a (r, c), r >= c, b (r, m)) by Householder QR, column by column; None when a
/// column is (numerically) dependent on the ones before it (|R_jj| <= rcond * max |R_ii|).
pub fn lstsq(
    mut a: Vec<f64>,
    r: usize,
    c: usize,
    mut b: Vec<f64>,
    m: usize,
    rcond: f64,
) -> Option<Vec<f64>> {
    if r < c {
        return None;
    }
    let mut rmax = 0.0f64;
    for j in 0..c {
        let mut norm = 0.0;
        for i in j..r {
            norm += a[i * c + j] * a[i * c + j];
        }
        let norm = norm.sqrt();
        if norm == 0.0 {
            return None;
        }
        let alpha = if a[j * c + j] > 0.0 { -norm } else { norm };
        let mut v: Vec<f64> = (j..r).map(|i| a[i * c + j]).collect();
        v[0] -= alpha;
        let vv: f64 = v.iter().map(|x| x * x).sum();
        if vv > 0.0 {
            for k in j..c {
                let s: f64 = (j..r).map(|i| v[i - j] * a[i * c + k]).sum::<f64>() * 2.0 / vv;
                for i in j..r {
                    a[i * c + k] -= s * v[i - j];
                }
            }
            for k in 0..m {
                let s: f64 = (j..r).map(|i| v[i - j] * b[i * m + k]).sum::<f64>() * 2.0 / vv;
                for i in j..r {
                    b[i * m + k] -= s * v[i - j];
                }
            }
        }
        rmax = rmax.max(a[j * c + j].abs());
    }
    for j in 0..c {
        if a[j * c + j].abs() <= rcond * rmax {
            return None;
        }
    }
    let mut x = vec![0.0; c * m];
    for j in (0..c).rev() {
        for k in 0..m {
            let mut s = b[j * m + k];
            for t in j + 1..c {
                s -= a[j * c + t] * x[t * m + k];
            }
            x[j * m + k] = s / a[j * c + j];
        }
    }
    Some(x)
}

/// Eigenvalues (ascending) and unit eigenvectors (columns, each with its largest |component| positive) of a symmetric
/// (n, n) matrix by cyclic Jacobi rotations in a fixed order.
pub fn sym_eig(mut a: Vec<f64>, n: usize) -> (Vec<f64>, Vec<f64>) {
    let mut v = vec![0.0; n * n];
    for i in 0..n {
        v[i * n + i] = 1.0;
    }
    for _sweep in 0..64 {
        let mut off = 0.0;
        for p in 0..n {
            for q in p + 1..n {
                off += a[p * n + q] * a[p * n + q];
            }
        }
        if off == 0.0 {
            break;
        }
        for p in 0..n {
            for q in p + 1..n {
                let apq = a[p * n + q];
                if apq == 0.0 {
                    continue;
                }
                let theta = (a[q * n + q] - a[p * n + p]) / (2.0 * apq);
                let t = theta.signum() / (theta.abs() + (theta * theta + 1.0).sqrt());
                let t = if theta == 0.0 { 1.0 } else { t };
                let cs = 1.0 / (t * t + 1.0).sqrt();
                let sn = t * cs;
                for k in 0..n {
                    let akp = a[k * n + p];
                    let akq = a[k * n + q];
                    a[k * n + p] = cs * akp - sn * akq;
                    a[k * n + q] = sn * akp + cs * akq;
                }
                for k in 0..n {
                    let apk = a[p * n + k];
                    let aqk = a[q * n + k];
                    a[p * n + k] = cs * apk - sn * aqk;
                    a[q * n + k] = sn * apk + cs * aqk;
                }
                for k in 0..n {
                    let vkp = v[k * n + p];
                    let vkq = v[k * n + q];
                    v[k * n + p] = cs * vkp - sn * vkq;
                    v[k * n + q] = sn * vkp + cs * vkq;
                }
            }
        }
    }
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by(|&i, &j| a[i * n + i].total_cmp(&a[j * n + j]).then(i.cmp(&j)));
    let w: Vec<f64> = order.iter().map(|&i| a[i * n + i]).collect();
    let mut vs = vec![0.0; n * n];
    for (c, &i) in order.iter().enumerate() {
        let mut big = 0usize;
        for k in 1..n {
            if v[k * n + i].abs() > v[big * n + i].abs() {
                big = k;
            }
        }
        let s = if v[big * n + i] < 0.0 { -1.0 } else { 1.0 };
        for k in 0..n {
            vs[k * n + c] = s * v[k * n + i];
        }
    }
    (w, vs)
}
