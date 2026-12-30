//! Deterministic maths: the transcendental functions from the `libm` crate (pure Rust, the same bits on Linux,
//! Windows (zig / mingw and MSVC builds) and every glibc), never the platform's C maths library.
//!
//! `f64::sin`, `hypot`, `atan2`, `exp`, `powf`, ... call the C library of the platform the module runs on: glibc on
//! Linux (and 2.35 and 2.44 differ in hypot's last bit), mingw's or the UCRT's on Windows. Their last bits differ on a
//! few percent of the inputs, and the planners' decisions (a crossing found or not, the nearer of two parts, a sort by
//! a computed key) turn such a bit into another road: GitHub #1169, Windows built a 0.78 g crest and a 1.41 m step where
//! Linux had 0.26 g and 0.96 m from the same map data. Every kernel calls these instead (`x.dsin()` for `x.sin()`);
//! tests/test_determinism.py fails on a platform call in native/earthfast/src, and so does `cargo clippy`
//! (native/earthfast/clippy.toml's disallowed methods, denied in lib.rs). sqrt, the arithmetic operators,
//! floor / ceil / round / trunc, abs, copysign and `%` are exact and stay. powi is out too: `x.sq()` for powi(x, 2),
//! the products written out for a higher constant power (LLVM's and compiler-rt's order: powi(x, 8) is
//! x.sq().sq().sq()); a variable exponent calls the runtime's __powidf2.

#[allow(dead_code)]
pub trait Dm: Sized {
    fn dsin(self) -> Self;
    fn dcos(self) -> Self;
    fn dtan(self) -> Self;
    fn dasin(self) -> Self;
    fn dacos(self) -> Self;
    fn datan(self) -> Self;
    fn datan2(self, x: Self) -> Self;
    fn dsin_cos(self) -> (Self, Self);
    fn dhypot(self, y: Self) -> Self;
    fn dexp(self) -> Self;
    fn dexp2(self) -> Self;
    fn dexp_m1(self) -> Self;
    fn dln(self) -> Self;
    fn dln_1p(self) -> Self;
    fn dlog2(self) -> Self;
    fn dlog10(self) -> Self;
    fn dpowf(self, y: Self) -> Self;
    fn dcbrt(self) -> Self;
    fn dsinh(self) -> Self;
    fn dcosh(self) -> Self;
    fn dtanh(self) -> Self;
    fn dasinh(self) -> Self;
    fn dacosh(self) -> Self;
    fn datanh(self) -> Self;
    fn dmul_add(self, a: Self, b: Self) -> Self;
    /// self * self: the same bits as powi(self, 2) (LLVM folds a constant powi(x, 2) to that one multiply, and the
    /// runtime's __powidf2 makes 1 * (x * x); checked bit for bit, NaNs, infinities and subnormals included).
    fn sq(self) -> Self;
}

macro_rules! dm_impl {
    ($t:ty, $sin:ident, $cos:ident, $tan:ident, $asin:ident, $acos:ident, $atan:ident, $atan2:ident, $sincos:ident,
     $hypot:ident, $exp:ident, $exp2:ident, $expm1:ident, $log:ident, $log1p:ident, $log2:ident, $log10:ident,
     $pow:ident, $cbrt:ident, $sinh:ident, $cosh:ident, $tanh:ident, $asinh:ident, $acosh:ident, $atanh:ident,
     $fma:ident) => {
        impl Dm for $t {
            #[inline] fn dsin(self) -> Self { libm::$sin(self) }
            #[inline] fn dcos(self) -> Self { libm::$cos(self) }
            #[inline] fn dtan(self) -> Self { libm::$tan(self) }
            #[inline] fn dasin(self) -> Self { libm::$asin(self) }
            #[inline] fn dacos(self) -> Self { libm::$acos(self) }
            #[inline] fn datan(self) -> Self { libm::$atan(self) }
            #[inline] fn datan2(self, x: Self) -> Self { libm::$atan2(self, x) }
            #[inline] fn dsin_cos(self) -> (Self, Self) { libm::$sincos(self) }
            #[inline] fn dhypot(self, y: Self) -> Self { libm::$hypot(self, y) }
            #[inline] fn dexp(self) -> Self { libm::$exp(self) }
            #[inline] fn dexp2(self) -> Self { libm::$exp2(self) }
            #[inline] fn dexp_m1(self) -> Self { libm::$expm1(self) }
            #[inline] fn dln(self) -> Self { libm::$log(self) }
            #[inline] fn dln_1p(self) -> Self { libm::$log1p(self) }
            #[inline] fn dlog2(self) -> Self { libm::$log2(self) }
            #[inline] fn dlog10(self) -> Self { libm::$log10(self) }
            #[inline] fn dpowf(self, y: Self) -> Self { libm::$pow(self, y) }
            #[inline] fn dcbrt(self) -> Self { libm::$cbrt(self) }
            #[inline] fn dsinh(self) -> Self { libm::$sinh(self) }
            #[inline] fn dcosh(self) -> Self { libm::$cosh(self) }
            #[inline] fn dtanh(self) -> Self { libm::$tanh(self) }
            #[inline] fn dasinh(self) -> Self { libm::$asinh(self) }
            #[inline] fn dacosh(self) -> Self { libm::$acosh(self) }
            #[inline] fn datanh(self) -> Self { libm::$atanh(self) }
            #[inline] fn dmul_add(self, a: Self, b: Self) -> Self { libm::$fma(self, a, b) }
            #[inline] fn sq(self) -> Self { self * self }
        }
    };
}

dm_impl!(f64, sin, cos, tan, asin, acos, atan, atan2, sincos, hypot, exp, exp2, expm1, log, log1p, log2, log10, pow,
         cbrt, sinh, cosh, tanh, asinh, acosh, atanh, fma);
dm_impl!(f32, sinf, cosf, tanf, asinf, acosf, atanf, atan2f, sincosf, hypotf, expf, exp2f, expm1f, logf, log1pf, log2f,
         log10f, powf, cbrtf, sinhf, coshf, tanhf, asinhf, acoshf, atanhf, fmaf);
