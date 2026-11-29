//! One station's connection, buffers and state machine (connecting, buffering, playing, stalled, failed), backoff and
//! drift control (+-0.1 % resample ratio around a 1.5 s fill) (slice S4).
