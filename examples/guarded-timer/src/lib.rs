//! Deliberately faulty. Every feed resets the timer.

#[derive(Default)]
pub struct Timer {
    last: u64,
}

impl Timer {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "arm" => self.last = now_us,
            "mark" => (),
            "feed" => self.last = now_us,
            "sample" => return i32::from(now_us - self.last >= 8),
            _ => panic!("unknown event"),
        }
        0
    }
}
