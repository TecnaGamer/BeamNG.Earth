//! Allocator and priority policy for a server process and its workers.
//! Only Linux/glibc needs the periodic trim. Windows compacts at a shed.
//!
//! Nothing like it on Windows, measured there (josh-abrams' PR #1216; a 32-thread PC, four teleports round Manhattan,
//! the server's 17 processes two minutes after the last): its heaps keep little freed memory (7.0 GB in use of the
//! 7.8 GB committed, Python's own small-object arenas 1.77 of 1.83 GB), having no arena per thread.
//! HeapOptimizeResources and HeapCompact on every heap every 30 s left the processes' private bytes where they were
//! (12.60 GB for 12.65) and took up to 39 ms a call; ucrt's _heapmin gave nothing back in a test of 48 threads' mixed
//! allocations. (HeapCompact runs only at a shed, after its caches are dropped.)
//!
//! Why these numbers: a worker held ~1 GB for ~0.3 GB of Python and numpy objects (traced, a Steam Deck 2026-10-20). A
//! trim is 2-15 ms. glibc's own rule raises the mapped-block size to 32 MB as such blocks are freed: the map data's
//! arrays then stayed in the heap, free, until the next trim (1 MB instead of 2: three times the system time).
mod os;
pub(super) mod py;

trait Heap {
    type Error;
    fn option(&self, key: i32, value: i32) -> Result<(), Self::Error>;
    fn background_trim(&self) -> Result<bool, Self::Error>;
}

fn configure<H: Heap>(heap: &H, small: bool) -> Result<(), H::Error> {
    // Two arenas per process. glibc otherwise leaves freed memory in each
    // worker thread's arena. Tuning failures must not prevent the timer.
    heap.option(-8, 2)?;
    if small {
        heap.option(-1, 16 << 20)?;
        // Small machines map blocks of 2 MiB or more individually, so they
        // can return the memory without waiting for a trim.
        heap.option(-3, 2 << 20)?;
    }
    Ok(())
}

#[derive(Default)]
struct Timer {
    done: f64,
    idle: bool,
}

impl Timer {
    // Accumulate CPU across skipped intervals. Sample again after trimming
    // so that the trim itself doesn't cause another one.
    fn tick<H: Heap>(
        &mut self,
        small: bool,
        heap: &H,
        mut cpu: impl FnMut() -> Result<f64, H::Error>,
    ) -> Result<bool, H::Error> {
        let was = self.idle;
        self.idle = cpu()? - self.done < 0.05;
        if small && was && self.idle {
            return Ok(true);
        }
        if !heap.background_trim()? {
            return Ok(false);
        }
        self.done = cpu()?;
        Ok(true)
    }
}

fn interval(small: bool) -> f64 {
    if small {
        5.0
    } else {
        20.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    #[derive(Default)]
    struct Trace(RefCell<Vec<(i32, i32)>>);
    impl Heap for Trace {
        type Error = ();
        fn option(&self, k: i32, v: i32) -> Result<(), ()> {
            self.0.borrow_mut().push((k, v));
            Ok(())
        }
        fn background_trim(&self) -> Result<bool, ()> {
            self.option(0, 0).map(|_| true)
        }
    }

    #[test]
    fn trims_once_more_after_work_then_waits_for_accumulated_cpu() {
        let heap = Trace::default();
        configure(&heap, true).unwrap();
        assert_eq!(*heap.0.borrow(), [(-8, 2), (-1, 16 << 20), (-3, 2 << 20)]);
        let mut timer = Timer::default();
        for (now, count) in [(1., 4), (1., 5), (1.02, 5), (1.04, 5), (1.06, 6)] {
            assert_eq!(timer.tick(true, &heap, || Ok::<_, ()>(now)), Ok(true));
            assert_eq!(heap.0.borrow().len(), count);
        }
    }

    #[test]
    fn desktop_trims_even_at_idle() {
        let heap = Trace::default();
        configure(&heap, false).unwrap();
        let mut timer = Timer::default();
        for _ in 0..3 {
            assert_eq!(timer.tick(false, &heap, || Ok::<_, ()>(0.)), Ok(true));
        }
        assert_eq!(*heap.0.borrow(), [(-8, 2), (0, 0), (0, 0), (0, 0)]);
    }
}
