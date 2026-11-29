//! Receiver band plans. All frequencies are integer kHz. The tuner and DB
//! use the same grid, including its lower-channel tie break.
use crate::propagation::Service;

/// Include in the built DB cache key.
pub const REGION_RULES_VERSION: u32 = 1;

/// NOAA channel numbers WX1 through WX7, in display order.
pub const WX_KHZ: [u32; 7] = [162550, 162400, 162475, 162425, 162450, 162500, 162525];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Region {
    Americas,
    World,
    Japan,
}

#[derive(Clone, Copy, Debug)]
pub struct Grid {
    first: u32,
    last: u32,
    step: u32,
}

impl Region {
    pub fn grid(self, service: Service) -> Grid {
        let (first, last, step) = match (service, self) {
            (Service::Fm, Self::Americas) => (87900, 107900, 200),
            (Service::Fm, Self::World) => (87500, 108000, 100),
            (Service::Fm, Self::Japan) => (76000, 95000, 100),
            (Service::Am, Self::Americas) => (530, 1700, 10),
            (Service::Am, _) => (531, 1602, 9),
            (Service::Wb, _) => (162400, 162550, 25),
        };
        Grid { first, last, step }
    }
}

impl Grid {
    pub fn channels(self) -> u32 {
        1 + (self.last - self.first) / self.step
    }

    pub fn frequencies(self) -> impl Iterator<Item = u32> {
        (0..self.channels()).map(move |n| self.first + n * self.step)
    }

    pub fn contains(self, khz: u32) -> bool {
        self.snap(khz) == khz
    }

    pub fn in_band(self, khz: u32) -> bool {
        (self.first..=self.last).contains(&khz)
    }

    pub fn first(self) -> u32 {
        self.first
    }

    pub fn snap(self, khz: u32) -> u32 {
        let offset = khz.clamp(self.first, self.last) - self.first;
        self.first + (offset + (self.step - 1) / 2) / self.step * self.step
    }

    pub fn step(self, khz: u32, n: i32) -> u32 {
        let channels = self.channels();
        let index = (self.snap(khz) - self.first) / self.step;
        let next = (i64::from(index) + i64::from(n)).rem_euclid(i64::from(channels));
        self.first + self.step * (next as u32)
    }
}
