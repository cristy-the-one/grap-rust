// Grap Cargo experiment. Injected only into a temporary copy of src/lib.rs.
#[allow(missing_docs, missing_debug_implementations)]
mod __grap_impact {
    use std::cell::RefCell;
    use std::collections::BTreeSet;
    use std::sync::OnceLock;

    // GRAP_ROUTES

    std::thread_local! {
        static STACK: RefCell<Vec<usize>> = const { RefCell::new(Vec::new()) };
        static SEEN: RefCell<BTreeSet<(usize, usize)>> = const { RefCell::new(BTreeSet::new()) };
    }
    static ACTIVE: OnceLock<String> = OnceLock::new();

    pub(crate) struct Guard;

    pub(crate) fn enter(id: usize) -> Guard {
        STACK.with(|stack| stack.borrow_mut().push(id));
        Guard
    }

    impl Drop for Guard {
        fn drop(&mut self) {
            STACK.with(|stack| stack.borrow_mut().pop());
        }
    }

    pub(crate) fn visit(edit: usize) -> bool {
        let active = ACTIVE.get_or_init(|| std::env::var("GRAP_ACTIVE").unwrap_or_default());
        let mut change = false;
        STACK.with(|stack| {
            let stack = stack.borrow();
            for &(id, path) in ROUTES {
                if stack.ends_with(path) {
                    let key = format!("{edit}-{id}");
                    if SEEN.with(|seen| seen.borrow_mut().insert((edit, id))) {
                        let dir =
                            std::env::var_os("GRAP_HITS").expect("missing evidence directory");
                        std::fs::File::create(std::path::Path::new(&dir).join(&key))
                            .expect("cannot record impact probe");
                    }
                    change |= *active == key;
                }
            }
        });
        change
    }
}
