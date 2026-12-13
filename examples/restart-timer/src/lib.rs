//! Deliberately faulty example. A pulse from an earlier session can survive a restart.

#[derive(Default)]
pub struct Timer {
    armed: u64,
    pulse: Option<u64>,
}

impl Timer {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "arm" => self.armed = now_us,
            "pulse" => self.pulse = Some(now_us),
            "disarm" => (),
            "sample" => return i32::from(now_us - self.pulse.unwrap_or(self.armed) >= 100),
            _ => panic!("unknown event"),
        }
        0
    }
}
