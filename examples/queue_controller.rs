//! A queue with two selectable dispatch policies. The profile requires FIFO.

// req-Id: BUS-02
fn deliver(newest_first: bool) -> Vec<u32> {
    let mut pending: std::collections::VecDeque<u32> = std::collections::VecDeque::new();
    for frame in [11, 11, 13] {
        pending.push_back(frame);
    }
    let mut output = Vec::new();
    while let Some(frame) = if newest_first {
        pending.pop_back()
    } else {
        pending.pop_front()
    } {
        output.push(frame);
    }
    output
}

fn main() {
    let newest_first = std::env::args().any(|arg| arg == "--fault");
    println!("{:?}", deliver(newest_first));
}
