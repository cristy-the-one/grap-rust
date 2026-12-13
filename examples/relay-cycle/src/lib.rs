//! Faulty baseline. A repeated request restarts the dwell timer.

#[derive(Default)]
pub struct Relay {
    last: u64,
    on: bool,
}

impl Relay {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "arm" => self.last = now_us,
            "energize" => {
                self.on |= now_us - self.last >= 3;
                self.last = now_us;
            }
            "release" => {
                self.on &= now_us - self.last < 5;
                self.last = now_us;
            }
            "status" => return i32::from(self.on),
            _ => panic!("unknown event"),
        }
        0
    }
}
