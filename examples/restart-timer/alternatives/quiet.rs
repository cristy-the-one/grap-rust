//! Reference implementation for the hypothesis that sampling while off returns quiet.
//! Use in a copy of the timer. The original model leaves that call unspecified.

#[derive(Default)]
pub struct Timer {
    // None means off. While armed, only the most recent arm or pulse matters.
    last_activity: Option<u64>,
}

impl Timer {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "arm" => self.last_activity = Some(now_us),
            "pulse" => {
                if self.last_activity.is_some() {
                    self.last_activity = Some(now_us);
                }
            }
            "disarm" => self.last_activity = None,
            "sample" => {
                if let Some(last) = self.last_activity {
                    return i32::from(now_us - last >= 100);
                }
            }
            _ => panic!("unknown event"),
        }
        0
    }
}
