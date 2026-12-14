//! Deliberately faulty. A feed resets the whole session and fast mode has no effect.

#[derive(Default)]
pub struct Timer {
    started: u64,
}

impl Timer {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "start" => self.started = now_us,
            "feed" => self.started = now_us,
            "toggle" => (),
            "session" => return i32::from(now_us - self.started >= 10),
            "silence" => return i32::from(now_us - self.started >= 8),
            _ => panic!("unknown event"),
        }
        0
    }
}
